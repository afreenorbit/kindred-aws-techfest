"""A parser for the Cypher KindRed runs: the openCypher subset its named queries and inline statements use (MATCH,
OPTIONAL MATCH, WHERE, WITH, UNWIND, RETURN, UNION, CREATE, MERGE, SET, DELETE, REMOVE, FOREACH, CALL ... YIELD,
pattern predicates and comprehensions, variable-length paths and shortestPath).

The output is a small AST of tuples and dataclasses that swapnet/graph/engine.py compiles and runs against the in-memory
graph (swapnet/graph/store.py). Nothing here touches data."""
import re
from dataclasses import dataclass, field


class CypherError(Exception):
    pass


_TOKEN = re.compile(r"""
  (?P<ws>\s+)
 |(?P<comment>//[^\n]*)
 |(?P<string>'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")
 |(?P<number>\d+\.\d+(?:[eE][+-]?\d+)?|\d+[eE][+-]?\d+|\d+)
 |(?P<param>\$[A-Za-z_][A-Za-z0-9_]*)
 |(?P<name>[A-Za-z_][A-Za-z0-9_]*)
 |(?P<bquote>`[^`]*`)
 |(?P<op>\.\.|<>|!=|<=|>=|\+=|=~|->|<-|[-+*/%^=<>(){}\[\],.:|;])
""", re.X)

_ESC = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"'}


@dataclass
class Tok:
    kind: str      # name, string, number, param, op, eof
    value: object
    pos: int
    end: int

    def kw(self, *words: str) -> bool:
        return self.kind == "name" and self.value.upper() in words

    def op(self, *ops: str) -> bool:
        return self.kind == "op" and self.value in ops


def tokenize(text: str) -> list[Tok]:
    out, i = [], 0
    while i < len(text):
        m = _TOKEN.match(text, i)
        if not m:
            raise CypherError(f"unexpected character {text[i]!r} at {i}")
        kind = m.lastgroup
        v = m.group(kind)
        if kind == "string":
            body, s, j = v[1:-1], [], 0
            while j < len(body):
                if body[j] == "\\" and j + 1 < len(body):
                    s.append(_ESC.get(body[j + 1], body[j + 1]))
                    j += 2
                else:
                    s.append(body[j])
                    j += 1
            out.append(Tok("string", "".join(s), m.start(), m.end()))
        elif kind == "number":
            out.append(Tok("number", float(v) if ("." in v or "e" in v.lower()) else int(v), m.start(), m.end()))
        elif kind == "param":
            out.append(Tok("param", v[1:], m.start(), m.end()))
        elif kind == "name":
            out.append(Tok("name", v, m.start(), m.end()))
        elif kind == "bquote":
            out.append(Tok("name", v[1:-1], m.start(), m.end()))
        elif kind == "op":
            out.append(Tok("op", "<>" if v == "!=" else v, m.start(), m.end()))
        i = m.end()
    out.append(Tok("eof", None, len(text), len(text)))
    return out


# ---------------------------------------------------------------- AST

@dataclass
class NodePat:
    var: str | None
    labels: list[str]
    props: list[tuple[str, tuple]]


@dataclass
class RelPat:
    var: str | None
    types: list[str]
    props: list[tuple[str, tuple]]
    direction: str                 # 'out' (a)-->(b), 'in' (a)<--(b), 'both'
    varlen: tuple[int, int] | None  # (min, max) for *min..max


@dataclass
class Part:
    nodes: list[NodePat]
    rels: list[RelPat]
    path_var: str | None = None
    shortest: str | None = None     # 'shortest' / 'all'


@dataclass
class Match:
    optional: bool
    parts: list[Part]
    where: tuple | None


@dataclass
class Unwind:
    expr: tuple
    var: str


@dataclass
class Projection:
    kind: str                      # 'WITH' / 'RETURN'
    distinct: bool
    items: list[tuple[tuple, str]]  # (expr, alias)
    order: list[tuple[tuple, bool]] = field(default_factory=list)  # (expr, descending)
    skip: tuple | None = None
    limit: tuple | None = None
    where: tuple | None = None
    star: bool = False


