"""The in-memory property graph KindRed's Cypher engine runs on: nodes with labels and properties, typed directed
relationships with properties, label and property indexes, and a record of what changed since the last save so
swapnet/graph/persist.py can write only that to DynamoDB.

Node ids grow with time (milliseconds * 4096 plus a per-process tag), so a label scan in id order is creation order,
and two processes adding to the same graph at once don't hand out the same id."""
import bisect
import json
import random
import threading
import time

_ID_LOCK = threading.Lock()
_TAG = random.randrange(4096)
_last_id = 0


def new_id() -> int:
    global _last_id
    with _ID_LOCK:
        _last_id = max(_last_id + 1, int(time.time() * 1000) * 4096 + _TAG)
        return _last_id


def _bump_ids(i: int) -> None:
    """Never hand out an id at or below one already in a loaded graph."""
    global _last_id
    with _ID_LOCK:
        if i > _last_id:
            _last_id = i


class Node:
    __slots__ = ("id", "labels", "props", "alive", "__weakref__")

    def __init__(self, nid: int, labels: list[str], props: dict):
        self.id, self.labels, self.props, self.alive = nid, labels, props, True

    @property
    def properties(self) -> dict:
        return dict(self.props)

    def __repr__(self):
        return f"Node({self.id}, {self.labels}, {self.props})"


class Edge:
    __slots__ = ("id", "type", "src", "dst", "props", "alive", "__weakref__")

    def __init__(self, eid: int, rtype: str, src: Node, dst: Node, props: dict):
        self.id, self.type, self.src, self.dst, self.props, self.alive = eid, rtype, src, dst, props, True

    @property
    def relation(self) -> str:
        return self.type

    @property
    def properties(self) -> dict:
        return dict(self.props)

    @property
    def src_node(self) -> int:
        return self.src.id

    @property
    def dest_node(self) -> int:
        return self.dst.id

    def __repr__(self):
        return f"Edge({self.id}, {self.src.id}-[{self.type}]->{self.dst.id}, {self.props})"


class Path:
    __slots__ = ("nodes", "edges")

    def __init__(self, nodes: list[Node], edges: list[Edge]):
        self.nodes, self.edges = nodes, edges

    def __len__(self):
        return len(self.edges)

    def __repr__(self):
        return f"Path({[n.id for n in self.nodes]})"


def _adj_key(e: Edge, other: Node):
    return (other.id, e.id)


