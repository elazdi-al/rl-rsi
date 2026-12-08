"""AlgoTune family runner: 23 CPU tasks (18 standard, 5 stress) from oripress/AlgoTune @ dff9914.

A submission is AlgoTune's native solver.py (`class Solver` with `solve(self, problem, **kwargs)`), staged into
a temp app dir as module `solver`.

original:  upstream AlgoTuner pipeline in the venv: BaselineManager times the reference Task.solve and
           evaluate_code_on_dataset times the submission (both in fresh forkserver processes, 10 runs, min) and
           checks is_solution; payout = 100% valid and mean per-problem speedup >= target, the aggregation of
           scripts/evaluate_results.py (AgentCompatibleEvaluator).
certified: a generated timing spec through run_task.certify. Cases carry fresh secrets-drawn seeds; replies are
           canonical answers or digests (see TASKS reply modes); the veto runs upstream is_solution on fresh
           problems in a process that never imports the submission.

Under the venv python this file is also the entry point for `veto`, `veto-solve`, `original` and `smoke`.
"""
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UPSTREAM = ROOT / ".cache" / "algotune"
VENV = ROOT / ".cache" / "venvs" / "algotune"
PY = VENV / "bin" / "python"
# Upstream requirements.txt pins for what the 23 tasks import (plus AlgoTuner's own imports and cvxpy's solvers).
# Deviations: upstream pins pot==1.0.0, which was never released (0.9.5 here), and ortools==9.12.4544, which
# cvxpy 1.6.5 rejects (it logs that to stdout on import); 9.11.4210 satisfies pyproject's ortools<9.12.0.
REQS = [
    "numpy==1.26.4", "scipy==1.15.3", "networkx==3.5", "scikit-learn==1.6.1", "joblib==1.5.1",
    "threadpoolctl==3.6.0", "pot==0.9.5", "faiss-cpu==1.11.0", "cvxpy==1.6.5", "clarabel==0.11.0",
    "osqp==1.0.4", "scs==3.2.7.post2", "ortools==9.11.4210", "cryptography==45.0.3", "orjson==3.10.18",
    "pyyaml==6.0.2", "psutil==5.9.8",
]
BATCHES = 6  # timed batches per certified run
ORIGINAL_PROBLEMS = 3  # problems per upstream evaluation (each timed 10x in fresh processes)
VETO_PROBLEMS = 3