@dataclass
class Create:
    parts: list[Part]


@dataclass
class Merge:
    part: Part
    on_create: list
    on_match: list


@dataclass
class SetClause:
    items: list   # ('prop', target_expr, key, value) | ('merge', var, expr) | ('replace', var, expr) | ('label', var, labels)


@dataclass
class Delete:
    detach: bool
    exprs: list[tuple]


@dataclass
class Remove:
    items: list   # ('prop', target_expr, key) | ('label', var, labels)


@dataclass
class Foreach:
    var: str
    expr: tuple
    body: list


@dataclass
class Call:
    proc: str
    args: list[tuple]
    yields: list[tuple[str, str]]   # (field, alias)
    where: tuple | None


@dataclass
class NoOp:
    what: str


@dataclass
class Query:
    parts: list[list]               # each a list of clauses; UNION between them
    union_all: list[bool]


WRITE_CLAUSES = (Create, Merge, SetClause, Delete, Remove, Foreach)
AGGREGATES = {"count", "sum", "avg", "min", "max", "collect", "stdev", "stdevp", "percentilecont", "percentiledisc"}


# ---------------------------------------------------------------- parser

class Parser:
    def __init__(self, text: str):
        self.text = text
        self.toks = tokenize(text)
        self.i = 0

    # -- token helpers
    @property
    def t(self) -> Tok:
        return self.toks[self.i]

    def peek(self, k: int = 1) -> Tok:
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def next(self) -> Tok:
        t = self.toks[self.i]
        self.i += 1
        return t

    def error(self, what: str):
        t = self.t
        near = self.text[max(0, t.pos - 30):t.pos + 30].replace("\n", " ")
        raise CypherError(f"{what} at position {t.pos} (near: ...{near}...)")

    def expect_op(self, op: str) -> Tok:
        if not self.t.op(op):
            self.error(f"expected {op!r}")
        return self.next()

    def expect_kw(self, *words: str) -> Tok:
        if not self.t.kw(*words):
            self.error(f"expected {' '.join(words)}")
        return self.next()

    def accept_op(self, op: str) -> bool:
        if self.t.op(op):
            self.i += 1
            return True
        return False

    def accept_kw(self, *words: str) -> bool:
        if self.t.kw(*words):
            self.i += 1
            return True
        return False

    def name(self) -> str:
        if self.t.kind != "name":
            self.error("expected a name")
        return self.next().value

    # -- query
    def parse(self) -> Query:
        parts, alls = [self.single()], []
        while self.t.kw("UNION"):
            self.next()
            alls.append(self.accept_kw("ALL"))
            parts.append(self.single())
        while self.accept_op(";"):
            pass
        if self.t.kind != "eof":
            self.error("unexpected input")
        return Query(parts, alls)

    def single(self) -> list:
        clauses = []
        while True:
            c = self.clause()
            if c is None:
                break
            clauses.append(c)
        if not clauses:
            self.error("expected a clause")
        return clauses

    def clause(self):
        t = self.t
        if t.kw("MATCH"):
            self.next()
            return self.match(False)
        if t.kw("OPTIONAL"):
            self.next()
            self.expect_kw("MATCH")
            return self.match(True)
        if t.kw("UNWIND"):
            self.next()
            e = self.expr()
            self.expect_kw("AS")
            return Unwind(e, self.name())
        if t.kw("WITH"):
            self.next()
            return self.projection("WITH")
        if t.kw("RETURN"):
            self.next()
            return self.projection("RETURN")
        if t.kw("CREATE"):
            self.next()
            if self.t.kw("INDEX", "CONSTRAINT") or (self.t.kw("FULLTEXT", "VECTOR", "RANGE")):
                return self.skip_index("CREATE")
            return Create(self.pattern_list())
        if t.kw("DROP") and self.peek().kw("INDEX", "CONSTRAINT"):
            return self.skip_index("DROP")
        if t.kw("MERGE"):
            self.next()
            part = self.pattern_part()
            on_create, on_match = [], []
            while self.t.kw("ON"):
                self.next()
                if self.accept_kw("CREATE"):
                    self.expect_kw("SET")
                    on_create += self.set_items()
                else:
                    self.expect_kw("MATCH")
                    self.expect_kw("SET")
                    on_match += self.set_items()
            return Merge(part, on_create, on_match)
        if t.kw("SET"):
            self.next()
            return SetClause(self.set_items())
        if t.kw("DETACH"):
            self.next()
            self.expect_kw("DELETE")
            return Delete(True, self.expr_list())
        if t.kw("DELETE"):
            self.next()
            return Delete(False, self.expr_list())
        if t.kw("REMOVE"):
            self.next()
            items = []
            while True:
                target = self.postfix(self.atom(), stop_at_prop=True)
                if self.t.op(":"):
                    items.append(("label", target, self.labels()))
                elif self.accept_op("."):
                    items.append(("prop", target, self.name()))
                else:
                    self.error("expected a property or label to remove")
                if not self.accept_op(","):
                    break
            return Remove(items)
        if t.kw("FOREACH"):
            self.next()
            self.expect_op("(")
            var = self.name()
            self.expect_kw("IN")
            e = self.expr()
            self.expect_op("|")
            body = []
            while not self.t.op(")"):
                c = self.clause()
                if c is None:
                    self.error("expected a clause inside FOREACH")
                body.append(c)
            self.expect_op(")")
            return Foreach(var, e, body)
        if t.kw("CALL"):
            self.next()
            proc = [self.name()]
            while self.accept_op("."):
                proc.append(self.name())
            self.expect_op("(")
            args = []
            if not self.t.op(")"):
                args = self.expr_list()
            self.expect_op(")")
            yields, where = [], None
            if self.accept_kw("YIELD"):
                while True:
                    f = self.name()
                    alias = self.name() if self.accept_kw("AS") else f
                    yields.append((f, alias))
                    if not self.accept_op(","):
                        break
                if self.accept_kw("WHERE"):
                    where = self.expr()
            return Call(".".join(proc), args, yields, where)
        return None

    def skip_index(self, verb: str):
        """CREATE INDEX ... / DROP INDEX ...: indexes are built on demand by the engine, so these are no-ops."""
        start = self.t.pos
        depth = 0
        while self.t.kind != "eof" and not (self.t.op(";") and depth == 0):
            if self.t.op("("):
                depth += 1
            elif self.t.op(")"):
                depth -= 1
                if depth == 0 and not self.peek().op("(", ".", ":") and not self.peek().kw("ON", "OPTIONS", "FOR"):
                    self.next()
                    break
            self.next()
        return NoOp(f"{verb} {self.text[start:self.t.pos]}")

    def match(self, optional: bool) -> Match:
        parts = self.pattern_list()
        where = self.expr() if self.accept_kw("WHERE") else None
        return Match(optional, parts, where)

    def projection(self, kind: str) -> Projection:
        distinct = self.accept_kw("DISTINCT")
        p = Projection(kind, distinct, [])
        if self.accept_op("*"):
            p.star = True
            if self.accept_op(","):
                p.items = self.proj_items()
        else:
            p.items = self.proj_items()
        if self.t.kw("ORDER"):
            self.next()
            self.expect_kw("BY")
            while True:
                e = self.expr()
                desc = False
                if self.accept_kw("DESC", "DESCENDING"):
                    desc = True
                else:
                    self.accept_kw("ASC", "ASCENDING")
                p.order.append((e, desc))
                if not self.accept_op(","):
                    break
        if self.accept_kw("SKIP"):
            p.skip = self.expr()
        if self.accept_kw("LIMIT"):
            p.limit = self.expr()
        if kind == "WITH" and self.accept_kw("WHERE"):
            p.where = self.expr()
        return p

    def proj_items(self) -> list:
        items = []
        while True:
            start = self.t.pos
            e = self.expr()
            end = self.toks[self.i - 1].end
            if self.accept_kw("AS"):
                alias = self.name()
            elif e[0] == "var":
                alias = e[1]
            else:
                alias = self.text[start:end].strip()
            items.append((e, alias))
            if not self.accept_op(","):
                break
        return items

    def set_items(self) -> list:
        items = []
        while True:
            target = self.postfix(self.atom(), stop_at_prop=True)
            if self.t.op(":"):
                items.append(("label", target, self.labels()))
            elif self.accept_op("."):
                key = self.name()
                # nested property targets (a.b.c = x) are not Cypher; one level is enough
                self.expect_op("=")
                items.append(("prop", target, key, self.expr()))
            elif self.accept_op("+="):
                items.append(("merge", target, self.expr()))
            elif self.accept_op("="):
                items.append(("replace", target, self.expr()))
            else:
                self.error("expected a SET item")
            if not self.accept_op(","):
                break
        return items

    def expr_list(self) -> list:
        out = [self.expr()]
        while self.accept_op(","):
            out.append(self.expr())
        return out

    # -- patterns
    def pattern_list(self) -> list[Part]:
        parts = [self.pattern_part()]
        while self.accept_op(","):
            parts.append(self.pattern_part())
        return parts

    def pattern_part(self) -> Part:
        path_var = None
        if self.t.kind == "name" and self.peek().op("=") and not self.t.kw("SHORTESTPATH", "ALLSHORTESTPATHS"):
            path_var = self.next().value
            self.next()
        if self.t.kw("SHORTESTPATH", "ALLSHORTESTPATHS"):
            kind = "shortest" if self.next().value.upper() == "SHORTESTPATH" else "all"
            self.expect_op("(")
            part = self.chain()
            self.expect_op(")")
            part.shortest = kind
        else:
            part = self.chain()
        part.path_var = path_var
        return part

    def chain(self) -> Part:
        nodes, rels = [self.node_pat()], []
        while self.t.op("-", "<-"):
            rels.append(self.rel_pat())
            nodes.append(self.node_pat())
        return Part(nodes, rels)

    def node_pat(self) -> NodePat:
        self.expect_op("(")
        var = None
        if self.t.kind == "name":
            var = self.next().value
        labels = self.labels() if self.t.op(":") else []
        props = self.map_items() if self.t.op("{") else []
        if self.t.kind == "param":   # (n $props) is not used; keep the error clear
            self.error("parameter maps in patterns are not supported")
        self.expect_op(")")
        return NodePat(var, labels, props)

    def labels(self) -> list[str]:
        out = []
        while self.accept_op(":"):
            out.append(self.name())
        return out

    def rel_pat(self) -> RelPat:
        left_arrow = self.next().value == "<-"
        var, types, props, varlen = None, [], [], None
        if self.accept_op("["):
            if self.t.kind == "name":
                var = self.next().value
            if self.accept_op(":"):
                types.append(self.name())
                while self.accept_op("|"):
                    self.accept_op(":")
                    types.append(self.name())
            if self.accept_op("*"):
                lo, hi = 1, None
                if self.t.kind == "number":
                    lo = self.next().value
                    hi = lo
                if self.accept_op(".."):
                    hi = self.next().value if self.t.kind == "number" else None
                elif self.t.kind != "number" and hi == lo and not self.toks[self.i - 1].kind == "number":
                    hi = None
                varlen = (lo, hi if hi is not None else 1_000_000)
            if self.t.op("{"):
                props = self.map_items()
            self.expect_op("]")
        if self.accept_op("->"):
            direction = "in" if left_arrow else "out"
            if left_arrow:
                self.error("a relationship can't point both ways")
        else:
            self.expect_op("-")
            direction = "in" if left_arrow else "both"
        return RelPat(var, types, props, direction, varlen)

    def map_items(self) -> list[tuple[str, tuple]]:
        self.expect_op("{")
        items = []
        if not self.t.op("}"):
            while True:
                k = self.next()
                if k.kind not in ("name", "string"):
                    self.error("expected a map key")
                self.expect_op(":")
                items.append((k.value, self.expr()))
                if not self.accept_op(","):
                    break
        self.expect_op("}")
        return items

    # -- expressions (lowest precedence first)
    def expr(self) -> tuple:
        return self.or_()

    def or_(self):
        e = self.xor_()
        while self.accept_kw("OR"):
            e = ("or", e, self.xor_())
        return e

    def xor_(self):
        e = self.and_()
        while self.accept_kw("XOR"):
            e = ("xor", e, self.and_())
        return e

    def and_(self):
        e = self.not_()
        while self.accept_kw("AND"):
            e = ("and", e, self.not_())
        return e

    def not_(self):
        if self.accept_kw("NOT"):
            return ("not", self.not_())
        return self.comparison()

    def comparison(self):
        e = self.additive()
        while True:
            t = self.t
            if t.op("=", "<>", "<", ">", "<=", ">="):
                self.next()
                e = ("cmp", t.value, e, self.additive())
            elif t.op("=~"):
                self.next()
                e = ("regex", e, self.additive())
            elif t.kw("IN"):
                self.next()
                e = ("in", e, self.additive())
            elif t.kw("STARTS") and self.peek().kw("WITH"):
                self.i += 2
                e = ("strop", "starts", e, self.additive())
            elif t.kw("ENDS") and self.peek().kw("WITH"):
                self.i += 2
                e = ("strop", "ends", e, self.additive())
            elif t.kw("CONTAINS"):
                self.next()
                e = ("strop", "contains", e, self.additive())
            elif t.kw("IS"):
                self.next()
                neg = self.accept_kw("NOT")
                self.expect_kw("NULL")
                e = ("isnull", e, neg)
            else:
                return e

    def additive(self):
        e = self.multiplicative()
        while self.t.op("+", "-"):
            op = self.next().value
            e = ("bin", op, e, self.multiplicative())
        return e

    def multiplicative(self):
        e = self.power()
        while self.t.op("*", "/", "%"):
            op = self.next().value
            e = ("bin", op, e, self.power())
        return e

    def power(self):
        e = self.unary()
        while self.t.op("^"):
            self.next()
            e = ("bin", "^", e, self.unary())
        return e

    def unary(self):
        if self.accept_op("-"):
            e = self.unary()
            if e[0] == "lit" and isinstance(e[1], (int, float)) and not isinstance(e[1], bool):
                return ("lit", -e[1])
            return ("neg", e)
        if self.accept_op("+"):
            return self.unary()
        return self.postfix(self.atom())

    def postfix(self, e, stop_at_prop: bool = False):
        while True:
            if self.t.op("."):
                if stop_at_prop and not self.peek(2).op("."):
                    return e
                self.next()
                e = ("prop", e, self.name())
            elif self.t.op("["):
                self.next()
                if self.accept_op(".."):
                    hi = None if self.t.op("]") else self.expr()
                    self.expect_op("]")
                    e = ("slice", e, None, hi)
                    continue
                lo = self.expr()
                if self.accept_op(".."):
                    hi = None if self.t.op("]") else self.expr()
                    self.expect_op("]")
                    e = ("slice", e, lo, hi)
                else:
                    self.expect_op("]")
                    e = ("index", e, lo)
            elif self.t.op(":") and e[0] == "var" and not stop_at_prop and self.peek().kind == "name":
                e = ("haslabel", e, self.labels())
            else:
                return e

    def atom(self):
        t = self.t
        if t.kind == "number" or t.kind == "string":
            self.next()
            return ("lit", t.value)
        if t.kind == "param":
            self.next()
            return ("param", t.value)
        if t.op("("):
            pat = self.try_pattern()
            if pat is not None:
                return ("patpred", pat)
            self.next()
            e = self.expr()
            self.expect_op(")")
            return e
        if t.op("["):
            return self.list_atom()
        if t.op("{"):
            return ("map", self.map_items())
        if t.kind == "name":
            up = t.value.upper()
            if up == "TRUE":
                self.next()
                return ("lit", True)
            if up == "FALSE":
                self.next()
                return ("lit", False)
            if up == "NULL":
                self.next()
                return ("lit", None)
            if up == "CASE":
                return self.case()
            if up in ("SHORTESTPATH", "ALLSHORTESTPATHS") and self.peek().op("("):
                part = self.pattern_part()
                return ("shortest", part)
            if up in ("ALL", "ANY", "NONE", "SINGLE") and self.peek().op("(") and self.peek(2).kind == "name" \
                    and self.peek(3).kw("IN"):
                self.next()
                self.expect_op("(")
                var = self.name()
                self.expect_kw("IN")
                src = self.expr()
                where = self.expr() if self.accept_kw("WHERE") else None
                self.expect_op(")")
                return ("quant", up.lower(), var, src, where)
            if up == "REDUCE" and self.peek().op("("):
                self.next()
                self.expect_op("(")
                acc = self.name()
                self.expect_op("=")
                init = self.expr()
                self.expect_op(",")
                var = self.name()
                self.expect_kw("IN")
                src = self.expr()
                self.expect_op("|")
                body = self.expr()
                self.expect_op(")")
                return ("reduce", acc, init, var, src, body)
            if up == "EXISTS" and self.peek().op("("):
                self.next()
                self.expect_op("(")
                pat = self.try_pattern()
                if pat is not None:
                    self.expect_op(")")
                    return ("patpred", pat)
                e = self.expr()
                self.expect_op(")")
                return ("isnull", e, True)
            if self.peek().op("(") or (self.peek().op(".") and self.peek(2).kind == "name" and self.peek(3).op("(")):
                name = [self.next().value]
                while self.t.op("."):
                    self.next()
                    name.append(self.name())
                fname = ".".join(name).lower()
                self.expect_op("(")
                if fname == "count" and self.t.op("*"):
                    self.next()
                    self.expect_op(")")
                    return ("countstar",)
                distinct = self.accept_kw("DISTINCT")
                args = [] if self.t.op(")") else self.expr_list()
                self.expect_op(")")
                return ("call", fname, args, distinct)
            self.next()
            return ("var", t.value)
        self.error("expected an expression")

    def try_pattern(self) -> Part | None:
        """A relationship pattern used as an expression, e.g. NOT (a)-[:FAILED]->(b). Backtracks if it isn't one."""
        save = self.i
        try:
            part = self.chain()
            if part.rels:
                return part
        except CypherError:
            pass
        self.i = save
        return None

    def list_atom(self):
        self.expect_op("[")
        # pattern comprehension: [(a)-[:R]->(b) WHERE ... | expr]
        if self.t.op("("):
            save = self.i
            pat = self.try_pattern()
            if pat is not None and (self.t.kw("WHERE") or self.t.op("|")):
                where = self.expr() if self.accept_kw("WHERE") else None
                self.expect_op("|")
                proj = self.expr()
                self.expect_op("]")
                return ("patcomp", pat, where, proj)
            self.i = save
        # list comprehension: [x IN list WHERE ... | expr]
        if self.t.kind == "name" and self.peek().kw("IN"):
            var = self.next().value
            self.next()
            src = self.expr()
            where = self.expr() if self.accept_kw("WHERE") else None
            proj = self.expr() if self.accept_op("|") else None
            self.expect_op("]")
            return ("listcomp", var, src, where, proj)
        items = []
        if not self.t.op("]"):
            items = self.expr_list()
        self.expect_op("]")
        if all(i[0] == "lit" for i in items):
            return ("lit", [i[1] for i in items])
        return ("list", items)

    def case(self):
        self.expect_kw("CASE")
        subject = None
        if not self.t.kw("WHEN"):
            subject = self.expr()
        whens = []
        while self.accept_kw("WHEN"):
            w = self.expr()
            self.expect_kw("THEN")
            whens.append((w, self.expr()))
        default = self.expr() if self.accept_kw("ELSE") else ("lit", None)
        self.expect_kw("END")
        return ("case", subject, whens, default)


def parse(text: str) -> Query:
    return Parser(text).parse()


def split_statements(text: str) -> list[str]:
    """Statements of a multi-statement file (Q00_schema), split on semicolons outside strings, comments removed."""
    out, cur = [], []
    for t in tokenize(text):
        if t.kind == "eof":
            break
        if t.op(";"):
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(text[t.pos:t.end] + " ")
    if "".join(cur).strip():
        out.append("".join(cur).strip())
    return [s for s in out if s]


def has_writes(q: Query) -> bool:
    def walk(clauses) -> bool:
        return any(isinstance(c, WRITE_CLAUSES) for c in clauses)
    return any(walk(p) for p in q.parts)
