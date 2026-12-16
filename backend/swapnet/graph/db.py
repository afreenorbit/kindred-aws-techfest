"""Graph access. Every query is a named .cypher file so the UI can show exactly what ran.

The graphs are property graphs held in memory and run by KindRed's own Cypher engine (swapnet/graph/engine.py); they
are saved to Amazon DynamoDB (swapnet/graph/persist.py), so every process (each AWS Lambda instance, the MCP server it
starts) sees the same data. Before a query, a graph is brought up to date if another process changed it.

Worlds: every visitor can have a private copy of the whole demo (one set of graphs per tenant). The current world is a
context variable; every graph name goes through `real()`, so the shared demo keeps its graph names ("exchange",
"hosp_hyd", ...) and a private copy uses "<world>__exchange" and so on. Code never adds the prefix itself."""
import contextvars
import os
import threading
import time
from collections import deque
from functools import lru_cache

from swapnet import config
from swapnet.graph import cypher, engine, persist
from swapnet.graph.store import Graph

_store = None
_store_lock = threading.Lock()
_graphs: dict[str, Graph] = {}
_graphs_lock = threading.Lock()
_ran: contextvars.ContextVar[list | None] = contextvars.ContextVar("ran", default=None)
_world: contextvars.ContextVar[str] = contextvars.ContextVar("world", default="")
_bulk: contextvars.ContextVar[set | None] = contextvars.ContextVar("bulk", default=None)
_after: contextvars.ContextVar[list | None] = contextvars.ContextVar("after", default=None)
# How long a graph is trusted before checking DynamoDB for other processes' writes (one small read).
SYNC_S = float(os.getenv("KINDRED_SYNC_MS", "1000")) / 1000
# Every named query that ran in this process, newest last, for the "How it works" screen.
LOG: deque = deque(maxlen=500)

QueryError = engine.QueryError


def store():
    global _store
    if _store is None:
        with _store_lock:
            if _store is None:
                _store = persist.make_store()
    return _store


def ping() -> bool:
    return store().ping()


def world() -> str:
    """The current world: "" for the shared demo, or a private copy's id."""
    return _world.get()


class in_world:
    """Run a block in one world: `with db.in_world("w7k2q"): ...`."""

    def __init__(self, w: str):
        self.w = w

    def __enter__(self):
        self._token = _world.set(self.w)
        return self

    def __exit__(self, *exc):
        _world.reset(self._token)


def set_world(w: str) -> None:
    """Set the world for the rest of this context (one API request)."""
    _world.set(w)


def real(graph: str) -> str:
    """The stored graph name for a logical one ("exchange", "hosp_hyd", "mem_sunita") in the current world."""
    w = _world.get()
    return f"{w}__{graph}" if w else graph


def _get(name: str) -> Graph:
    g = _graphs.get(name)
    if g is None:
        with _graphs_lock:
            g = _graphs.get(name)
            if g is None:
                g = _graphs[name] = Graph(name)
    return g


def _fresh(g: Graph) -> None:
    now = time.monotonic()
    if now - g.checked >= SYNC_S:
        store().sync(g)
        g.checked = now


def invalidate() -> None:
    """Check every graph against DynamoDB before its next query (at the start of a request, after an MCP call)."""
    for g in list(_graphs.values()):
        g.checked = 0.0


def all_graph_names() -> list[str]:
    names = set(store().graphs())
    names |= {n for n, g in list(_graphs.items()) if g.nodes and not g.saved}
    return sorted(names)


def graphs() -> list[str]:
    """Logical names of the graphs that exist in the current world."""
    w = _world.get()
    all_ = all_graph_names()
    if w:
        return [g[len(w) + 2:] for g in all_ if g.startswith(f"{w}__")]
    return [g for g in all_ if "__" not in g]


def exists(graph: str) -> bool:
    return real(graph) in all_graph_names()


def drop_real(name: str) -> None:
    g = _get(name)
    with g.lock:
        store().drop(name)
        g.clear()
        g.saved, g.gen, g.seq, g.deltas = False, 0, 0, 0
        g.checked = time.monotonic()
    b = _bulk.get()
    if b is not None:
        b.discard(name)


def drop(graph: str) -> None:
    _wrote(graph)
    if exists(graph):
        drop_real(real(graph))


@lru_cache(maxsize=None)
def query_text(name: str) -> str:
    """A named query's text (the files ship with the code and never change while it runs)."""
    return (config.QUERIES / f"{name}.cypher").read_text(encoding="utf-8")


@lru_cache(maxsize=None)
def is_read_only(name: str) -> bool:
    """A named query with no write clause. These run read-only, so the engine itself refuses any write from them, and
    the Ask agent can only reach queries that pass this check."""
    return not engine.plan(query_text(name)).writes


def all_queries() -> dict[str, str]:
    return {p.stem: p.read_text(encoding="utf-8") for p in sorted(config.QUERIES.glob("Q*.cypher"))}


_writes: dict[tuple[str, str], int] = {}


def _wrote(graph: str) -> None:
    key = (_world.get(), graph)
    _writes[key] = _writes.get(key, 0) + 1