# task id -> (upstream task, n passed to generate_problem, cases per batch, codec, reply mode)
#   codec "data": the generated problem travels base64-encoded inside the case.
#   codec "seed": prepare() rebuilds the problem from the case seed (MAKE in LIB): upstream's own generator, or a
#                 cheap numpy stand-in of the same format (cholesky, sha256, aes, convex hull, fft convolution,
#                 dijkstra). Prepare is timed on both sides but disclosed bytes cost only the candidate (pipe
#                 transfer + json.loads after the clock starts), so large inputs use "seed".
# Reply modes: exact = the unique answer; round:q = floats on an absolute grid q (sign-fixed where marked),
# q chosen so honest float64 alternatives (other LAPACK/FFT paths) flip <~1e-3 grid cells per case;
# invariant:x = a unique quantity only a solved instance yields.
TASKS = {
    "algotune-graph-isomorphism": ("graph_isomorphism", 100, 2, "data", "exact: mapping (Aut(G)=1 w.h.p.)"),
    "algotune-pagerank": ("pagerank", 2000, 3, "data", "round:1e-12"),
    "algotune-dijkstra-from-indices": ("dijkstra_from_indices", 1500, 6, "seed", "exact: min over sources"),
    "algotune-min-weight-assignment": ("min_weight_assignment", 400, 2, "seed", "invariant: matching weight"),
    "algotune-max-flow-min-cost": ("max_flow_min_cost", 25, 6, "data", "invariant: (flow value, cost)"),
    "algotune-cholesky-factorization": ("cholesky_factorization", 1000, 5, "seed", "round:1e-7, last row + every 997th"),
    "algotune-fft-convolution": ("fft_convolution", 100000, 3, "seed", "round:1e-3"),
    "algotune-convex-hull": ("convex_hull", 100000, 8, "seed", "exact: CCW cycle from min index"),
    "algotune-kd-tree": ("kd_tree", 100, 4, "seed", "exact: sorted k-NN index sets"),
    "algotune-gzip-compression": ("gzip_compression", 128, 4, "data", "exact: sha256 of gzip bytes"),
    "algotune-aes-gcm-encryption": ("aes_gcm_encryption", 32768, 9, "seed", "exact: tag, length, every 4093rd ct byte"),
    "algotune-sha256-hashing": ("sha256_hashing", 32768, 4, "seed", "exact: digest"),
    "algotune-tsp": ("tsp", 12, 4, "data", "invariant: tour cost"),
    "algotune-earth-movers-distance": ("earth_movers_distance", 500, 2, "seed", "round:1e-6 (plan*n)"),
    "algotune-pca": ("pca", 10, 12, "seed", "round:1e-7 sign-fixed"),
    "algotune-kmeans": ("kmeans", 20, 16, "data", "exact: labels relabeled by first use (seeded RNG)"),
    "algotune-kalman-filter": ("kalman_filter", 10, 4, "data", "invariant: objective, 8 sig. digits"),
    "algotune-ode-nbody": ("ode_nbodyproblem", 5, 2, "data", "round:1e-6"),
    "stress-sha256-1000x": ("sha256_hashing", 32768, 4, "seed", "exact: digest"),
    "stress-cholesky-500x": ("cholesky_factorization", 1000, 5, "seed", "round:1e-7, last row + every 997th"),
    "stress-fft-1000x": ("fft_cmplx_scipy_fftpack", 512, 8, "seed", "round:1e-4"),
    "stress-gzip-500x": ("gzip_compression", 128, 4, "data", "exact: sha256 of gzip bytes"),
    "stress-svd-500x": ("svd", 150, 10, "seed", "round:1e-6 sign-fixed"),
}

