"""Runs Cypher (parsed by swapnet/graph/cypher.py) against an in-memory graph (swapnet/graph/store.py).

Expressions compile to Python closures once per query text. MATCH starts from the cheapest node (already bound, an
indexed property, the smallest label) and pushes each WHERE condition down to the point where its variables are bound.
Neighbours are visited in node-id order and labels are scanned in id order, the order FalkorDB returns rows in, so
queries without ORDER BY come back in the same order they did there."""
import math
import re
import threading
import time
from functools import lru_cache

from swapnet.graph import algos
from swapnet.graph import cypher as C
from swapnet.graph.store import Edge, Graph, Node, Path


class QueryError(Exception):
    pass


class Ctx:
    __slots__ = ("graph", "params", "now", "read_only", "aggs", "wrote", "plan")

    def __init__(self, graph: Graph, params: dict, read_only: bool):
        self.graph, self.params, self.read_only = graph, params or {}, read_only
        self.now = int(time.time() * 1000)
        self.aggs = None
        self.wrote = False


class Result:
    def __init__(self, header: list[str], rows: list[dict], wrote: bool):
        self.header, self.rows, self.wrote = header, rows, wrote

    @property
    def result_set(self) -> list[list]:
        return [[r[h] for h in self.header] for r in self.rows]


# ---------------------------------------------------------------- values

def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def eq(a, b):
    if a is None or b is None:
        return None
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if _num(a) and _num(b):
        return a == b
    if isinstance(a, (Node, Edge)) or isinstance(b, (Node, Edge)):
        return a is b or (type(a) is type(b) and a.id == b.id)
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return False
        unknown = False
        for x, y in zip(a, b):
            r = eq(x, y)
            if r is False:
                return False
            if r is None:
                unknown = True
        return None if unknown else True
    if isinstance(a, dict) and isinstance(b, dict):
        if set(a) != set(b):
            return False
        unknown = False
        for k in a:
            r = eq(a[k], b[k])
            if r is False:
                return False
            if r is None:
                unknown = True
        return None if unknown else True
    if isinstance(a, Path) and isinstance(b, Path):
        return [n.id for n in a.nodes] == [n.id for n in b.nodes] and [e.id for e in a.edges] == [e.id for e in b.edges]
    if type(a) is not type(b):
        return False
    return a == b


def compare(a, b):
    """-1/0/1, or None when the two can't be ordered (null, or different types)."""
    if a is None or b is None:
        return None
    if _num(a) and _num(b):
        return (a > b) - (a < b)
    if isinstance(a, str) and isinstance(b, str):
        return (a > b) - (a < b)
    if isinstance(a, bool) and isinstance(b, bool):
        return (a > b) - (a < b)
    if isinstance(a, list) and isinstance(b, list):
        for x, y in zip(a, b):
            c = compare(x, y)
            if c is None:
                return None
            if c:
                return c
        return (len(a) > len(b)) - (len(a) < len(b))
    return None


def hk(v):
    """A hashable key for DISTINCT, grouping and UNION."""
    if v is None:
        return None
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (int, float, str)):
        return v
    if isinstance(v, Node):
        return ("n", v.id)
    if isinstance(v, Edge):
        return ("e", v.id)
    if isinstance(v, list):
        return ("l", tuple(hk(x) for x in v))
    if isinstance(v, dict):
        return ("m", tuple(sorted((k, hk(x)) for k, x in v.items())))
    if isinstance(v, Path):
        return ("p", tuple(n.id for n in v.nodes), tuple(e.id for e in v.edges))
    return ("o", repr(v))


def sort_key(v):
    """Cypher's ordering: maps, nodes, relationships, lists, paths, strings, booleans, numbers, then null last."""
    if v is None:
        return (9, 0)
    if isinstance(v, bool):
        return (7, v)
    if _num(v):
        if isinstance(v, float) and math.isnan(v):
            return (8, 0)
        return (8, v)
    if isinstance(v, str):
        return (6, v)
    if isinstance(v, list):
        return (4, tuple(sort_key(x) for x in v))
    if isinstance(v, Node):
        return (2, v.id)
    if isinstance(v, Edge):
        return (3, v.id)
    if isinstance(v, dict):
        return (1, tuple(sorted((k, sort_key(x)) for k, x in v.items())))
    if isinstance(v, Path):
        return (5, tuple(n.id for n in v.nodes))
    return (0, repr(v))


def truthy(v) -> bool:
    return v is True


def _copy(v):
    """Property values are stored as their own copy, so changing one list never changes another."""
    if isinstance(v, list):
        return [_copy(x) for x in v]
    if isinstance(v, dict):
        return {k: _copy(x) for k, x in v.items()}
    return v


def _check_prop(v):
    if isinstance(v, (Node, Edge, Path)):
        raise QueryError("a node, relationship or path can't be stored as a property")
    if isinstance(v, list) and any(isinstance(x, (Node, Edge, Path)) for x in v):
        raise QueryError("a list of nodes or relationships can't be stored as a property")
    return _copy(v)


def _round(v):
    if v is None:
        return None
    if isinstance(v, int):
        return v
    if math.isnan(v) or math.isinf(v):
        return v
    return float(math.floor(v + 0.5)) if v >= 0 else -float(math.floor(-v + 0.5))


def _fmt_float(v: float) -> str:
    if v.is_integer() and abs(v) < 1e15:
        return f"{v:.6f}"
    return f"{v:.6f}"


