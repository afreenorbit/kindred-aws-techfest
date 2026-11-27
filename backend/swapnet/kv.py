"""Small shared keys with a time to live: the private-copy registry, the watch's pause switch and state, and the daily AI
spend counter. In DynamoDB they live in the "kv" partition of KindRed's table, with DynamoDB's own TTL on `exp`
(reads also check `exp`, since DynamoDB deletes expired items only eventually). Without DynamoDB they live in memory."""
import json
import threading
import time

from swapnet.graph import persist


def _now() -> float:
    return time.time()


class MemoryKV:
    def __init__(self):
        self.d: dict[str, tuple[str, float | None]] = {}
        self.lock = threading.Lock()

    def _live(self, k):
        v = self.d.get(k)
        if v is None:
            return None
        if v[1] is not None and v[1] <= _now():
            self.d.pop(k, None)
            return None
        return v

    def get(self, k: str) -> str | None:
        with self.lock:
            v = self._live(k)
            return v[0] if v else None

    def set(self, k: str, value: str, ttl: float | None = None) -> None:
        with self.lock:
            self.d[k] = (value, _now() + ttl if ttl else None)

    def delete(self, k: str) -> None:
        with self.lock:
            self.d.pop(k, None)

    def expire(self, k: str, ttl: float) -> bool:
        with self.lock:
            v = self._live(k)
            if not v:
                return False
            self.d[k] = (v[0], _now() + ttl)
            return True

    def ttl(self, k: str) -> int:
        with self.lock:
            v = self._live(k)
            if not v:
                return -2
            return -1 if v[1] is None else int(v[1] - _now())

    def keys(self, prefix: str) -> list[str]:
        with self.lock:
            return sorted(k for k in list(self.d) if k.startswith(prefix) and self._live(k))

    def incr(self, k: str, amount: float, ttl: float | None = None) -> float:
        with self.lock:
            v = self._live(k)
            n = (float(v[0]) if v else 0.0) + amount
            self.d[k] = (str(n), v[1] if v else (_now() + ttl if ttl else None))
            return n


class DynamoKV:
    def __init__(self, store: "persist.DynamoStore"):
        self.s = store

    def _key(self, k: str) -> dict:
        return {"pk": {"S": "kv"}, "sk": {"S": k}}

    def _item(self, k: str):
        self.s.ensure_table()
        it = self.s.ddb.get_item(TableName=self.s.table, Key=self._key(k), ConsistentRead=True).get("Item")
        if not it:
            return None
        exp = float(it["exp"]["N"]) if "exp" in it else None
        if exp is not None and exp <= _now():
            return None
        return it, exp

    def get(self, k: str) -> str | None:
        r = self._item(k)
        return r[0].get("v", {}).get("S") if r else None

    def set(self, k: str, value: str, ttl: float | None = None) -> None:
        self.s.ensure_table()
        item = {**self._key(k), "v": {"S": value}}
        if ttl:
            item["exp"] = {"N": str(int(_now() + ttl))}
        self.s.ddb.put_item(TableName=self.s.table, Item=item)

    def delete(self, k: str) -> None:
        self.s.ensure_table()
        self.s.ddb.delete_item(TableName=self.s.table, Key=self._key(k))

    def expire(self, k: str, ttl: float) -> bool:
        self.s.ensure_table()
        try:
            self.s.ddb.update_item(TableName=self.s.table, Key=self._key(k), UpdateExpression="SET #e = :e",
                                   ConditionExpression="attribute_exists(pk) AND (attribute_not_exists(#e) OR #e > :now)",
                                   ExpressionAttributeNames={"#e": "exp"},
                                   ExpressionAttributeValues={":e": {"N": str(int(_now() + ttl))},
                                                              ":now": {"N": str(int(_now()))}})
            return True
        except self.s.ddb.exceptions.ConditionalCheckFailedException:
            return False

    def ttl(self, k: str) -> int:
        r = self._item(k)
        if not r:
            return -2
        return -1 if r[1] is None else int(r[1] - _now())

    def keys(self, prefix: str) -> list[str]:
        now = _now()
        items = self.s._query("kv", prefix=prefix)
        return sorted(i["sk"]["S"] for i in items if "exp" not in i or float(i["exp"]["N"]) > now)

    def incr(self, k: str, amount: float, ttl: float | None = None) -> float:
        self.s.ensure_table()
        names, values = {"#n": "n"}, {":a": {"N": repr(float(amount))}}
        expr = "ADD #n :a"
        if ttl:
            expr += " SET #e = if_not_exists(#e, :e)"
            names["#e"] = "exp"
            values[":e"] = {"N": str(int(_now() + ttl))}
        r = self.s.ddb.update_item(TableName=self.s.table, Key=self._key(k), UpdateExpression=expr,
                                   ExpressionAttributeNames=names, ExpressionAttributeValues=values,
                                   ReturnValues="UPDATED_NEW")
        return float(r["Attributes"]["n"]["N"])

    def number(self, k: str) -> float:
        r = self._item(k)
        return float(r[0]["n"]["N"]) if r and "n" in r[0] else 0.0


_kv = None
_lock = threading.Lock()


def kv():
    global _kv
    if _kv is None:
        with _lock:
            if _kv is None:
                from swapnet.graph import db
                s = db.store()
                _kv = DynamoKV(s) if isinstance(s, persist.DynamoStore) else MemoryKV()
    return _kv


def get(k: str) -> str | None:
    return kv().get(k)


def get_json(k: str):
    v = kv().get(k)
    return json.loads(v) if v else None


def set(k: str, value: str, ttl: float | None = None) -> None:  # noqa: A001 - mirrors the Redis verb it replaces
    kv().set(k, value, ttl)


def set_json(k: str, value, ttl: float | None = None) -> None:
    kv().set(k, json.dumps(value, default=str), ttl)


def delete(k: str) -> None:
    kv().delete(k)


def exists(k: str) -> bool:
    return kv().get(k) is not None


def expire(k: str, ttl: float) -> bool:
    return kv().expire(k, ttl)


def ttl(k: str) -> int:
    return kv().ttl(k)


def keys(prefix: str) -> list[str]:
    return kv().keys(prefix)


def incr(k: str, amount: float, ttl: float | None = None) -> float:
    return kv().incr(k, amount, ttl)


def number(k: str) -> float:
    m = kv()
    if isinstance(m, MemoryKV):
        v = m.get(k)
        return float(v) if v else 0.0
    return m.number(k)
