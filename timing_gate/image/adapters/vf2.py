"""Relabeled regular graphs and one-edge deletions."""
import json
import secrets


def reference():
    import networkx as nx
    if nx.__version__ != "3.4.2":
        raise ValueError("expected NetworkX 3.4.2")
    return nx


def case(nx, i):
    n = 300
    graph = nx.random_regular_graph(5, n, seed=secrets.randbits(64))
    perm = list(range(n))
    secrets.SystemRandom().shuffle(perm)
    other = nx.relabel_nodes(graph, dict(enumerate(perm)))
    if i % 2:
        other.remove_edge(*next(iter(other.edges)))
    payload = json.dumps([n, list(graph.edges), list(other.edges)], separators=(",", ":")) + "\n"
    return payload, "0\n" if i % 2 else "1\n"


def answer(module, payload):
    n, first, second = json.loads(payload)
    graphs = []
    for edges in (first, second):
        graph = module.Graph()
        graph.add_nodes_from(range(n))
        graph.add_edges_from(edges)
        graphs.append(graph)
    value = module.vf2pp_is_isomorphic(*graphs)
    if type(value) is not bool:
        raise ValueError("expected Boolean VF2 result")
    return "1\n" if value else "0\n"
