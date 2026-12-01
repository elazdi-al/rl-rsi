"""Entrypoints of the pinned image. Reference containers never receive candidate bytes."""
import base64
import io
import json
import os
import secrets
import sys
import tarfile
import time
from pathlib import Path


def solve(module, payload, samples=None):
    # The intended reference interval starts at entry to this function and ends at
    # return. Sampling inside it excludes dispatch and return overhead from credit.
    if samples is not None:
        samples.append(time.clock_gettime_ns(time.CLOCK_BOOTTIME))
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
    answer = "1\n" if value else "0\n"
    if samples is not None:
        samples.append(time.clock_gettime_ns(time.CLOCK_BOOTTIME))
    return answer


def calibrate(count):
    import networkx as nx
    assert nx.__version__ == "3.4.2"
    cases = []
    for i in range(count):
        n = 300
        graph = nx.random_regular_graph(5, n, seed=secrets.randbits(64))
        perm = list(range(n))
        secrets.SystemRandom().shuffle(perm)
        other = nx.relabel_nodes(graph, dict(enumerate(perm)))
        if i % 2:
            other.remove_edge(*next(iter(other.edges)))
        payload = json.dumps([n, list(graph.edges), list(other.edges)], separators=(",", ":")) + "\n"
        samples = []
        answer = solve(nx, payload, samples)
        first, last = samples
        if answer != ("0\n" if i % 2 else "1\n"):
            raise ValueError("reference disagrees with graph construction")
        cases.append(dict(nonce=secrets.token_hex(16), input=payload, answer=answer, first=first, last=last))
    secrets.SystemRandom().shuffle(cases)
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    print(json.dumps({"referenceClock": "boottime-ns:" + boot, "cases": cases}))


def worker():
    packed = base64.b64decode(sys.stdin.buffer.readline(12 << 20), validate=False)
    os.chdir("/tmp")
    with tarfile.open(fileobj=io.BytesIO(packed), mode="r:") as tar:
        for entry in tar:
            path = Path(entry.name)
            if path.is_absolute() or ".." in path.parts or not entry.isfile():
                raise ValueError("invalid package entry")
            if not path.parts or path.parts[0] not in {"fast_networkx", "fast_networkx.py"}:
                raise ValueError("unexpected package path")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as out:
                out.write(tar.extractfile(entry).read())
    sys.path.insert(0, "/tmp")
    import fast_networkx
    print("ready")
    sys.stdout.write(solve(fast_networkx, sys.stdin.buffer.readline(65537)))


if __name__ == "__main__":
    if sys.argv[1] == "reference":
        calibrate(int(sys.argv[2]))
    elif sys.argv[1] == "worker":
        worker()
    else:
        raise SystemExit(2)
