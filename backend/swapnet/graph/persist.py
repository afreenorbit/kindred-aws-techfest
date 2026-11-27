"""Where KindRed's graphs live between processes: Amazon DynamoDB (one on-demand table), or nowhere (memory only, for a
single local process).

Each graph is one partition ("g#<name>"):
  meta                      gen (snapshot generation: a millisecond timestamp), seq (last change number), chunks
  s#<gen>#<i>               the gzip'd JSON snapshot of the whole graph, in chunks of at most 350 KB
  d#<gen>#<seq>             one gzip'd change set per write query (the full new state of each touched node/edge)
A write adds one small change item and bumps `seq`; every 200 changes (or a big bulk load) the graph is written as a
fresh snapshot and the old generation is deleted. A reader compares `seq`/`gen` with what it holds and fetches only
the change items it hasn't applied. So a demo reset costs a few hundred write units, and an ordinary write one or two.

The same table also holds the graph registry ("graphs" partition) and small expiring keys (swapnet/kv.py)."""
import gzip
import json
import os
import threading
import time

from swapnet.graph.store import Graph, dumps

CHUNK = 350_000
MAX_DELTAS = int(os.getenv("KINDRED_MAX_DELTAS", "200"))


class MemoryStore:
    kind = "memory"

    def __init__(self):
        self.names: set[str] = set()

    def graphs(self) -> list[str]:
        return sorted(self.names)

    def sync(self, g: Graph) -> None:
        return

    def flush(self, g: Graph, snapshot: bool = False) -> None:
        if g.has_changes() or snapshot:
            g.forget_changes()
            g.saved = True
            self.names.add(g.name)

    def drop(self, name: str) -> None:
        self.names.discard(name)

    def ping(self) -> bool:
        return True


def _s(v: str) -> dict:
    return {"S": v}


def _n(v) -> dict:
    return {"N": str(v)}