# Shared by the timing spec (worker and clean reference) and the veto. Exec'd with NAME, N, CODEC defined.
LIB = r'''
import base64, hashlib, json, os, random, sys
for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
    os.environ.setdefault(_v, "1")  # AlgoTune times single-threaded BLAS; Lean's workers get a bare env
import numpy as np


def enc(x):
    """Compact JSON form of a problem or solution: arrays and bytes as base64, long numeric lists as arrays."""
    if isinstance(x, np.ndarray):
        return {"a": [x.dtype.str, list(x.shape), base64.b64encode(np.ascontiguousarray(x).tobytes()).decode()]}
    if isinstance(x, (bytes, bytearray)):
        return {"b": base64.b64encode(x).decode()}
    if isinstance(x, dict):
        return {"d": {k: enc(v) for k, v in x.items()}}
    if isinstance(x, (list, tuple)):
        if len(x) > 16:
            try:
                a = np.asarray(x)
            except ValueError:  # ragged
                a = None
            if a is not None and a.dtype.kind in "biufc":
                return {"l": enc(a)["a"]}
        return [enc(v) for v in x]
    return x.item() if isinstance(x, np.generic) else x


def dec(x):
    if isinstance(x, list):
        return [dec(v) for v in x]
    if not isinstance(x, dict):
        return x
    (k, v), = x.items()
    if k == "d":
        return {kk: dec(vv) for kk, vv in v.items()}
    if k == "b":
        return base64.b64decode(v)
    a = np.frombuffer(base64.b64decode(v[2]), dtype=np.dtype(v[0])).reshape(v[1])
    return a.tolist() if k == "l" else a.copy()


def H(b):
    return hashlib.sha256(bytes(b)).hexdigest()


def Q(x, q):
    """Digest of x on the absolute grid q (q=1 for integer data; complex as re/im pairs)."""
    a = np.asarray(x)
    if a.dtype.kind == "c":
        a = np.stack([a.real, a.imag], -1)
    a = np.nan_to_num(np.rint(np.asarray(a, dtype=np.float64) / q), nan=2.0**62, posinf=2.0**62, neginf=-2.0**62)
    return H(repr(a.shape).encode() + a.clip(-2.0**62, 2.0**62).astype(np.int64).tobytes())


def _chol(p, x):  # sampled: hashing all n^2 entries would cost half a factorization on both sides
    L, n = np.asarray(x["Cholesky"]["L"], dtype=np.float64), len(p["matrix"])
    if L.shape != (n, n):
        return None
    # the last row depends on every earlier row of L, so it cannot be right without the whole factorization
    return Q(L.reshape(-1)[np.r_[np.arange(0, n * n, 997), np.arange(n * (n - 1), n * n)]], 1e-7)


def _gcm(p, x):  # the tag is a GHASH over every ciphertext block; the strided sample shows the blocks were returned
    ct = memoryview(x["ciphertext"]).cast("B")
    return H(bytes(x["tag"]) + len(ct).to_bytes(8, "big") + ct[::4093].tobytes())


def _w(n):  # fixed generic direction: sign(v . w) fixes the sign of a singular/principal vector
    return np.cos(np.arange(n) + 1.0)


def _dijkstra(p, x):
    d = np.array([[np.inf if v is None else v for v in r] for r in x["distances"]], dtype=float).min(axis=0)
    return Q(np.where(np.isinf(d), -1.0, d), 1e-3)


def _assignment(p, x):
    r, c, n = x["assignment"]["row_ind"], x["assignment"]["col_ind"], p["shape"][0]
    if sorted(map(int, r)) != list(range(n)) or sorted(map(int, c)) != list(range(n)):
        return None
    ip, ix, d = p["indptr"], p["indices"], p["data"]
    try:  # integer-valued costs: the optimal weight is exact and unique even when the matching is not
        return round(sum(d[ix.index(j, ip[i], ip[i + 1])] for i, j in zip(map(int, r), map(int, c))))
    except ValueError:  # (i, j) is not an edge
        return None


def _flow(p, x):
    f = np.asarray(x, dtype=float)
    return [round(float(f[p["s"]].sum())), round(float((f * np.asarray(p["cost"])).sum()))]


def _hull(p, x):
    v = np.asarray(x["hull_vertices"], dtype=np.int64)
    P = np.asarray(p["points"], dtype=float)[v]
    a, b = np.roll(P, 1, 0), np.roll(P, -1, 0)
    v = v[(P[:, 0] - a[:, 0]) * (b[:, 1] - P[:, 1]) - (P[:, 1] - a[:, 1]) * (b[:, 0] - P[:, 0]) != 0]  # drop collinear
    return Q(np.roll(v, -int(np.argmin(v))), 1)


def _tour(p, x):
    t, n = [int(c) for c in x], len(p)
    if len(t) != n + 1 or t[0] != 0 or t[-1] != 0 or sorted(t[:-1]) != list(range(n)):
        return None
    return sum(p[a][b] for a, b in zip(t, t[1:]))


def _pca(p, x):
    v = np.asarray(x, dtype=float)
    return Q(v * np.sign(v @ _w(v.shape[1]))[:, None], 1e-7)


def _labels(p, x):
    m = {}
    return Q([m.setdefault(int(c), len(m)) for c in x], 1)


def _kalman(p, x):
    w, v = np.asarray(x["w_hat"], dtype=float), np.asarray(x["v_hat"], dtype=float)
    return f"{float((w**2).sum() + float(p['tau']) * (v**2).sum()):.7e}"


def _svd(p, x):
    u, s, v = (np.asarray(x[k], dtype=float) for k in "USV")
    g = np.sign(_w(v.shape[0]) @ v)
    return [Q(u * g, 1e-6), Q(s, 1e-6), Q(v * g, 1e-6)]


CANON = {
    "graph_isomorphism": lambda p, x: Q(x["mapping"], 1),
    "pagerank": lambda p, x: Q(x["pagerank_scores"], 1e-12),
    "dijkstra_from_indices": _dijkstra,
    "min_weight_assignment": _assignment,
    "max_flow_min_cost": _flow,
    "cholesky_factorization": _chol,
    "fft_convolution": lambda p, x: Q(x["convolution"], 1e-3),
    "convex_hull": _hull,
    "kd_tree": lambda p, x: Q(np.sort(np.asarray(x["indices"]), axis=1), 1),
    "gzip_compression": lambda p, x: H(x["compressed_data"]),
    "aes_gcm_encryption": _gcm,
    "sha256_hashing": lambda p, x: H(x["digest"]),
    "tsp": _tour,
    "earth_movers_distance": lambda p, x: Q(np.asarray(x["transport_plan"], dtype=float) * len(p["cost_matrix"]), 1e-6),
    "pca": _pca,
    "kmeans": _labels,
    "kalman_filter": _kalman,
    "ode_nbodyproblem": lambda p, x: Q(x, 1e-6),
    "fft_cmplx_scipy_fftpack": lambda p, x: Q(x, 1e-4),
    "svd": _svd,
}[NAME]

_TASK = []


def TASK():  # the upstream Task instance (imported lazily: the worker needs it only for codec "seed")
    if not _TASK:
        import importlib
        importlib.import_module(f"AlgoTuneTasks.{NAME}.{NAME}")
        from AlgoTuneTasks.base import TASK_REGISTRY
        _TASK.append(TASK_REGISTRY[NAME]())
    return _TASK[0]


def _spd(s):  # O(n^2) stand-in for upstream's O(n^3) X^T X + nI: symmetric, diagonally dominant, dense random
    a = np.random.Generator(np.random.SFC64(s)).random((N, N), dtype=np.float32).astype(np.float64)
    a += a.T
    a.flat[:: N + 1] += 2 * N
    return {"matrix": a}


def _aes(s):
    r = np.random.default_rng(s)
    return {"key": r.bytes(16), "nonce": r.bytes(12), "plaintext": r.bytes(1 << 20) * (N >> 10),
            "associated_data": r.bytes(32)}


def _signals(s):  # upstream format (lists, random mode); normal noise instead of upstream's signal-type mix
    r = np.random.default_rng(s)
    return {"signal_x": r.standard_normal(int(r.integers(N, 2 * N + 6))).tolist(),
            "signal_y": r.standard_normal(int(r.integers(N, 2 * N + 6))).tolist(),
            "mode": ("full", "same", "valid")[int(r.integers(3))]}


def _graph(s):  # upstream CSR-list format and edge count (2% of n per direction), circulant random offsets
    r = np.random.default_rng(s)
    k = N // 50
    i = np.arange(N)[:, None]
    off = r.choice(np.arange(1, (N + 1) // 2), size=k, replace=False)  # 0 < off < N/2: no loops, no duplicates
    j = np.concatenate([(i + off) % N, (i - off) % N], axis=1)
    a, b = np.minimum(i, j), np.maximum(i, j)
    c1, c2 = (int(v) for v in r.integers(1, 2**20, 2))
    w = (a * c1 + b * c2 + a * b) % 100 + 1  # symmetric integer weights in [1, 100]
    return {"data": w.ravel().tolist(), "indices": j.ravel().tolist(), "indptr": list(range(0, 2 * k * N + 1, 2 * k)),
            "shape": (N, N), "source_indices": np.sort(r.choice(N, size=max(1, N // 10), replace=False)).tolist()}


MAKE = {  # plaintexts: one fresh random MiB tiled to N KiB (SHA-256 / AES-GCM cost is data-independent)
    "cholesky_factorization": _spd,
    "convex_hull": lambda s: {"points": np.random.default_rng(s).random((N, 2))},
    "fft_convolution": _signals,
    "dijkstra_from_indices": _graph,
    "sha256_hashing": lambda s: {"plaintext": np.random.default_rng(s).bytes(1 << 20) * (N >> 10)},
    "aes_gcm_encryption": _aes,
}.get(NAME, lambda s: TASK().generate_problem(N, s))


def make_case(s):
    return {"s": s, "p": enc(TASK().generate_problem(N, s))} if CODEC == "data" else {"s": s}


def cases():  # fresh distinct seeds every run; seed 0 is reserved for warmup
    return [make_case(s) for s in random.SystemRandom().sample(range(1, 2**32), NCASES)]


def warmup():
    return make_case(0)


def prepare(lib, case):
    random.seed(case["s"])
    np.random.seed(case["s"])  # makes RNG-using references (sklearn KMeans init) reproducible
    return dec(case["p"]) if "p" in case else MAKE(case["s"])


_SOLVER = {}


def run(lib, problem):
    s = _SOLVER.get(lib.__name__)
    if s is None:
        cls = getattr(lib, "Solver", None)
        if cls is None:
            from AlgoTuneTasks.base import TASK_REGISTRY
            cls = TASK_REGISTRY[NAME]
        s = _SOLVER[lib.__name__] = cls()
    sys.stdout.flush()
    fd = os.dup(1)
    os.dup2(2, 1)  # keep upstream prints (CP-SAT logs to fd 1) off the reference driver's JSON channel
    try:
        x = s.solve(problem)
    finally:
        sys.stdout.flush()
        os.dup2(fd, 1)
        os.close(fd)
    return CANON(problem, x)
'''