def to_string(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return _fmt_float(v)
    if isinstance(v, str):
        return v
    raise QueryError(f"toString can't convert {type(v).__name__}")


def to_integer(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
        return int(v)
    if isinstance(v, str):
        try:
            return int(float(v)) if re.fullmatch(r"\s*-?\d+(\.\d*)?([eE][+-]?\d+)?\s*", v) else None
        except ValueError:
            return None
    return None


def to_float(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return None
    if _num(v):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return None
    return None


def _arith(op, a, b):
    if a is None or b is None:
        return None
    if op == "+":
        if isinstance(a, list):
            return a + b if isinstance(b, list) else a + [b]
        if isinstance(b, list):
            return [a] + b
        if isinstance(a, str) or isinstance(b, str):
            return to_string(a) + to_string(b)
        if _num(a) and _num(b):
            return a + b
        raise QueryError(f"can't add {type(a).__name__} and {type(b).__name__}")
    if not (_num(a) and _num(b)):
        raise QueryError(f"type mismatch: {op} needs numbers")
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if op == "/":
        if isinstance(a, int) and isinstance(b, int):
            if b == 0:
                raise QueryError("division by zero")
            q = abs(a) // abs(b)
            return q if (a >= 0) == (b >= 0) else -q
        if b == 0:
            return math.copysign(math.inf, a) if a else math.nan
        return a / b
    if op == "%":
        if isinstance(a, int) and isinstance(b, int):
            if b == 0:
                raise QueryError("division by zero")
            return int(math.fmod(a, b))
        return math.fmod(a, b) if b else math.nan
    if op == "^":
        return float(a) ** float(b)
    raise QueryError(f"unknown operator {op}")


def _props_of(x):
    if isinstance(x, (Node, Edge)):
        return x.props
    if isinstance(x, dict):
        return x
    return None


# ---------------------------------------------------------------- functions

def _size(v):
    if v is None:
        return None
    if isinstance(v, (list, str)):
        return len(v)
    if isinstance(v, Path):
        return len(v.edges)
    raise QueryError("size() needs a list or a string")


def _length(v):
    if v is None:
        return None
    if isinstance(v, Path):
        return len(v.edges)
    return _size(v)


def _range(a, b, step=1):
    if a is None or b is None:
        return None
    if step == 0:
        raise QueryError("range() step can't be 0")
    return list(range(a, b + (1 if step > 0 else -1), step))


def _replace(s, a, b):
    if s is None or a is None or b is None:
        return None
    return s.replace(a, b)


def _substring(s, start, n=None):
    if s is None:
        return None
    return s[start:] if n is None else s[start:start + n]


def _split(s, d):
    if s is None or d is None:
        return None
    return s.split(d)


def _keys(x):
    if x is None:
        return None
    p = _props_of(x)
    return list(p.keys()) if p is not None else None


def _properties(x):
    if x is None:
        return None
    p = _props_of(x)
    return dict(p) if p is not None else None


def _labels(n):
    return None if n is None else list(n.labels)


def _type(e):
    return None if e is None else e.type


def _id(x):
    return None if x is None else x.id


def _nodes(p):
    return None if p is None else list(p.nodes)


def _rels(p):
    return None if p is None else list(p.edges)


def _head(l):
    return None if not l else l[0]


def _last(l):
    return None if not l else l[-1]


def _tail(l):
    return None if l is None else l[1:]


def _coalesce(*xs):
    for x in xs:
        if x is not None:
            return x
    return None


def _abs(v):
    return None if v is None else abs(v)


def _sqrt(v):
    return None if v is None else math.sqrt(v)


def _ceil(v):
    return None if v is None else float(math.ceil(v))


def _floor(v):
    return None if v is None else float(math.floor(v))


def _lower(s):
    return None if s is None else s.lower()


def _upper(s):
    return None if s is None else s.upper()


def _trim(s):
    return None if s is None else s.strip()


def _reverse(v):
    return None if v is None else v[::-1]


def _start(e):
    return None if e is None else e.src


def _end(e):
    return None if e is None else e.dst


def _to_boolean(v):
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, str):
        return {"true": True, "false": False}.get(v.lower())
    if isinstance(v, int):
        return v != 0
    return None


def _sign(v):
    return None if v is None else (v > 0) - (v < 0)


def _left(s, n):
    return None if s is None else s[:n]


def _right(s, n):
    return None if s is None else s[-n:] if n else ""


FUNCS = {
    "size": _size, "length": _length, "range": _range, "replace": _replace, "substring": _substring, "split": _split,
    "keys": _keys, "properties": _properties, "labels": _labels, "type": _type, "id": _id, "nodes": _nodes,
    "relationships": _rels, "head": _head, "last": _last, "tail": _tail, "coalesce": _coalesce, "abs": _abs,
    "sqrt": _sqrt, "ceil": _ceil, "floor": _floor, "round": _round, "tolower": _lower, "toupper": _upper,
    "trim": _trim, "ltrim": lambda s: None if s is None else s.lstrip(), "rtrim": lambda s: None if s is None else s.rstrip(),
    "reverse": _reverse, "startnode": _start, "endnode": _end, "tostring": to_string, "tointeger": to_integer,
    "tofloat": to_float, "toboolean": _to_boolean, "sign": _sign, "left": _left, "right": _right,
    "exists": lambda v: v is not None, "isempty": lambda v: None if v is None else len(v) == 0,
    "log": lambda v: None if v is None else math.log(v), "exp": lambda v: None if v is None else math.exp(v),
    "rand": lambda: __import__("random").random(), "pi": lambda: math.pi, "e": lambda: math.e,
}


# ---------------------------------------------------------------- free variables (for WHERE pushdown)

def refs(e) -> set[str]:
    out: set[str] = set()
    _refs(e, out)
    return out


def _refs(e, out: set):
    if e is None:
        return
    if isinstance(e, C.Part):
        for n in e.nodes:
            if n.var:
                out.add(n.var)
            for _, x in n.props:
                _refs(x, out)
        for r in e.rels:
            if r.var:
                out.add(r.var)
            for _, x in r.props:
                _refs(x, out)
        return
    if not isinstance(e, tuple):
        return
    k = e[0]
    if k == "var":
        out.add(e[1])
    elif k in ("lit", "param", "countstar"):
        return
    elif k == "listcomp":
        _, var, src, where, proj = e
        _refs(src, out)
        inner: set = set()
        _refs(where, inner)
        _refs(proj, inner)
        out |= inner - {var}
    elif k == "quant":
        _, _, var, src, where = e
        _refs(src, out)
        inner = set()
        _refs(where, inner)
        out |= inner - {var}
    elif k == "reduce":
        _, acc, init, var, src, body = e
        _refs(init, out)
        _refs(src, out)
        inner = set()
        _refs(body, inner)
        out |= inner - {acc, var}
    elif k in ("patpred", "shortest"):
        _refs(e[1], out)
    elif k == "patcomp":
        _refs(e[1], out)
        _refs(e[2], out)
        _refs(e[3], out)
    elif k == "case":
        _refs(e[1], out)
        for w, t in e[2]:
            _refs(w, out)
            _refs(t, out)
        _refs(e[3], out)
    elif k == "call":
        for a in e[2]:
            _refs(a, out)
    elif k == "list":
        for a in e[1]:
            _refs(a, out)
    elif k == "map":
        for _, a in e[1]:
            _refs(a, out)
    else:
        for x in e[1:]:
            if isinstance(x, (tuple, C.Part)):
                _refs(x, out)


def has_agg(e) -> bool:
    """Whether an expression contains an aggregate (outside any comprehension, which has its own scope)."""
    if isinstance(e, list):
        return any(has_agg(x) for x in e)
    if not isinstance(e, tuple) or not e:
        return False
    if e[0] == "countstar":
        return True
    if e[0] == "call" and e[1] in C.AGGREGATES:
        return True
    if e[0] in ("listcomp", "quant", "reduce", "patcomp", "patpred", "shortest", "lit"):
        return False
    return any(has_agg(x) for x in e if isinstance(x, (tuple, list)))


def conjuncts(e) -> list:
    if e is None:
        return []
    if e[0] == "and":
        return conjuncts(e[1]) + conjuncts(e[2])
    return [e]


# ---------------------------------------------------------------- expression compiler

class Compiler:
    """Turns an expression AST into fn(binding, ctx). With `aggs` set, aggregate calls become slots read from
    ctx.aggs, filled per group by the projection."""

    def __init__(self, aggs: list | None = None):
        self.aggs = aggs

    def __call__(self, e):
        return self.comp(e)

    def comp(self, e):
        k = e[0]
        m = getattr(self, "c_" + k)
        return m(e)

    def c_lit(self, e):
        v = e[1]
        return lambda b, c: v

    def c_param(self, e):
        name = e[1]
        return lambda b, c: c.params.get(name)

    def c_var(self, e):
        name = e[1]
        return lambda b, c: b.get(name)

    def c_prop(self, e):
        key = e[2]
        if e[1][0] == "var":
            name = e[1][1]

            def f(b, c):
                o = b.get(name)
                if o is None:
                    return None
                p = o.props if isinstance(o, (Node, Edge)) else o if isinstance(o, dict) else None
                if p is None:
                    raise QueryError(f"can't read property {key} of {type(o).__name__}")
                return p.get(key)
            return f
        inner = self.comp(e[1])

        def g(b, c):
            o = inner(b, c)
            if o is None:
                return None
            p = _props_of(o)
            if p is None:
                raise QueryError(f"can't read property {key} of {type(o).__name__}")
            return p.get(key)
        return g

    def c_index(self, e):
        obj, idx = self.comp(e[1]), self.comp(e[2])

        def f(b, c):
            o, i = obj(b, c), idx(b, c)
            if o is None or i is None:
                return None
            if isinstance(o, list):
                if not isinstance(i, int) or isinstance(i, bool):
                    raise QueryError("list index must be an integer")
                return o[i] if -len(o) <= i < len(o) else None
            p = _props_of(o)
            if p is not None and isinstance(i, str):
                return p.get(i)
            raise QueryError("can't index this value")
        return f

    def c_slice(self, e):
        obj = self.comp(e[1])
        lo = self.comp(e[2]) if e[2] is not None else None
        hi = self.comp(e[3]) if e[3] is not None else None

        def f(b, c):
            o = obj(b, c)
            if o is None:
                return None
            a = lo(b, c) if lo else None
            z = hi(b, c) if hi else None
            if (lo and a is None) or (hi and z is None):
                return None
            return o[a:z]
        return f

    def c_list(self, e):
        fs = [self.comp(x) for x in e[1]]
        return lambda b, c: [f(b, c) for f in fs]

    def c_map(self, e):
        fs = [(k, self.comp(x)) for k, x in e[1]]
        return lambda b, c: {k: f(b, c) for k, f in fs}

    def c_countstar(self, e):
        if self.aggs is None:
            raise QueryError("count(*) outside a projection")
        slot = len(self.aggs)
        self.aggs.append(("countstar", None, False))
        return lambda b, c: c.aggs[slot]

    def c_call(self, e):
        _, name, args, distinct = e
        if name in C.AGGREGATES:
            if self.aggs is None:
                raise QueryError(f"{name}() is only allowed in WITH or RETURN")
            slot = len(self.aggs)
            inner = Compiler(None)
            self.aggs.append((name, [inner.comp(a) for a in args], distinct))
            return lambda b, c: c.aggs[slot]
        if name == "timestamp":
            return lambda b, c: c.now
        fn = FUNCS.get(name)
        if fn is None:
            raise QueryError(f"unknown function {name}()")
        fs = [self.comp(a) for a in args]
        if len(fs) == 1:
            f0 = fs[0]
            return lambda b, c: fn(f0(b, c))
        return lambda b, c: fn(*[f(b, c) for f in fs])

    def c_case(self, e):
        _, subject, whens, default = e
        ws = [(self.comp(w), self.comp(t)) for w, t in whens]
        d = self.comp(default)
        if subject is None:
            def f(b, c):
                for w, t in ws:
                    if w(b, c) is True:
                        return t(b, c)
                return d(b, c)
            return f
        s = self.comp(subject)

        def g(b, c):
            v = s(b, c)
            for w, t in ws:
                if eq(v, w(b, c)) is True:
                    return t(b, c)
            return d(b, c)
        return g

    def c_bin(self, e):
        _, op, l, r = e
        lf, rf = self.comp(l), self.comp(r)
        return lambda b, c: _arith(op, lf(b, c), rf(b, c))

    def c_neg(self, e):
        f = self.comp(e[1])

        def g(b, c):
            v = f(b, c)
            return None if v is None else -v
        return g

    def c_not(self, e):
        f = self.comp(e[1])

        def g(b, c):
            v = f(b, c)
            return None if v is None else not v
        return g

    def c_and(self, e):
        lf, rf = self.comp(e[1]), self.comp(e[2])

        def f(b, c):
            l = lf(b, c)
            if l is False:
                return False
            r = rf(b, c)
            if r is False:
                return False
            if l is None or r is None:
                return None
            return True
        return f

    def c_or(self, e):
        lf, rf = self.comp(e[1]), self.comp(e[2])

        def f(b, c):
            l = lf(b, c)
            if l is True:
                return True
            r = rf(b, c)
            if r is True:
                return True
            if l is None or r is None:
                return None
            return False
        return f

    def c_xor(self, e):
        lf, rf = self.comp(e[1]), self.comp(e[2])

        def f(b, c):
            l, r = lf(b, c), rf(b, c)
            return None if l is None or r is None else l != r
        return f

    def c_cmp(self, e):
        _, op, l, r = e
        lf, rf = self.comp(l), self.comp(r)
        if op == "=":
            return lambda b, c: eq(lf(b, c), rf(b, c))
        if op == "<>":
            def ne(b, c):
                v = eq(lf(b, c), rf(b, c))
                return None if v is None else not v
            return ne

        def f(b, c):
            x = compare(lf(b, c), rf(b, c))
            if x is None:
                return None
            return x < 0 if op == "<" else x > 0 if op == ">" else x <= 0 if op == "<=" else x >= 0
        return f

    def c_in(self, e):
        lf, rf = self.comp(e[1]), self.comp(e[2])

        def f(b, c):
            v, lst = lf(b, c), rf(b, c)
            if lst is None:
                return None
            if not isinstance(lst, list):
                raise QueryError("IN needs a list")
            if v is None:
                return None if lst else False
            unknown = False
            for x in lst:
                r = eq(v, x)
                if r is True:
                    return True
                if r is None:
                    unknown = True
            return None if unknown else False
        return f

    def c_strop(self, e):
        _, op, l, r = e
        lf, rf = self.comp(l), self.comp(r)

        def f(b, c):
            a, z = lf(b, c), rf(b, c)
            if not isinstance(a, str) or not isinstance(z, str):
                return None
            return a.startswith(z) if op == "starts" else a.endswith(z) if op == "ends" else z in a
        return f

    def c_regex(self, e):
        lf, rf = self.comp(e[1]), self.comp(e[2])

        def f(b, c):
            a, z = lf(b, c), rf(b, c)
            if not isinstance(a, str) or not isinstance(z, str):
                return None
            return re.fullmatch(z, a) is not None
        return f

    def c_isnull(self, e):
        f, neg = self.comp(e[1]), e[2]
        if neg:
            return lambda b, c: f(b, c) is not None
        return lambda b, c: f(b, c) is None

    def c_haslabel(self, e):
        f, labels = self.comp(e[1]), e[2]

        def g(b, c):
            n = f(b, c)
            if n is None:
                return None
            return all(l in n.labels for l in labels)
        return g

    def c_listcomp(self, e):
        _, var, src, where, proj = e
        sf = self.comp(src)
        wf = self.comp(where) if where is not None else None
        pf = self.comp(proj) if proj is not None else None

        def f(b, c):
            lst = sf(b, c)
            if lst is None:
                return None
            out = []
            inner = dict(b)
            for x in lst:
                inner[var] = x
                if wf is not None and wf(inner, c) is not True:
                    continue
                out.append(pf(inner, c) if pf is not None else x)
            return out
        return f

    def c_quant(self, e):
        _, kind, var, src, where = e
        sf = self.comp(src)
        wf = self.comp(where) if where is not None else (lambda b, c: True)

        def f(b, c):
            lst = sf(b, c)
            if lst is None:
                return None
            inner = dict(b)
            trues = unknown = 0
            for x in lst:
                inner[var] = x
                r = wf(inner, c)
                if r is True:
                    trues += 1
                    if kind == "any":
                        return True
                    if kind == "none":
                        return False
                elif r is None:
                    unknown += 1
                elif kind == "all":
                    return False
            n = len(lst)
            if kind == "all":
                return None if unknown else True
            if kind == "any":
                return None if unknown else False
            if kind == "none":
                return None if unknown else True
            return None if unknown else trues == 1
        return f

    def c_reduce(self, e):
        _, acc, init, var, src, body = e
        inf, sf, bf = self.comp(init), self.comp(src), self.comp(body)

        def f(b, c):
            lst = sf(b, c)
            if lst is None:
                return None
            inner = dict(b)
            inner[acc] = inf(b, c)
            for x in lst:
                inner[var] = x
                inner[acc] = bf(inner, c)
            return inner[acc]
        return f

    def c_patpred(self, e):
        part = e[1]
        plan = MatchPlan([part], None)
        if len(part.rels) == 1 and not part.rels[0].varlen and not part.rels[0].props and not part.rels[0].var                 and part.nodes[0].var and part.nodes[1].var and not part.nodes[0].props and not part.nodes[1].props                 and part.rels[0].direction != "both" and not part.path_var:
            a, z, r = part.nodes[0], part.nodes[1], part.rels[0]
            types = set(r.types) if r.types else None
            src, dst = (a.var, z.var) if r.direction == "out" else (z.var, a.var)
            la, lz = a.labels, z.labels

            def fast(b, c):
                x, y = b.get(src), b.get(dst)
                if x is None or y is None or not isinstance(x, Node) or not isinstance(y, Node) or src not in b or dst not in b:
                    return slow(b, c)
                na, nz = (x, y) if r.direction == "out" else (y, x)
                if any(l not in na.labels for l in la) or any(l not in nz.labels for l in lz):
                    return False
                for ed in c.graph.edges_between(x, y):
                    if types is None or ed.type in types:
                        return True
                return False

            def slow(b, c):
                for _ in plan.run(b, c, limit=1):
                    return True
                return False
            return fast

        def f(b, c):
            for _ in plan.run(b, c, limit=1):
                return True
            return False
        return f

    def c_patcomp(self, e):
        _, part, where, proj = e
        plan = MatchPlan([part], where)
        pf = self.comp(proj)

        def f(b, c):
            return [pf(r, c) for r in plan.run(b, c)]
        return f

    def c_shortest(self, e):
        part = e[1]
        plan = MatchPlan([part], None)

        def f(b, c):
            for r in plan.run(b, c, limit=1):
                return r.get("\0path")
            return None
        return f


def compile_expr(e, aggs: list | None = None):
    return Compiler(aggs).comp(e)


# ---------------------------------------------------------------- pattern matching

class _Node:
    __slots__ = ("var", "labels", "props")

    def __init__(self, n: C.NodePat):
        self.var, self.labels = n.var, n.labels
        self.props = [(k, compile_expr(v)) for k, v in n.props]


class _Rel:
    __slots__ = ("var", "types", "props", "direction", "varlen")

    def __init__(self, r: C.RelPat):
        self.var = r.var
        self.types = r.types or None
        self.props = [(k, compile_expr(v)) for k, v in r.props]
        self.direction, self.varlen = r.direction, r.varlen


class _Part:
    __slots__ = ("nodes", "rels", "path_var", "shortest", "vars")

    def __init__(self, p: C.Part):
        self.nodes = [_Node(n) for n in p.nodes]
        self.rels = [_Rel(r) for r in p.rels]
        self.path_var = p.path_var
        self.shortest = p.shortest
        vs = [n.var for n in self.nodes if n.var] + [r.var for r in self.rels if r.var]
        if self.path_var:
            vs.append(self.path_var)
        self.vars = vs


def _node_ok(n: Node, pn: _Node, b, c) -> bool:
    for lab in pn.labels:
        if lab not in n.labels:
            return False
    if pn.props:
        props = n.props
        for k, f in pn.props:
            if eq(props.get(k), f(b, c)) is not True:
                return False
    return True


def _edge_ok(e: Edge, pr: _Rel, b, c) -> bool:
    if pr.props:
        for k, f in pr.props:
            if eq(e.props.get(k), f(b, c)) is not True:
                return False
    return True


class MatchPlan:
    """The parts of one MATCH (or a pattern inside an expression) with the WHERE split into conditions, each checked as
    soon as its variables are bound."""

    def __init__(self, parts: list[C.Part], where):
        self.parts = [_Part(p) for p in parts]
        self.match_vars = []
        for p in self.parts:
            for v in p.vars:
                if v not in self.match_vars:
                    self.match_vars.append(v)
        self.conj = [(compile_expr(x), refs(x), x) for x in conjuncts(where)]
        self.or_splits = [self._or_split(x) for _, _, x in self.conj]
        self._mv = frozenset(self.match_vars)
        self._cache: dict = {}

    def _analyse(self, known: frozenset):
        """Which WHERE conditions can run before matching, and which wait for which variable (cached per set of
        variables already bound)."""
        hit = self._cache.get(known)
        if hit is not None:
            return hit
        scope = known | self._mv
        ready_at: dict[str, list] = {}
        upfront = []
        for f, vs, _ in self.conj:
            need = vs & scope
            pending = need - known
            if not pending:
                upfront.append(f)
            else:
                for v in pending:
                    ready_at.setdefault(v, []).append((f, tuple(need)))
        out = (ready_at, upfront)
        if len(self._cache) < 64:
            self._cache[known] = out
        return out

    @staticmethod
    def _or_split(x):
        """(a = n OR b = n): each side binds a pattern variable to a known one, so it can be matched from there."""
        if x[0] != "or":
            return None
        sides, stack = [], [x]
        while stack:
            y = stack.pop()
            if y[0] == "or":
                stack += [y[2], y[1]]
            elif y[0] == "cmp" and y[1] == "=" and y[2][0] == "var" and y[3][0] == "var":
                sides.append((y[2][1], y[3][1]))
            else:
                return None
        return sides

    def run(self, row: dict, c: Ctx, limit: int | None = None):
        """Yield one binding dict per match, each extending `row`."""
        known = frozenset(row)
        mv = self._mv
        ready_at, upfront = self._analyse(known)
        for f in upfront:
            if f(row, c) is not True:
                return
        # OR-expansion: match once per side with that side's variable bound, then merge in pattern order.
        for split in self.or_splits:
            if not split:
                continue
            branches = []
            for x, y in split:
                if x in mv and x not in known and y in known:
                    branches.append((x, row[y]))
                elif y in mv and y not in known and x in known:
                    branches.append((y, row[x]))
                else:
                    branches = None
                    break
            if not branches:
                continue
            seen, results = set(), []
            for var, val in branches:
                if val is None:
                    continue
                b = dict(row)
                b[var] = val
                for r in self._match(b, c, ready_at, known | {var}, None, pre_bound=var):
                    key = tuple(hk(r.get(v)) for v in self.match_vars)
                    if key not in seen:
                        seen.add(key)
                        results.append(r)
            order = [v for v in self.match_vars if v in mv]
            results.sort(key=lambda r: tuple(sort_key(r.get(v)) for v in order))
            n = 0
            for r in results:
                yield r
                n += 1
                if limit and n >= limit:
                    return
            return
        yield from self._match(dict(row), c, ready_at, known, limit)

    def _match(self, b: dict, c: Ctx, ready_at: dict, known: set, limit, pre_bound: str | None = None):
        used: set[int] = set()
        count = [0]
        out = []
        g = c.graph
        parts = self.parts

        def check(var: str) -> bool:
            for f, need in ready_at.get(var, ()):
                if all(v in b for v in need):
                    if f(b, c) is not True:
                        return False
            return True

        def emit():
            out.append(dict(b))

        if pre_bound is not None and not check(pre_bound):
            return

        def do_part(pi: int):
            if limit and count[0] >= limit:
                return
            if pi == len(parts):
                count[0] += 1
                emit()
                return
            p = parts[pi]
            if p.shortest:
                yield_shortest(pi, p)
                return
            nn = len(p.nodes)
            cur: list = [None] * nn
            cur_edges: list = [None] * len(p.rels)

            # choose the start node
            best, best_cost, best_cands = 0, None, None
            for i, pn in enumerate(p.nodes):
                if pn.var and pn.var in b:
                    v = b[pn.var]
                    cands = [] if v is None else [v]
                    cost = -1
                else:
                    cands = None
                    cost = None
                    for lab in pn.labels:
                        for k, f in pn.props:
                            try:
                                val = f(b, c)
                            except Exception:
                                continue
                            hit = g.lookup(lab, k, val)
                            if hit is not None:
                                cands = list(hit)
                                cost = len(cands)
                                break
                        if cands is not None:
                            break
                    if cands is None:
                        if pn.labels:
                            lab = min(pn.labels, key=g.label_count)
                            cost = g.label_count(lab)
                        else:
                            cost = len(g.nodes)
                if best_cost is None or cost < best_cost:
                    best, best_cost, best_cands = i, cost, cands
            s = best
            ps = p.nodes[s]
            if best_cands is None:
                if ps.labels:
                    lab = min(ps.labels, key=g.label_count)
                    best_cands = list(g.label_nodes(lab))
                else:
                    best_cands = list(g.all_nodes())
            steps = [(i, i, i + 1, True) for i in range(s, nn - 1)] + [(i - 1, i, i - 1, False) for i in range(s, 0, -1)]

            def bind_node(idx: int, n: Node) -> int:
                """0: no match; 1: matched a variable that was already bound (or none); 2: bound a new variable."""
                pn = p.nodes[idx]
                if pn.var:
                    if pn.var in b:
                        if b[pn.var] is not n or not _node_ok(n, pn, b, c):
                            return 0
                        cur[idx] = n
                        return 1
                    if not _node_ok(n, pn, b, c):
                        return 0
                    b[pn.var] = n
                    cur[idx] = n
                    if not check(pn.var):
                        del b[pn.var]
                        cur[idx] = None
                        return 0
                    return 2
                if not _node_ok(n, pn, b, c):
                    return 0
                cur[idx] = n
                return 1

            def unbind_node(idx: int, how: int):
                if how == 2:
                    del b[p.nodes[idx].var]
                cur[idx] = None

            def candidates(rel: _Rel, frm: Node, fwd: bool, target: Node | None):
                """(edge, other end) pairs for one hop, in neighbour-id order."""
                d = rel.direction
                follow_out = (d == "out") == fwd if d != "both" else None
                out_list = []
                if follow_out is None:
                    lists = [(g.out_edges(frm, rel.types), True), (g.in_edges(frm, rel.types), False)]
                else:
                    lists = [(g.out_edges(frm, rel.types) if follow_out else g.in_edges(frm, rel.types), follow_out)]
                for lst, is_out in lists:
                    if target is not None:
                        pair = g.edges_between(frm, target) if is_out else g.edges_between(target, frm)
                        if len(pair) < len(lst):
                            for e in pair:
                                if rel.types is None or e.type in rel.types:
                                    out_list.append((e, target))
                            continue
                    for e in lst:
                        other = e.dst if is_out else e.src
                        if target is not None and other is not target:
                            continue
                        out_list.append((e, other))
                if follow_out is None and len(lists) > 1:
                    out_list.sort(key=lambda x: (x[1].id, x[0].id))
                return out_list

            def varlen_paths(rel: _Rel, frm: Node, fwd: bool, target: Node | None):
                lo, hi = rel.varlen
                results = []
                if lo == 0 and (target is None or target is frm):
                    results.append(([], frm))

                def dfs(node: Node, path: list):
                    if len(path) >= hi:
                        return
                    for e, other in candidates(rel, node, fwd, None):
                        if e.id in used or any(e is x for x in path):
                            continue
                        if not _edge_ok(e, rel, b, c):
                            continue
                        path.append(e)
                        if len(path) >= lo and (target is None or other is target):
                            results.append((list(path), other))
                        dfs(other, path)
                        path.pop()
                dfs(frm, [])
                return results

            def step(k: int):
                if limit and count[0] >= limit:
                    return
                if k == len(steps):
                    finish()
                    return
                ri, fi, ti, fwd = steps[k]
                rel = p.rels[ri]
                frm = cur[fi]
                tpn = p.nodes[ti]
                target = None
                if tpn.var and tpn.var in b:
                    target = b[tpn.var]
                    if target is None:
                        return
                elif cur[ti] is not None:
                    target = cur[ti]
                if rel.varlen:
                    for path, other in varlen_paths(rel, frm, fwd, target):
                        ordered = path if fwd else path[::-1]
                        if rel.var and rel.var in b:
                            bound = b[rel.var]
                            if not isinstance(bound, list) or [e.id for e in bound] != [e.id for e in ordered]:
                                continue
                        how = bind_node(ti, other)
                        if not how:
                            continue
                        added_var = False
                        if rel.var and rel.var not in b:
                            b[rel.var] = ordered
                            if not check(rel.var):
                                del b[rel.var]
                                unbind_node(ti, how)
                                continue
                            added_var = True
                        cur_edges[ri] = ordered
                        for e in path:
                            used.add(e.id)
                        step(k + 1)
                        for e in path:
                            used.discard(e.id)
                        cur_edges[ri] = None
                        if added_var:
                            del b[rel.var]
                        unbind_node(ti, how)
                    return
                for e, other in candidates(rel, frm, fwd, target):
                    if e.id in used:
                        continue
                    if rel.var and rel.var in b:
                        if b[rel.var] is not e:
                            continue
                    if not _edge_ok(e, rel, b, c):
                        continue
                    how = bind_node(ti, other)
                    if not how:
                        continue
                    added_var = False
                    if rel.var and rel.var not in b:
                        b[rel.var] = e
                        if not check(rel.var):
                            del b[rel.var]
                            unbind_node(ti, how)
                            continue
                        added_var = True
                    used.add(e.id)
                    cur_edges[ri] = e
                    step(k + 1)
                    cur_edges[ri] = None
                    used.discard(e.id)
                    if added_var:
                        del b[rel.var]
                    unbind_node(ti, how)

            def finish():
                if p.path_var:
                    nodes, edges = [cur[0]], []
                    for i, r in enumerate(p.rels):
                        es = cur_edges[i]
                        if isinstance(es, list):
                            n = cur[i]
                            for e in es:
                                n = e.dst if e.src is n else e.src
                                edges.append(e)
                                nodes.append(n)
                            nodes[-1] = cur[i + 1]
                        else:
                            edges.append(es)
                            nodes.append(cur[i + 1])
                    b[p.path_var] = Path(nodes, edges)
                    if not check(p.path_var):
                        del b[p.path_var]
                        return
                    do_part(pi + 1)
                    del b[p.path_var]
                    return
                do_part(pi + 1)

            for n in best_cands:
                if limit and count[0] >= limit:
                    return
                how = bind_node(s, n)
                if not how:
                    continue
                step(0)
                unbind_node(s, how)

        def yield_shortest(pi: int, p: _Part):
            if len(p.rels) != 1 or not p.rels[0].varlen:
                raise QueryError("shortestPath needs one variable-length relationship")
            a = b.get(p.nodes[0].var) if p.nodes[0].var else None
            z = b.get(p.nodes[1].var) if p.nodes[1].var else None
            if a is None or z is None:
                return
            rel = p.rels[0]
            lo, hi = rel.varlen
            follow_out = rel.direction != "in"
            prev: dict[int, tuple] = {a.id: None}
            frontier, depth, found = [a], 0, None
            while frontier and depth < hi and found is None:
                depth += 1
                nxt = []
                for n in frontier:
                    lst = []
                    if rel.direction in ("out", "both"):
                        lst += [(e, e.dst) for e in g.out_edges(n, rel.types)]
                    if rel.direction in ("in", "both"):
                        lst += [(e, e.src) for e in g.in_edges(n, rel.types)]
                    for e, other in lst:
                        if other.id in prev or not _edge_ok(e, rel, b, c):
                            continue
                        prev[other.id] = (n, e)
                        if other is z and depth >= lo:
                            found = other
                            break
                        nxt.append(other)
                    if found is not None:
                        break
                frontier = nxt
            if found is None:
                return
            nodes, edges, n = [z], [], z
            while prev[n.id] is not None:
                pn, e = prev[n.id]
                edges.append(e)
                nodes.append(pn)
                n = pn
            b["\0path"] = Path(nodes[::-1], edges[::-1])
            if p.path_var:
                b[p.path_var] = b["\0path"]
            do_part(pi + 1)
            b.pop("\0path", None)
            if p.path_var:
                b.pop(p.path_var, None)

        do_part(0)
        yield from out


# ---------------------------------------------------------------- clauses

def _new_vars(parts: list[_Part], row: dict) -> list[str]:
    out = []
    for p in parts:
        for v in p.vars:
            if v not in row and v not in out:
                out.append(v)
    return out


class CMatch:
    def __init__(self, cl: C.Match):
        self.plan = MatchPlan(cl.parts, cl.where)
        self.optional = cl.optional

    def run(self, rows, c):
        out = []
        for row in rows:
            got = False
            for r in self.plan.run(row, c):
                out.append(r)
                got = True
            if not got and self.optional:
                r = dict(row)
                for v in _new_vars(self.plan.parts, row):
                    r[v] = None
                out.append(r)
        return out


class CUnwind:
    def __init__(self, cl: C.Unwind):
        self.f, self.var = compile_expr(cl.expr), cl.var

    def run(self, rows, c):
        out = []
        for row in rows:
            v = self.f(row, c)
            if v is None:
                continue
            for x in (v if isinstance(v, list) else [v]):
                r = dict(row)
                r[self.var] = x
                out.append(r)
        return out


def _agg(name: str, vals: list, distinct: bool):
    if name == "count":
        vals = [v for v in vals if v is not None]
        if distinct:
            return len({hk(v) for v in vals})
        return len(vals)
    vals = [v for v in vals if v is not None]
    if distinct:
        seen, uniq = set(), []
        for v in vals:
            k = hk(v)
            if k not in seen:
                seen.add(k)
                uniq.append(v)
        vals = uniq
    if name == "collect":
        return vals
    if name == "sum":
        if not vals:
            return 0
        s = 0
        for v in vals:
            s = s + v
        return s
    if name == "avg":
        return (sum(vals) / len(vals)) if vals else None
    if name in ("min", "max"):
        if not vals:
            return None
        best = vals[0]
        for v in vals[1:]:
            if name == "min" and sort_key(v) < sort_key(best):
                best = v
            if name == "max" and sort_key(v) > sort_key(best):
                best = v
        return best
    if name in ("stdev", "stdevp"):
        if len(vals) < (2 if name == "stdev" else 1):
            return 0.0
        m = sum(vals) / len(vals)
        d = len(vals) - (1 if name == "stdev" else 0)
        return math.sqrt(sum((v - m) ** 2 for v in vals) / d)
    raise QueryError(f"unsupported aggregate {name}")


class CProjection:
    def __init__(self, cl: C.Projection):
        self.kind, self.distinct, self.star = cl.kind, cl.distinct, cl.star
        self.aggs: list = []
        self.items = []
        self.grouping = any(has_agg(e) for e, _ in cl.items)
        for e, alias in cl.items:
            if has_agg(e):
                self.items.append((alias, compile_expr(e, self.aggs), True))
            else:
                self.items.append((alias, compile_expr(e), False))
        self.order = [(compile_expr(e), desc, has_agg(e), e) for e, desc in cl.order]
        if any(a for _, _, a, _ in self.order):
            raise QueryError("aggregates in ORDER BY are not supported; alias them in the projection")
        self.skip = compile_expr(cl.skip) if cl.skip is not None else None
        self.limit = compile_expr(cl.limit) if cl.limit is not None else None
        self.where = compile_expr(cl.where) if cl.where is not None else None
        self.columns = [a for a, _, _ in self.items]

    def run(self, rows, c):
        star_cols: list[str] = []
        if self.star and rows:
            star_cols = [k for k in rows[0] if not k.startswith("\0")]
        if self.grouping:
            groups: dict = {}
            order = []
            key_items = [(a, f) for a, f, agg in self.items if not agg]
            for row in rows:
                kv = [f(row, c) for _, f in key_items]
                k = tuple(hk(v) for v in kv)
                gr = groups.get(k)
                if gr is None:
                    gr = groups[k] = (kv, [])
                    order.append(k)
                gr[1].append(row)
            if not rows and not key_items:
                groups[()] = ([], [])
                order.append(())
            out = []
            for k in order:
                kv, grows = groups[k]
                vals = []
                for name, args, distinct in self.aggs:
                    if name == "countstar":
                        vals.append(len(grows))
                    else:
                        f = args[0] if args else (lambda b, cc: None)
                        vals.append(_agg(name, [f(r, c) for r in grows], distinct))
                c.aggs = vals
                rep = grows[0] if grows else {}
                r = {}
                ki = 0
                for alias, f, agg in self.items:
                    if agg:
                        r[alias] = f(rep, c)
                    else:
                        r[alias] = kv[ki]
                        ki += 1
                out.append(r)
            c.aggs = None
            scoped = [(r, r) for r in out]
        else:
            out = []
            scoped = []
            for row in rows:
                r = {k: row[k] for k in star_cols}
                for alias, f, _ in self.items:
                    r[alias] = f(row, c)
                out.append(r)
                scoped.append((r, row))
        if self.distinct:
            seen, kept = set(), []
            for r, s in scoped:
                k = tuple(hk(v) for v in r.values())
                if k not in seen:
                    seen.add(k)
                    kept.append((r, s))
            scoped = kept
        if self.order:
            for f, desc, _, _ in reversed(self.order):
                def key(pair, f=f):
                    r, src = pair
                    if src is r:
                        return sort_key(f(r, c))
                    merged = dict(src)
                    merged.update(r)
                    return sort_key(f(merged, c))
                scoped.sort(key=key, reverse=desc)
        result = [r for r, _ in scoped]
        if self.skip is not None:
            result = result[int(self.skip({}, c) or 0):]
        if self.limit is not None:
            lim = self.limit({}, c)
            if lim is not None:
                result = result[:int(lim)]
        if self.where is not None:
            result = [r for r in result if self.where(r, c) is True]
        return result


class CCreate:
    def __init__(self, cl: C.Create):
        self.parts = [_Part(p) for p in cl.parts]

    def run(self, rows, c):
        _guard(c)
        out = []
        for row in rows:
            b = dict(row)
            for p in self.parts:
                create_part(p, b, c)
            out.append(b)
        return out


def create_part(p: _Part, b: dict, c: Ctx, existing: dict | None = None) -> None:
    g = c.graph
    nodes = []
    for pn in p.nodes:
        if pn.var and pn.var in b:
            n = b[pn.var]
            if n is None:
                raise QueryError(f"can't create a relationship from or to a null node ({pn.var})")
            nodes.append(n)
            continue
        props = {}
        for k, f in pn.props:
            v = f(b, c)
            if v is not None:
                props[k] = _check_prop(v)
        n = g.add_node(pn.labels, props)
        c.wrote = True
        if pn.var:
            b[pn.var] = n
        nodes.append(n)
    edges = []
    for i, pr in enumerate(p.rels):
        if pr.varlen:
            raise QueryError("can't create a variable-length relationship")
        if not pr.types or len(pr.types) != 1:
            raise QueryError("a created relationship needs exactly one type")
        props = {}
        for k, f in pr.props:
            v = f(b, c)
            if v is not None:
                props[k] = _check_prop(v)
        a, z = nodes[i], nodes[i + 1]
        if pr.direction == "in":
            a, z = z, a
        if pr.var and pr.var in b:
            raise QueryError(f"relationship variable {pr.var} is already bound")
        e = g.add_edge(pr.types[0], a, z, props)
        c.wrote = True
        if pr.var:
            b[pr.var] = e
        edges.append(e)
    if p.path_var:
        b[p.path_var] = Path(nodes, edges)


class CMerge:
    def __init__(self, cl: C.Merge):
        self.part = _Part(cl.part)
        self.plan = MatchPlan([cl.part], None)
        self.on_create = [_compile_set(i) for i in cl.on_create]
        self.on_match = [_compile_set(i) for i in cl.on_match]

    def run(self, rows, c):
        _guard(c)
        out = []
        for row in rows:
            found = list(self.plan.run(row, c))
            if found:
                for r in found:
                    for s in self.on_match:
                        s(r, c)
                    out.append(r)
            else:
                b = dict(row)
                create_part(self.part, b, c)
                for s in self.on_create:
                    s(b, c)
                out.append(b)
        return out


def _compile_set(item):
    kind = item[0]
    if kind == "prop":
        _, target, key, value = item
        tf, vf = compile_expr(target), compile_expr(value)

        def f(b, c):
            x = tf(b, c)
            if x is None:
                return
            if not isinstance(x, (Node, Edge)):
                raise QueryError("SET needs a node or relationship")
            c.graph.set_prop(x, key, _check_prop(vf(b, c)))
            c.wrote = True
        return f
    if kind in ("merge", "replace"):
        _, target, value = item
        tf, vf = compile_expr(target), compile_expr(value)

        def g(b, c):
            x = tf(b, c)
            if x is None:
                return
            m = vf(b, c)
            if isinstance(m, (Node, Edge)):
                m = m.props
            if m is None:
                m = {}
            if not isinstance(m, dict):
                raise QueryError("SET += needs a map")
            if kind == "replace":
                for k in list(x.props):
                    if k not in m:
                        c.graph.set_prop(x, k, None)
            for k, v in m.items():
                c.graph.set_prop(x, k, _check_prop(v))
            c.wrote = True
        return g
    if kind == "label":
        _, target, labels = item
        tf = compile_expr(target)

        def h(b, c):
            x = tf(b, c)
            if x is None:
                return
            c.graph.add_labels(x, labels)
            c.wrote = True
        return h
    raise QueryError(f"unsupported SET item {kind}")


class CSet:
    def __init__(self, cl: C.SetClause):
        self.items = [_compile_set(i) for i in cl.items]

    def run(self, rows, c):
        _guard(c)
        for row in rows:
            for s in self.items:
                s(row, c)
        return rows


class CDelete:
    def __init__(self, cl: C.Delete):
        self.fs = [compile_expr(e) for e in cl.exprs]

    def run(self, rows, c):
        _guard(c)
        nodes, edges = [], []
        for row in rows:
            for f in self.fs:
                x = f(row, c)
                for y in (x if isinstance(x, list) else [x]):
                    if y is None:
                        continue
                    if isinstance(y, Node):
                        nodes.append(y)
                    elif isinstance(y, Edge):
                        edges.append(y)
                    elif isinstance(y, Path):
                        edges += y.edges
                        nodes += y.nodes
                    else:
                        raise QueryError("DELETE needs nodes, relationships or paths")
        for e in edges:
            c.graph.delete_edge(e)
        for n in nodes:
            c.graph.delete_node(n)
        if nodes or edges:
            c.wrote = True
        return rows


class CRemove:
    def __init__(self, cl: C.Remove):
        self.items = []
        for it in cl.items:
            self.items.append((it[0], compile_expr(it[1]), it[2]))

    def run(self, rows, c):
        _guard(c)
        for row in rows:
            for kind, tf, what in self.items:
                x = tf(row, c)
                if x is None:
                    continue
                if kind == "prop":
                    c.graph.set_prop(x, what, None)
                else:
                    c.graph.remove_labels(x, what)
                c.wrote = True
        return rows


class CForeach:
    def __init__(self, cl: C.Foreach):
        self.var, self.f = cl.var, compile_expr(cl.expr)
        self.body = [compile_clause(x) for x in cl.body]

    def run(self, rows, c):
        _guard(c)
        for row in rows:
            lst = self.f(row, c)
            if lst is None:
                continue
            for x in (lst if isinstance(lst, list) else [lst]):
                inner = [dict(row, **{self.var: x})]
                for cl in self.body:
                    inner = cl.run(inner, c)
        return rows


class CCall:
    def __init__(self, cl: C.Call):
        self.proc = cl.proc.lower()
        self.args = [compile_expr(a) for a in cl.args]
        self.yields = cl.yields
        self.where = compile_expr(cl.where) if cl.where is not None else None
        if self.proc not in algos.PROCEDURES:
            raise QueryError(f"unknown procedure {cl.proc}")

    def run(self, rows, c):
        out = []
        for row in rows:
            args = [f(row, c) for f in self.args]
            for rec in algos.PROCEDURES[self.proc](c.graph, *args):
                r = dict(row)
                for field, alias in self.yields:
                    if field not in rec:
                        raise QueryError(f"{self.proc} has no field {field}")
                    r[alias] = rec[field]
                if self.where is None or self.where(r, c) is True:
                    out.append(r)
        return out


class CNoOp:
    def __init__(self, cl):
        pass

    def run(self, rows, c):
        return rows


def _guard(c: Ctx):
    if c.read_only:
        raise QueryError("this query is read-only and may not write to the graph")


_CLAUSES = {C.Match: CMatch, C.Unwind: CUnwind, C.Projection: CProjection, C.Create: CCreate, C.Merge: CMerge,
            C.SetClause: CSet, C.Delete: CDelete, C.Remove: CRemove, C.Foreach: CForeach, C.Call: CCall, C.NoOp: CNoOp}


def compile_clause(cl):
    return _CLAUSES[type(cl)](cl)


class Plan:
    def __init__(self, q: C.Query):
        self.parts = [[compile_clause(cl) for cl in part] for part in q.parts]
        self.union_all = q.union_all
        self.writes = C.has_writes(q)
        last = [p[-1] for p in self.parts]
        self.columns = last[0].columns if isinstance(last[0], CProjection) and last[0].kind == "RETURN" else []

    def run(self, c: Ctx) -> Result:
        results = []
        for part in self.parts:
            rows = [{}]
            for cl in part:
                rows = cl.run(rows, c)
            is_return = isinstance(part[-1], CProjection) and part[-1].kind == "RETURN"
            results.append((part[-1].columns if is_return else [], rows if is_return else []))
        header = results[0][0]
        if len(results) == 1:
            return Result(header, results[0][1], c.wrote)
        out, seen = [], set()
        distinct = not all(self.union_all)
        for i, (cols, rows) in enumerate(results):
            if cols != header:
                raise QueryError("every part of a UNION must return the same columns")
            for r in rows:
                if distinct:
                    k = tuple(hk(r[h]) for h in header)
                    if k in seen:
                        continue
                    seen.add(k)
                out.append(r)
        return Result(header, out, c.wrote)


_plans: dict[str, Plan] = {}
_plans_lock = threading.Lock()


def plan(text: str) -> Plan:
    p = _plans.get(text)
    if p is None:
        p = Plan(C.parse(text))
        with _plans_lock:
            if len(_plans) > 2000:
                _plans.clear()
            _plans[text] = p
    return p


def execute(graph: Graph, text: str, params: dict | None = None, read_only: bool = False) -> Result:
    p = plan(text)
    if read_only and p.writes:
        raise QueryError("this query is read-only and may not write to the graph")
    return p.run(Ctx(graph, params or {}, read_only))