class DynamoStore:
    kind = "dynamodb"

    def __init__(self, table: str, region: str | None = None, endpoint: str | None = None):
        import boto3
        from botocore.config import Config
        self.table = table
        self.ddb = boto3.client("dynamodb", region_name=region, endpoint_url=endpoint,
                                config=Config(retries={"max_attempts": 10, "mode": "adaptive"}, max_pool_connections=32,
                                              connect_timeout=5, read_timeout=20))
        self._ready = False
        self._lock = threading.Lock()
        self.endpoint = endpoint

    # ------------------------------------------------------------ table
    def ensure_table(self) -> None:
        """Create the table if it's missing (DynamoDB Local in development; on AWS it is created by deploy/aws)."""
        if self._ready:
            return
        with self._lock:
            if self._ready:
                return
            try:
                self.ddb.describe_table(TableName=self.table)
            except self.ddb.exceptions.ResourceNotFoundException:
                if not (self.endpoint or os.getenv("KINDRED_CREATE_TABLE") == "1"):
                    raise
                self.ddb.create_table(
                    TableName=self.table, BillingMode="PAY_PER_REQUEST",
                    AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"},
                                          {"AttributeName": "sk", "AttributeType": "S"}],
                    KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}])
                self.ddb.get_waiter("table_exists").wait(TableName=self.table)
                try:
                    self.ddb.update_time_to_live(TableName=self.table,
                                                 TimeToLiveSpecification={"Enabled": True, "AttributeName": "exp"})
                except Exception:
                    pass
            self._ready = True

    def ping(self) -> bool:
        self.ensure_table()
        self.ddb.get_item(TableName=self.table, Key={"pk": _s("graphs"), "sk": _s("\0ping")})
        return True

    def _query(self, pk: str, sk_from: str | None = None, sk_to: str | None = None, prefix: str | None = None,
               keys_only: bool = False) -> list[dict]:
        self.ensure_table()
        kw = {"TableName": self.table, "ConsistentRead": True}
        if prefix is not None:
            kw["KeyConditionExpression"] = "pk = :p AND begins_with(sk, :x)"
            kw["ExpressionAttributeValues"] = {":p": _s(pk), ":x": _s(prefix)}
        elif sk_from is not None:
            kw["KeyConditionExpression"] = "pk = :p AND sk BETWEEN :a AND :b"
            kw["ExpressionAttributeValues"] = {":p": _s(pk), ":a": _s(sk_from), ":b": _s(sk_to)}
        else:
            kw["KeyConditionExpression"] = "pk = :p"
            kw["ExpressionAttributeValues"] = {":p": _s(pk)}
        if keys_only:
            kw["ProjectionExpression"] = "pk, sk"
        out = []
        while True:
            r = self.ddb.query(**kw)
            out += r.get("Items", [])
            if "LastEvaluatedKey" not in r:
                return out
            kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]

    def _batch(self, requests: list[dict]) -> None:
        self.ensure_table()
        for i in range(0, len(requests), 25):
            items = {self.table: requests[i:i + 25]}
            delay = 0.05
            while items:
                r = self.ddb.batch_write_item(RequestItems=items)
                items = r.get("UnprocessedItems") or {}
                if items:
                    time.sleep(delay)
                    delay = min(delay * 2, 2)

    # ------------------------------------------------------------ graphs
    @staticmethod
    def _pk(name: str) -> str:
        return f"g#{name}"

    def graphs(self) -> list[str]:
        return sorted(i["sk"]["S"] for i in self._query("graphs") if not i["sk"]["S"].startswith("\0"))

    def meta(self, name: str) -> dict | None:
        self.ensure_table()
        r = self.ddb.get_item(TableName=self.table, Key={"pk": _s(self._pk(name)), "sk": _s("meta")}, ConsistentRead=True)
        it = r.get("Item")
        if not it:
            return None
        return {"gen": int(it["gen"]["N"]), "seq": int(it["seq"]["N"]), "chunks": int(it.get("chunks", {"N": "0"})["N"])}

    def _load(self, g: Graph, m: dict) -> None:
        pk = self._pk(g.name)
        items = self._query(pk, prefix=f"s#{m['gen']:06d}#")
        items.sort(key=lambda i: i["sk"]["S"])
        if len(items) < m["chunks"]:
            raise RuntimeError(f"graph {g.name}: snapshot {m['gen']} is incomplete; retry")
        blob = b"".join(i["data"]["B"] for i in items[:m["chunks"]])
        g.load_snapshot(json.loads(gzip.decompress(blob)) if blob else {})
        g.gen, g.seq, g.deltas, g.saved = m["gen"], 0, 0, True
        self._catch_up(g, m["seq"])

    def _catch_up(self, g: Graph, upto: int) -> None:
        if upto <= g.seq:
            return
        pk = self._pk(g.name)
        items = self._query(pk, f"d#{g.gen:06d}#{g.seq + 1:09d}", f"d#{g.gen:06d}#{upto:09d}")
        items.sort(key=lambda i: i["sk"]["S"])
        for it in items:
            n = int(it["sk"]["S"].rsplit("#", 1)[1])
            if n != g.seq + 1:
                break   # a writer has its number but hasn't saved yet: pick the rest up on the next check
            g.apply(json.loads(gzip.decompress(it["data"]["B"])))
            g.seq = n
            g.deltas += 1

    def sync(self, g: Graph) -> None:
        m = self.meta(g.name)
        if m is None:
            if g.saved:   # dropped by another process
                g.clear()
                g.saved, g.gen, g.seq, g.deltas = False, 0, 0, 0
            return
        if m["gen"] != g.gen or not g.saved:
            pending = g.take_changes() if g.has_changes() else None
            self._load(g, m)
            if pending:
                g.apply(pending)
                g.dirty_n |= {x[0] for x in pending["n"]}
                g.dirty_e |= {x[0] for x in pending["e"]}
                g.gone_n |= set(pending["xn"])
                g.gone_e |= set(pending["xe"])
        elif m["seq"] > g.seq:
            self._catch_up(g, m["seq"])

    def flush(self, g: Graph, snapshot: bool = False) -> None:
        if not g.has_changes() and not snapshot:
            return
        delta = g.take_changes()
        if snapshot or not g.saved or g.deltas >= MAX_DELTAS:
            return self._snapshot(g)
        data = gzip.compress(dumps(delta), 6)
        if len(data) > CHUNK:
            return self._snapshot(g)
        pk = self._pk(g.name)
        for _ in range(5):
            try:
                r = self.ddb.update_item(
                    TableName=self.table, Key={"pk": _s(pk), "sk": _s("meta")}, UpdateExpression="ADD seq :one",
                    ConditionExpression="gen = :g", ExpressionAttributeValues={":one": _n(1), ":g": _n(g.gen)},
                    ReturnValues="UPDATED_NEW")
            except self.ddb.exceptions.ConditionalCheckFailedException:
                m = self.meta(g.name)
                if m is None:
                    return self._snapshot(g)
                self._load(g, m)       # someone wrote a new snapshot: build on it, then add our change again
                g.apply(delta)
                continue
            n = int(r["Attributes"]["seq"]["N"])
            self.ddb.put_item(TableName=self.table, Item={"pk": _s(pk), "sk": _s(f"d#{g.gen:06d}#{n:09d}"),
                                                          "data": {"B": data}})
            if n == g.seq + 1:
                g.seq = n
                g.deltas += 1
            else:
                self._catch_up(g, n)   # another process wrote in between: replay in order (ours included)
            return
        return self._snapshot(g)

    def _snapshot(self, g: Graph) -> None:
        pk = self._pk(g.name)
        m = self.meta(g.name)
        if m and g.saved and m["gen"] == g.gen and m["seq"] > g.seq:
            pending = g.take_changes() if g.has_changes() else None
            self._catch_up(g, m["seq"])
            if pending:
                g.apply(pending)
        old_gen = m["gen"] if m else None
        # Generations grow with time, so a graph dropped and made again never reuses one another process still holds.
        new_gen = max((old_gen or 0) + 1, int(time.time() * 1000))
        blob = gzip.compress(dumps(g.snapshot()), 6)
        chunks = [blob[i:i + CHUNK] for i in range(0, len(blob), CHUNK)] or [b""]
        self._batch([{"PutRequest": {"Item": {"pk": _s(pk), "sk": _s(f"s#{new_gen:06d}#{i:04d}"), "data": {"B": c}}}}
                     for i, c in enumerate(chunks)])
        item = {"pk": _s(pk), "sk": _s("meta"), "gen": _n(new_gen), "seq": _n(0), "chunks": _n(len(chunks)),
                "at": _n(int(time.time()))}
        try:
            if old_gen is None:
                self.ddb.put_item(TableName=self.table, Item=item, ConditionExpression="attribute_not_exists(pk)")
            else:
                self.ddb.put_item(TableName=self.table, Item=item, ConditionExpression="gen = :g",
                                  ExpressionAttributeValues={":g": _n(old_gen)})
        except self.ddb.exceptions.ConditionalCheckFailedException:
            # another process saved a snapshot at the same moment: ours (the newer full state) goes on top of it
            self._batch([{"DeleteRequest": {"Key": {"pk": _s(pk), "sk": _s(f"s#{new_gen:06d}#{i:04d}")}}}
                         for i in range(len(chunks))])
            g.gen = (self.meta(g.name) or {"gen": 0})["gen"]
            g.saved = True
            g.seq = 10 ** 9   # force a full check next time; then write again
            return self._snapshot(g)
        if not g.saved or old_gen is None:
            self.ddb.put_item(TableName=self.table, Item={"pk": _s("graphs"), "sk": _s(g.name), "at": _n(int(time.time()))})
        g.forget_changes()
        g.gen, g.seq, g.deltas, g.saved = new_gen, 0, 0, True
        if old_gen is not None:
            old = self._query(pk, prefix=f"s#{old_gen:06d}#", keys_only=True) + \
                  self._query(pk, prefix=f"d#{old_gen:06d}#", keys_only=True)
            self._batch([{"DeleteRequest": {"Key": {"pk": i["pk"], "sk": i["sk"]}}} for i in old])

    def drop(self, name: str) -> None:
        items = self._query(self._pk(name), keys_only=True)
        # the meta item goes first, so a reader never sees a graph that is half deleted
        items.sort(key=lambda i: i["sk"]["S"] != "meta")
        if items and items[0]["sk"]["S"] == "meta":
            self.ddb.delete_item(TableName=self.table, Key={"pk": items[0]["pk"], "sk": items[0]["sk"]})
            items = items[1:]
        self.ddb.delete_item(TableName=self.table, Key={"pk": _s("graphs"), "sk": _s(name)})
        self._batch([{"DeleteRequest": {"Key": {"pk": i["pk"], "sk": i["sk"]}}} for i in items])


def make_store():
    kind = os.getenv("KINDRED_STORE", "").strip().lower()
    table = os.getenv("KINDRED_TABLE", "kindred")
    endpoint = os.getenv("KINDRED_DYNAMODB_ENDPOINT") or None
    region = os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or "ap-south-1"
    if kind == "memory" or (not kind and not endpoint and not os.getenv("AWS_LAMBDA_FUNCTION_NAME")):
        return MemoryStore()
    return DynamoStore(table, region, endpoint)