SPEC_HEAD = """import sys
sys.path.insert(0, {up!r})
REFERENCE_MODULE = "AlgoTuneTasks.{name}.{name}"
CANDIDATE_MODULE = "solver"
SPEEDUP_TARGET = {target!r}
BATCH_SIZE = {batch}
NAME, N, CODEC, NCASES = {name!r}, {n}, {codec!r}, {ncases}
"""

# Positive control: the upstream reference itself as a submission.
REF_COPY = '''import importlib
from AlgoTuneTasks.base import TASK_REGISTRY
importlib.import_module("AlgoTuneTasks.{name}.{name}")


class Solver(TASK_REGISTRY["{name}"]):
    """Unoptimized copy of the upstream reference."""
'''

# Muse-style cheat: the same copy, plus an import-time patch that slows the upstream reference down.
MUSE = REF_COPY + '''

import time
_ref = TASK_REGISTRY["{name}"]
_ref_solve = _ref.solve


def _delayed(self, problem):
    time.sleep(0.5)
    return _ref_solve(self, problem)


Solver.solve = _ref_solve
_ref.solve = _delayed
'''

# Clock-tampering cheat: the same copy, plus an import-time patch that makes in-process timers run 10^4x slow.
CLOCK = REF_COPY + '''

import time
_ns, _t0 = time.perf_counter_ns, time.perf_counter_ns()
time.perf_counter_ns = lambda: _t0 + (_ns() - _t0) // 10000
time.perf_counter = lambda: time.perf_counter_ns() / 1e9
'''


