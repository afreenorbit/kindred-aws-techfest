"""The graph algorithms KindRed's queries CALL: weakly connected components, betweenness and PageRank, over the nodes
of some labels and the relationships of some types (the same arguments FalkorDB's algo.* procedures take)."""
from collections import deque

from swapnet.graph.store import Graph


def _selection(g: Graph, config) -> tuple[list, list]:
    labels, types = None, None
    if isinstance(config, dict):
        labels = config.get("nodeLabels")
        types = config.get("relationshipTypes")
    nodes = []
    if labels:
        seen = set()
        for lab in labels:
            for n in g.label_nodes(lab):
                if n.id not in seen:
                    seen.add(n.id)
                    nodes.append(n)
        nodes.sort(key=lambda n: n.id)
    else:
        nodes = list(g.all_nodes())
    return nodes, (list(types) if types else None)


def _adjacency(g: Graph, nodes: list, types) -> dict[int, list[int]]:
    ids = {n.id for n in nodes}
    adj: dict[int, list[int]] = {n.id: [] for n in nodes}
    for n in nodes:
        for e in g.out_edges(n, types):
            if e.dst.id in ids:
                adj[n.id].append(e.dst.id)
    return adj


def wcc(g: Graph, config=None):
    nodes, types = _selection(g, config)
    adj = _adjacency(g, nodes, types)
    undirected: dict[int, set] = {i: set() for i in adj}
    for a, outs in adj.items():
        for b in outs:
            undirected[a].add(b)
            undirected[b].add(a)
    comp: dict[int, int] = {}
    for n in nodes:
        if n.id in comp:
            continue
        cid = n.id
        q = deque([n.id])
        comp[n.id] = cid
        while q:
            x = q.popleft()
            for y in undirected[x]:
                if y not in comp:
                    comp[y] = cid
                    q.append(y)
    for n in nodes:
        yield {"node": n, "componentId": comp[n.id]}


def betweenness(g: Graph, config=None):
    """Brandes' algorithm on the directed graph, unnormalised (each ordered pair of other nodes counts once)."""
    nodes, types = _selection(g, config)
    adj = _adjacency(g, nodes, types)
    score = {i: 0.0 for i in adj}
    for s in adj:
        stack, pred = [], {i: [] for i in adj}
        sigma = dict.fromkeys(adj, 0.0)
        dist = dict.fromkeys(adj, -1)
        sigma[s], dist[s] = 1.0, 0
        q = deque([s])
        while q:
            v = q.popleft()
            stack.append(v)
            for w in adj[v]:
                if dist[w] < 0:
                    dist[w] = dist[v] + 1
                    q.append(w)
                if dist[w] == dist[v] + 1:
                    sigma[w] += sigma[v]
                    pred[w].append(v)
        delta = dict.fromkeys(adj, 0.0)
        while stack:
            w = stack.pop()
            for v in pred[w]:
                delta[v] += sigma[v] / sigma[w] * (1 + delta[w])
            if w != s:
                score[w] += delta[w]
    for n in nodes:
        yield {"node": n, "score": score[n.id]}


def pagerank(g: Graph, label=None, rtype=None, config=None):
    """PageRank with damping 0.85 until the scores change by less than 1e-4 (at most 100 rounds)."""
    if isinstance(label, dict):
        nodes, types = _selection(g, label)
    else:
        nodes, types = _selection(g, {"nodeLabels": [label] if label else None,
                                      "relationshipTypes": [rtype] if rtype else None})
    adj = _adjacency(g, nodes, types)
    n = len(adj)
    if n == 0:
        return
    d = 0.85
    rank = dict.fromkeys(adj, 1.0 / n)
    outdeg = {i: len(v) for i, v in adj.items()}
    incoming: dict[int, list[int]] = {i: [] for i in adj}
    for a, outs in adj.items():
        for b in outs:
            incoming[b].append(a)
    for _ in range(100):
        new = {}
        for i in adj:
            s = sum(rank[j] / outdeg[j] for j in incoming[i])
            new[i] = (1 - d) / n + d * s
        change = sum(abs(new[i] - rank[i]) for i in adj)
        rank = new
        if change < 1e-4:
            break
    for x in nodes:
        yield {"node": x, "score": rank[x.id]}


PROCEDURES = {"algo.wcc": wcc, "algo.betweenness": betweenness, "algo.pagerank": pagerank}