class Graph:
    """One named graph. Not thread-safe by itself: callers hold `lock` while they query or change it."""

    def __init__(self, name: str):
        self.name = name
        self.lock = threading.RLock()
        self.nodes: dict[int, Node] = {}
        self.edges: dict[int, Edge] = {}
        self.by_label: dict[str, dict[int, Node]] = {}
        self.out: dict[int, dict[str, list[Edge]]] = {}
        self.inc: dict[int, dict[str, list[Edge]]] = {}
        self.between: dict[tuple[int, int], list[Edge]] = {}
        self.by_type: dict[str, int] = {}
        self.indexes: dict[tuple[str, str], dict] = {}
        # what changed since the last save
        self.dirty_n: set[int] = set()
        self.dirty_e: set[int] = set()
        self.gone_n: set[int] = set()
        self.gone_e: set[int] = set()
        # persistence bookkeeping (persist.py)
        self.gen = 0
        self.seq = 0
        self.deltas = 0
        self.saved = False
        self.checked = 0.0

    # ------------------------------------------------------------ reading
    def label_nodes(self, label: str):
        return self.by_label.get(label, {}).values()

    def label_count(self, label: str) -> int:
        return len(self.by_label.get(label, ()))

    def all_nodes(self):
        return self.nodes.values()

    def out_edges(self, n: Node, types) -> list[Edge]:
        adj = self.out.get(n.id)
        if not adj:
            return []
        if types is None:
            return _merge_sorted([l for l in adj.values()], lambda e: (e.dst.id, e.id))
        if len(types) == 1:
            return adj.get(types[0], [])
        return _merge_sorted([adj[t] for t in types if t in adj], lambda e: (e.dst.id, e.id))

    def in_edges(self, n: Node, types) -> list[Edge]:
        adj = self.inc.get(n.id)
        if not adj:
            return []
        if types is None:
            return _merge_sorted([l for l in adj.values()], lambda e: (e.src.id, e.id))
        if len(types) == 1:
            return adj.get(types[0], [])
        return _merge_sorted([adj[t] for t in types if t in adj], lambda e: (e.src.id, e.id))

    def edges_between(self, a: Node, b: Node) -> list[Edge]:
        return self.between.get((a.id, b.id), [])

    def lookup(self, label: str, key: str, value):
        """Nodes with this label whose `key` equals `value`, through an index built the first time it is asked for."""
        if isinstance(value, (list, dict)) or value is None:
            return None
        idx = self.indexes.get((label, key))
        if idx is None:
            idx = {}
            for n in self.label_nodes(label):
                v = n.props.get(key)
                if v is not None and not isinstance(v, (list, dict)):
                    idx.setdefault(_ikey(v), {})[n.id] = n
            self.indexes[(label, key)] = idx
        return idx.get(_ikey(value), {}).values()

    # ------------------------------------------------------------ writing
    def _index_add(self, n: Node, key: str | None = None):
        for lab in n.labels:
            for (l, k), idx in self.indexes.items():
                if l == lab and (key is None or k == key):
                    v = n.props.get(k)
                    if v is not None and not isinstance(v, (list, dict)):
                        idx.setdefault(_ikey(v), {})[n.id] = n

    def _index_remove(self, n: Node, key: str | None = None):
        for lab in n.labels:
            for (l, k), idx in self.indexes.items():
                if l == lab and (key is None or k == key):
                    v = n.props.get(k)
                    if v is not None and not isinstance(v, (list, dict)):
                        bucket = idx.get(_ikey(v))
                        if bucket:
                            bucket.pop(n.id, None)

    def add_node(self, labels: list[str], props: dict, nid: int | None = None, track: bool = True) -> Node:
        n = Node(nid if nid is not None else new_id(), list(labels), {k: v for k, v in props.items() if v is not None})
        self.nodes[n.id] = n
        for lab in n.labels:
            self.by_label.setdefault(lab, {})[n.id] = n
        self._index_add(n)
        if track:
            self.dirty_n.add(n.id)
        return n

    def add_edge(self, rtype: str, src: Node, dst: Node, props: dict, eid: int | None = None, track: bool = True) -> Edge:
        e = Edge(eid if eid is not None else new_id(), rtype, src, dst, {k: v for k, v in props.items() if v is not None})
        self.edges[e.id] = e
        _insort(self.out.setdefault(src.id, {}).setdefault(rtype, []), e, (dst.id, e.id), lambda x: (x.dst.id, x.id))
        _insort(self.inc.setdefault(dst.id, {}).setdefault(rtype, []), e, (src.id, e.id), lambda x: (x.src.id, x.id))
        _insort(self.between.setdefault((src.id, dst.id), []), e, (0, e.id), lambda x: (0, x.id))
        self.by_type[rtype] = self.by_type.get(rtype, 0) + 1
        if track:
            self.dirty_e.add(e.id)
        return e

    def set_prop(self, x, key: str, value, track: bool = True) -> None:
        is_node = isinstance(x, Node)
        if is_node:
            self._index_remove(x, key)
        if value is None:
            x.props.pop(key, None)
        else:
            x.props[key] = value
        if is_node:
            self._index_add(x, key)
        if track:
            (self.dirty_n if is_node else self.dirty_e).add(x.id)

    def add_labels(self, n: Node, labels: list[str]) -> None:
        for lab in labels:
            if lab not in n.labels:
                n.labels.append(lab)
                self.by_label.setdefault(lab, {})[n.id] = n
        self._index_add(n)
        self.dirty_n.add(n.id)

    def remove_labels(self, n: Node, labels: list[str]) -> None:
        self._index_remove(n)
        for lab in labels:
            if lab in n.labels:
                n.labels.remove(lab)
                self.by_label.get(lab, {}).pop(n.id, None)
        self._index_add(n)
        self.dirty_n.add(n.id)

    def delete_edge(self, e: Edge, track: bool = True) -> None:
        if not e.alive:
            return
        e.alive = False
        self.edges.pop(e.id, None)
        for lst in (self.out.get(e.src.id, {}).get(e.type), self.inc.get(e.dst.id, {}).get(e.type),
                    self.between.get((e.src.id, e.dst.id))):
            if lst is not None:
                try:
                    lst.remove(e)
                except ValueError:
                    pass
        if not self.between.get((e.src.id, e.dst.id)):
            self.between.pop((e.src.id, e.dst.id), None)
        self.by_type[e.type] = self.by_type.get(e.type, 1) - 1
        if track:
            self.dirty_e.discard(e.id)
            self.gone_e.add(e.id)

    def delete_node(self, n: Node, track: bool = True) -> None:
        """Deletes the node and every relationship touching it (FalkorDB's DELETE does the same)."""
        if not n.alive:
            return
        for adj in (self.out.get(n.id, {}), self.inc.get(n.id, {})):
            for lst in list(adj.values()):
                for e in list(lst):
                    self.delete_edge(e, track)
        self._index_remove(n)
        n.alive = False
        self.nodes.pop(n.id, None)
        for lab in n.labels:
            self.by_label.get(lab, {}).pop(n.id, None)
        self.out.pop(n.id, None)
        self.inc.pop(n.id, None)
        if track:
            self.dirty_n.discard(n.id)
            self.gone_n.add(n.id)

    def clear(self) -> None:
        self.nodes.clear()
        self.edges.clear()
        self.by_label.clear()
        self.out.clear()
        self.inc.clear()
        self.between.clear()
        self.by_type.clear()
        self.indexes.clear()
        self.forget_changes()

    # ------------------------------------------------------------ changes and snapshots
    def has_changes(self) -> bool:
        return bool(self.dirty_n or self.dirty_e or self.gone_n or self.gone_e)

    def forget_changes(self) -> None:
        self.dirty_n, self.dirty_e, self.gone_n, self.gone_e = set(), set(), set(), set()

    def take_changes(self) -> dict:
        d = {"n": [[n.id, n.labels, n.props] for i in sorted(self.dirty_n) if (n := self.nodes.get(i))],
             "e": [[e.id, e.type, e.src.id, e.dst.id, e.props] for i in sorted(self.dirty_e) if (e := self.edges.get(i))],
             "xn": sorted(self.gone_n), "xe": sorted(self.gone_e)}
        self.forget_changes()
        return d

    def snapshot(self) -> dict:
        return {"v": 1, "n": [[n.id, n.labels, n.props] for n in self.nodes.values()],
                "e": [[e.id, e.type, e.src.id, e.dst.id, e.props] for e in self.edges.values()]}

    def apply(self, d: dict) -> None:
        """Apply a saved delta or snapshot. Each entry is the full current state of a node or relationship, so applying
        one twice is harmless."""
        for nid, labels, props in sorted(d.get("n", []), key=lambda x: x[0]):
            _bump_ids(nid)
            n = self.nodes.get(nid)
            if n is None:
                self.add_node(labels, props, nid=nid, track=False)
            else:
                self._index_remove(n)
                for lab in n.labels:
                    if lab not in labels:
                        self.by_label.get(lab, {}).pop(n.id, None)
                n.labels = list(labels)
                for lab in n.labels:
                    self.by_label.setdefault(lab, {})[n.id] = n
                n.props = dict(props)
                self._index_add(n)
        for eid, rtype, s, t, props in sorted(d.get("e", []), key=lambda x: x[0]):
            _bump_ids(eid)
            e = self.edges.get(eid)
            if e is not None:
                e.props = dict(props)
                continue
            src, dst = self.nodes.get(s), self.nodes.get(t)
            if src is None or dst is None:
                continue
            self.add_edge(rtype, src, dst, props, eid=eid, track=False)
        for eid in d.get("xe", []):
            e = self.edges.get(eid)
            if e is not None:
                self.delete_edge(e, track=False)
        for nid in d.get("xn", []):
            n = self.nodes.get(nid)
            if n is not None:
                self.delete_node(n, track=False)

    def load_snapshot(self, d: dict) -> None:
        self.clear()
        self.apply(d)


def _ikey(v):
    # True and 1 must not share an index bucket
    return ("b", v) if isinstance(v, bool) else v


def _insort(lst: list, item, key, keyfn) -> None:
    if not lst or keyfn(lst[-1]) < key:
        lst.append(item)
    else:
        bisect.insort(lst, item, key=keyfn)


def _merge_sorted(lists: list[list], keyfn) -> list:
    if not lists:
        return []
    if len(lists) == 1:
        return lists[0]
    out = [x for l in lists for x in l]
    out.sort(key=keyfn)
    return out


def dumps(d: dict) -> bytes:
    return json.dumps(d, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