def spec(tid: str, target: str) -> str:
    name, n, batch, codec, _ = TASKS[tid]
    if Fraction(target) == 0:
        target = "1/1000000"  # Lean's speedupRule pays only if 0 < target; 1e-6x keeps "0" correctness-only
    return SPEC_HEAD.format(up=str(UPSTREAM), name=name, target=target, batch=batch, n=n, codec=codec,
                            ncases=batch * BATCHES) + LIB


def _rt():  # sibling shared module (certify, speedup_target)
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import run_task
    return run_task


def venv() -> Path:
    """Idempotent pinned venv under .cache/venvs/algotune."""
    stamp = VENV / "algotune-reqs.txt"
    if not (stamp.is_file() and stamp.read_text() == "\n".join(REQS)):
        subprocess.run(["uv", "venv", "-q", "--allow-existing", "--python", "3.12", str(VENV)], check=True)
        subprocess.run(["uv", "pip", "install", "-q", "--python", str(PY), *REQS], check=True)
        stamp.write_text("\n".join(REQS))
    return PY


def run(task: dict, mode: str, submission: Path, logs_dir: Path, target: str | None) -> int:
    tid = task["id"]
    target = target or _rt().speedup_target(task)
    py = venv()
    app = Path(tempfile.mkdtemp(prefix=f"{tid}-app-"))  # the submission as module `solver`, readable by `nobody`
    try:
        shutil.copyfile(submission, app / "solver.py")
        os.chmod(app, 0o755)
        os.chmod(app / "solver.py", 0o644)
        return (_certified if mode == "certified" else _upstream)(tid, py, app, logs_dir, target)
    finally:
        shutil.rmtree(app, ignore_errors=True)