def writes(graph: str = config.EXCHANGE) -> int:
    """How many writes this process has made to a graph of the current world: a cheap "has it changed" stamp for
    caching whole-pool reads (api/main.py). Writes from another process aren't counted, so a cache keyed on this also
    expires after a couple of seconds."""
    return _writes.get((_world.get(), graph), 0)


def _execute(graph: str, text: str, params: dict | None, read_only: bool) -> engine.Result:
    name = real(graph)
    g = _get(name)
    with g.lock:
        _fresh(g)
        try:
            res = engine.execute(g, text, params, read_only=read_only)
        except BaseException:
            if g.has_changes():
                _save(g)   # a write that failed half way keeps what it did, as it would in a database without rollback
            raise
        if g.has_changes():
            _wrote(graph)
            _save(g)
    return res


def _save(g: Graph) -> None:
    b = _bulk.get()
    if b is not None:
        b.add(g.name)
        return
    store().flush(g)


def run(name: str, params: dict | None = None, graph: str = config.EXCHANGE) -> list[dict]:
    """Run a named query and return rows as dicts. Records the query and its latency."""
    text = query_text(name)
    ro = is_read_only(name)
    t0 = time.perf_counter()
    res = _execute(graph, text, params, ro)
    ms = (time.perf_counter() - t0) * 1000
    entry = {"query": name, "graph": graph, "ms": round(ms, 2), "read_only": ro}
    LOG.append({**entry, "at": int(time.time() * 1000), "rows": len(res.rows)})
    ran = _ran.get()
    if ran is not None:
        ran.append(entry)
    return res.rows


def raw(cypher_text: str, params: dict | None = None, graph: str = config.EXCHANGE) -> list[dict]:
    """Small inline statements (setup, events). Analysis queries belong in named files."""
    return _execute(graph, cypher_text, params, False).rows


def query(cypher_text: str, params: dict | None = None, graph: str = config.EXCHANGE, read_only: bool = False) -> engine.Result:
    """Like raw(), but the full result (header and rows)."""
    return _execute(graph, cypher_text, params, read_only)


class track:
    """Collect which named queries ran inside a block: `with track() as q: ...; q.ran`."""

    def __enter__(self):
        self.ran: list[dict] = []
        self._token = _ran.set(self.ran)
        return self

    def __exit__(self, *exc):
        _ran.reset(self._token)


class bulk:
    """Many writes in a row (loading the demo): keep them in memory and save each graph once, as one snapshot, at the
    end. Far fewer DynamoDB writes than one change item per query."""

    def __enter__(self):
        self._outer = _bulk.get()
        self._names: set = set() if self._outer is None else self._outer
        self._token = _bulk.set(self._names)
        if self._outer is None:
            self._after_token = _after.set([])
        return self

    def __exit__(self, *exc):
        _bulk.reset(self._token)
        if self._outer is not None:
            return
        callbacks = _after.get() or []
        _after.reset(self._after_token)
        for name in sorted(self._names):
            g = _get(name)
            with g.lock:
                if g.nodes or g.has_changes() or g.saved:
                    store().flush(g, snapshot=True)
                    g.checked = time.monotonic()
        for fn in callbacks:
            fn()


def after_save(fn) -> None:
    """Run fn once what has been written so far is saved: now, or at the end of the bulk block we are in. Used to tell
    other AWS services about a change (swapnet/events.py) only when they can already read it."""
    pending = _after.get()
    if _bulk.get() is not None and pending is not None:
        pending.append(fn)
    else:
        fn()


def flush_pending() -> None:
    """Save what a bulk block has written so far (before another process, the MCP server, reads these graphs)."""
    b = _bulk.get()
    if not b:
        return
    for name in sorted(b):
        g = _get(name)
        with g.lock:
            store().flush(g, snapshot=True)
            g.checked = time.monotonic()
    b.clear()


def setup_schema() -> None:
    for stmt in cypher.split_statements(query_text("Q00_schema")):
        raw(stmt)


def reset_all() -> None:
    """Delete the current world's demo graphs (never another world's, and never the chat graphs)."""
    for g in graphs():
        if g == config.EXCHANGE or g.startswith("hosp_") or g.startswith("mem_"):
            drop(g)


def drop_world(w: str) -> None:
    """Delete every graph of a private copy."""
    for g in all_graph_names():
        if w and g.startswith(f"{w}__"):
            drop_real(g)


def event(agent: str, text: str, kind: str = "info") -> None:
    """Append to the agent feed. Events live in the graph so any agent can read them; the number is taken and the
    event written under the graph's lock, so two writers never share one."""
    g = _get(real(config.EXCHANGE))
    with g.lock:
        rows = raw("MATCH (e:Event) RETURN coalesce(max(e.seq), 0) AS s")
        seq = (rows[0]["s"] if rows else 0) + 1
        raw("CREATE (:Event {seq: $seq, at: timestamp(), agent: $agent, text: $text, kind: $kind})",
            {"seq": seq, "agent": agent, "text": text, "kind": kind})


def reset_seq() -> None:
    """Kept for callers from before event numbers were read from the graph each time."""
    return