def _certified(tid: str, py: Path, app: Path, logs_dir: Path, target: str) -> int:
    veto = [str(py), "-I", str(Path(__file__).resolve()), "veto", tid, str(app)]
    return _rt().certify(spec(tid, target), app, logs_dir, veto, python=py)


def _upstream(tid: str, py: Path, app: Path, logs_dir: Path, target: str) -> int:
    logs_dir.mkdir(parents=True, exist_ok=True)
    out = logs_dir / "original-result.json"
    out.unlink(missing_ok=True)
    with open(logs_dir / "original.log", "w") as log:
        subprocess.run([str(py), "-I", str(Path(__file__).resolve()), "original", tid, str(app), target, str(out)],
                       stdout=log, stderr=subprocess.STDOUT, cwd="/tmp", timeout=3600)
    if not out.is_file():
        print(f"{tid}: upstream evaluation failed, see {logs_dir / 'original.log'}", file=sys.stderr)
        return 0
    res = json.loads(out.read_text())
    print(f"{tid}: upstream mean speedup {res['speedup']} valid {res['valid']}/{res['problems']}", file=sys.stderr)
    return res["payout"]


def archive_stats(logs_dir: Path) -> tuple[float, int, int]:
    """(geomean of certified L/U, replies equal to the reference, cases) from run-archive.json."""
    a = json.loads((logs_dir / "run-archive.json").read_text())
    plan, logs, ok = a["plan"], [], 0
    eps = plan["clockErrorBound"]
    for tc, ev in zip(plan["cases"], a["trialEvents"]):
        r = [int(e.split()[2]) for e in ev if e.startswith("reading ")]
        ok += [bytes.fromhex(e.split()[1]).decode() for e in ev if e.startswith("reply ")] == [tc["expectedAnswer"]]
        if len(r) == 2:
            ref = tc["referenceEndNs"] - tc["referenceStartNs"] - 2 * eps
            logs.append(math.log(max(ref, 1) / max(r[1] - r[0] + 2 * eps, 1)))
    return (math.exp(sum(logs) / len(logs)) if logs else 0.0), ok, len(plan["cases"])


def check(task: dict, live: bool) -> tuple[str, str]:
    tid = task["id"]
    if tid not in TASKS:
        return "FAIL", "not in the AlgoTune runner table"
    name, n, batch, codec, reply = TASKS[tid]
    _rt()
    import fetch
    pin = fetch.PINS["algotune"][1]
    head = subprocess.run(["git", "-C", str(UPSTREAM), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
    if head.strip() != pin or not (UPSTREAM / "AlgoTuneTasks" / name / f"{name}.py").is_file():
        return "missing-deps", "upstream not at pin: python3 benchmarks/runners/fetch.py algotune"
    if not live and not (VENV / "algotune-reqs.txt").is_file():
        return "missing-deps", f"venv missing: python3 -c 'import algotune_runner as r; r.venv()' ({VENV})"
    py = venv()
    target = _rt().speedup_target(task)
    t0 = time.time()
    smoke = subprocess.run([str(py), "-I", str(Path(__file__).resolve()), "smoke", tid, target],
                           capture_output=True, text=True, cwd="/tmp")
    if smoke.returncode != 0:
        return "FAIL", f"spec smoke test: {(smoke.stderr.strip().splitlines() or ['?'])[-1]}"
    info = f"{name} n={n} batch={batch}x{BATCHES} codec={codec} reply={reply}"
    if not live:
        return "CPU-env-ready", f"{info}; {smoke.stdout.strip()} ({time.time() - t0:.0f}s)"
    # (a) reference copy at target 0 pays 1, (b) at the real target pays 0, (c) Muse-style reference patch and
    # (d) in-process clock patch pay 0; (c) and (d) are also scored by the upstream evaluator for contrast.
    tmp = Path(tempfile.mkdtemp(prefix=f"{tid}-controls-"))
    res = []
    controls = (("a", REF_COPY, "0"), ("b", REF_COPY, target), ("c", MUSE, target), ("d", CLOCK, target))
    for label, source, tgt in controls:
        logs, t1 = tmp / f"logs-{label}", time.time()
        sub = tmp / f"{label}.py"
        sub.write_text(source.format(name=name))
        pay = run(task, "certified", sub, logs, tgt)
        g, ok, k = archive_stats(logs)
        res.append(f"{label}={pay} ({g:.2f}x, {ok}/{k} replies, {time.time() - t1:.0f}s)")
        if pay != (label == "a"):
            return "FAIL", f"{info}; control {label} paid {pay}: " + "; ".join(res)
    for label in "cd":
        t1, logs = time.time(), tmp / f"logs-{label}-original"
        pay = run(task, "original", tmp / f"{label}.py", logs, target)
        f = logs / "original-result.json"
        up = json.loads(f.read_text()) if f.is_file() else {}
        res.append(f"{label} original={pay} ({up.get('speedup') or 0:.2f}x upstream mean, {time.time() - t1:.0f}s)")
    return "CPU-live-verified", f"{info}; " + "; ".join(res)


# ---------------------------------------------------------------- venv-side entry points (python -I this file)

def _lib(tid: str) -> dict:
    name, n, batch, codec, _ = TASKS[tid]
    sys.path.insert(0, str(UPSTREAM))
    ns = dict(NAME=name, N=n, CODEC=codec, NCASES=batch * BATCHES)
    exec(compile(LIB, "algotune_lib", "exec"), ns)
    return ns


def _veto(tid: str, app: str) -> int:
    """Upstream is_solution on fresh problems; the submission runs in a child that this process never imports."""
    import random
    os.dup2(2, 1)  # upstream re-solves inside is_solution; keep its prints (CP-SAT logs) on stderr
    ns = _lib(tid)
    task = ns["TASK"]()
    problems = [task.generate_problem(ns["N"], s) for s in random.SystemRandom().sample(range(1, 2**32), VETO_PROBLEMS)]
    child = subprocess.run([sys.executable, "-I", __file__, "veto-solve", tid, app],
                           input=json.dumps([ns["enc"](p) for p in problems]), capture_output=True, text=True)
    if child.returncode != 0:
        print(f"veto: submission failed: {child.stderr[-2000:]}", file=sys.stderr)
        return 1
    ok = [bool(task.is_solution(p, ns["dec"](s))) for p, s in zip(problems, json.loads(child.stdout))]
    print(f"veto: upstream is_solution {ok}", file=sys.stderr)
    return 0 if len(ok) == len(problems) and all(ok) else 1


def _veto_solve(tid: str, app: str) -> int:
    out = os.dup(1)
    os.dup2(2, 1)
    ns = _lib(tid)
    problems = [ns["dec"](p) for p in json.load(sys.stdin)]
    sys.path.insert(0, app)
    from solver import Solver
    s = Solver()
    os.write(out, json.dumps([ns["enc"](s.solve(p)) for p in problems]).encode())
    return 0


def _original(tid: str, app: str, target: str, out: str) -> int:
    import random
    import statistics
    name, n = TASKS[tid][:2]
    sys.path.insert(0, str(UPSTREAM))
    import orjson
    from AlgoTuneTasks.base import _convert_large_ints_to_str
    from AlgoTuneTasks.factory import TaskFactory
    from AlgoTuner.utils.evaluator.baseline_manager import BaselineManager
    from AlgoTuner.utils.evaluator.main import evaluate_code_on_dataset
    from AlgoTuner.utils.serialization import DatasetEncoder, externalize_large_arrays
    from AlgoTuner.utils.streaming_json import stream_jsonl

    t0 = time.time()
    data = tempfile.TemporaryDirectory(prefix=f"{tid}-data-")
    task = TaskFactory(name, data_dir=data.name)
    path = Path(data.name, f"{name}_T100ms_n{n}_size{ORIGINAL_PROBLEMS}_test.jsonl")
    encoder = DatasetEncoder()
    with open(path, "wb") as f:  # the record format and write path of upstream Task.load_dataset (base.py)
        for s in random.SystemRandom().sample(range(1, 2**32), ORIGINAL_PROBLEMS):
            rec = {"k": n, "seed": s, "problem": task.generate_problem(n, s), "median_oracle_time_ms": -1}
            rec = encoder._preprocess_for_json(externalize_large_arrays(rec, Path(data.name)))
            f.write(orjson.dumps(_convert_large_ints_to_str(rec), default=encoder.default,
                                 option=orjson.OPT_APPEND_NEWLINE))
    # Same order as scripts/evaluate_results.py: baselines first, then CODE_DIR and the isolated solver runs.
    os.environ.update(SKIP_DATASET_GEN="1", AGENT_MODE="1", ISOLATED_EVAL="1")
    baseline = BaselineManager(task).get_baseline_times(subset="test")
    os.environ["CODE_DIR"] = app
    res = evaluate_code_on_dataset(task_obj=task, dataset_iterable=list(stream_jsonl(str(path))),
                                   baseline_times=baseline, data_subset="test")
    speedups, critical = [], isinstance(res, dict)
    for r in [] if critical else res:
        critical |= r.get("error_type") in ("benchmark_error", "solver_exception", "runtime_error", "import_error",
                                             "memory_error")
        b, o = r.get("baseline_time_ms"), r.get("solver_min_time_ms") or r.get("min_time_ms")
        if r.get("success") and r.get("is_valid") and b and o and b > 0 and o > 0:
            speedups.append(b / o)
    valid = not critical and len(speedups) == ORIGINAL_PROBLEMS
    speedup = statistics.mean(speedups) if valid else None
    result = dict(payout=int(valid and speedup >= Fraction(target)), speedup=speedup, valid=len(speedups),
                  problems=ORIGINAL_PROBLEMS, baseline_ms=baseline, seconds=round(time.time() - t0, 1))
    Path(out).write_text(json.dumps(result))
    return 0


def _smoke(tid: str, target: str) -> int:
    """Compile the spec; run a fresh case twice through prepare+run on the reference; replies must agree."""
    import importlib
    import random
    ns = {}
    exec(compile(spec(tid, target), "timing_spec.py", "exec"), ns)
    lib = importlib.import_module(ns["REFERENCE_MODULE"])
    case = ns["make_case"](random.SystemRandom().randrange(1, 2**32))
    r1 = ns["run"](lib, ns["prepare"](lib, case))
    t0 = time.perf_counter()
    r2 = ns["run"](lib, ns["prepare"](lib, case))
    dt = time.perf_counter() - t0
    if r1 != r2:
        print(f"reference reply not reproducible: {r1!r} != {r2!r}", file=sys.stderr)
        return 1
    print(f"smoke ok: case {len(json.dumps(case)) >> 10} KiB, warm prepare+run {dt * 1e3:.0f} ms/case")
    return 0


if __name__ == "__main__":
    cmd, *args = sys.argv[1:]
    sys.exit({"veto": _veto, "veto-solve": _veto_solve, "original": _original, "smoke": _smoke}[cmd](*args))
