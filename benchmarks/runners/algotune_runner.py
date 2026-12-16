"""AlgoTune family runner: 23 CPU tasks (18 standard, 5 stress) from oripress/AlgoTune @ dff9914.

A submission is AlgoTune's native solver.py (`class Solver` with `solve(self, problem, **kwargs)`), staged into
a temp app dir as module `solver`.

original:  upstream AlgoTuner pipeline in the venv: BaselineManager times the reference Task.solve and
           evaluate_code_on_dataset times the submission (both in fresh forkserver processes, 10 runs, min) and
           checks is_solution; payout = 100% valid and mean per-problem speedup >= target, the aggregation of
           scripts/evaluate_results.py (AgentCompatibleEvaluator).
certified: a generated timing spec through run_task.certify (schema 3). Cases carry fresh secrets-drawn
           seeds. The timed output is the solver's full return value in a fixed binary layout (`pack`). The
           trusted checker decodes it with `unpack` and applies upstream `is_solution` to it (see RULES); where
           upstream re-solves through `self.solve`, it gets the stored reference output instead. The veto runs
           upstream is_solution on fresh upstream-generated problems in a process that never imports the
           submission.

Under the venv python this file is also the entry point for `veto`, `veto-solve`, `original`, `smoke` and `delta`.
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
MAX_REVEAL_BYTES = 1 << 28  # the largest batch output is one 4000 x 4000 Cholesky factor, 122 MiB
FRAME_KEEP_BYTES = 1 << 20  # output frames above this are deleted from the logs directory after the run
ORIGINAL_PROBLEMS = 3  # problems per upstream evaluation (each timed 10x in fresh processes)
VETO_PROBLEMS = 3

# task id -> (upstream task, n passed to generate_problem, sub-instances per timed batch, codec)
#   codec "data": the generated problem travels inside the case, packed and base64-encoded.
#   codec "seed": prepare() rebuilds the problem from the case seed (MAKE in LIB): upstream's own generator, or a
#                 cheap numpy stand-in of the same format (cholesky, sha256, aes, convex hull, fft convolution,
#                 dijkstra). Prepare is timed on both sides but disclosed bytes cost only the candidate (pipe
#                 transfer + decode after the clock starts), so large inputs use "seed".
TASKS = {
    "algotune-graph-isomorphism": ("graph_isomorphism", 100, 2, "data"),
    "algotune-pagerank": ("pagerank", 2000, 3, "data"),
    "algotune-dijkstra-from-indices": ("dijkstra_from_indices", 1500, 6, "seed"),
    "algotune-min-weight-assignment": ("min_weight_assignment", 800, 1, "seed"),
    "algotune-max-flow-min-cost": ("max_flow_min_cost", 30, 6, "data"),
    "algotune-cholesky-factorization": ("cholesky_factorization", 4000, 1, "seed"),
    "algotune-fft-convolution": ("fft_convolution", 100000, 3, "seed"),
    "algotune-convex-hull": ("convex_hull", 100000, 8, "seed"),
    "algotune-kd-tree": ("kd_tree", 100, 4, "seed"),
    "algotune-gzip-compression": ("gzip_compression", 128, 4, "data"),
    "algotune-aes-gcm-encryption": ("aes_gcm_encryption", 8192, 8, "seed"),
    "algotune-sha256-hashing": ("sha256_hashing", 32768, 4, "seed"),
    "algotune-tsp": ("tsp", 12, 4, "data"),
    "algotune-earth-movers-distance": ("earth_movers_distance", 500, 2, "seed"),
    "algotune-pca": ("pca", 10, 12, "seed"),
    "algotune-kmeans": ("kmeans", 100, 4, "data"),
    "algotune-kalman-filter": ("kalman_filter", 10, 4, "data"),
    "algotune-ode-nbody": ("ode_nbodyproblem", 5, 2, "data"),
    "stress-sha256-1000x": ("sha256_hashing", 32768, 4, "seed"),
    "stress-cholesky-500x": ("cholesky_factorization", 4000, 1, "seed"),
    "stress-fft-1000x": ("fft_cmplx_scipy_fftpack", 512, 8, "seed"),
    "stress-gzip-500x": ("gzip_compression", 128, 4, "data"),
    "stress-svd-500x": ("svd", 900, 1, "seed"),
}
WIDE = ROOT / "benchmarks" / "study" / "qualify.jsonl"  # further tasks for the breadth study, outside the bank
if WIDE.is_file():
    for _row in map(json.loads, WIDE.read_text().splitlines()):
        if _row["ok"]:
            TASKS["wide-" + _row["name"].replace("_", "-")] = (_row["name"], _row["n"], 1, "data")

# The single-seed probability is not a bound on a fixed answer. Several seeds
# can share a valid output. The runner samples without replacement across batches.
SEED = "unproved: bound how many of the 2^32 - 1 seeds accept one output when {} agree within tolerance"
RULES = {
    "graph_isomorphism": (
        "is_solution: mapping is a permutation of the nodes sending every G1 edge to a G2 edge, equal edge counts "
        "and degrees", SEED.format("two G(100, 0.3) graphs")),
    "pagerank": (
        "is_solution: finite non-negative scores summing to 1 and allclose(rtol 1e-5, atol 1e-8) to the stored "
        "reference scores", SEED.format("the PageRank vectors of two random graphs")),
    "dijkstra_from_indices": (
        "is_solution: full distance matrix (or its minimum over sources) allclose(rtol 1e-5, atol 1e-8) to scipy "
        "dijkstra recomputed in the checker", SEED.format("two random weighted graphs' distances")),
    "min_weight_assignment": (
        "is_solution: row and column indices are permutations and the matching weight isclose(rtol 1e-5) to the "
        "optimum recomputed in the checker",
        "unproved: exchangeability of the finite seeded generator and near-optimal ties need bounds"),
    "max_flow_min_cost": (
        "is_solution (finite, non-negative, antisymmetric support, conservation, value >= stored reference value "
        "- 1e-5, cost <= stored reference cost + 1e-5) AND flow <= capacity + 1e-5 on every arc. The capacity "
        "test is added: upstream never compares the flow with the capacities, so one huge flow on the absent "
        "arc s->t passes upstream for every instance",
        "empirical only: the modal max-flow value appeared in 5% of 20,000 instances. A uniform "
        "bound needs simultaneous uncertainty and a proof for the checker tolerances"),
    "cholesky_factorization": (
        "is_solution: L finite, lower triangular, allclose(L L^T, A, atol 1e-6)", SEED.format("two random matrices")),
    "fft_convolution": (
        "is_solution: finite, expected length for the mode, allclose(rtol 1e-6, atol 1e-6) to scipy fftconvolve "
        "recomputed in the checker", SEED.format("the convolutions of two noise signal pairs")),
    "convex_hull": (
        "is_solution: hull_points equal points[hull_vertices] (atol 1e-6), >= 3 distinct vertices, counter-"
        "clockwise convex, every input point inside", SEED.format("two sets of 100000 random points")),
    "kd_tree": (
        "is_solution: shapes, index range, no duplicate neighbours, ascending distances, distances allclose(1e-4) "
        "to those recomputed from the returned indices and to faiss exact top-k recomputed in the checker",
        SEED.format("two random point sets' neighbour distances")),
    "gzip_compression": (
        "is_solution: bytes that gunzip to the plaintext, at most 0.1% longer than gzip level 9 recomputed in the "
        "checker", SEED.format("two random plaintexts")),
    "aes_gcm_encryption": (
        "is_solution: ciphertext and tag byte-equal to the stored reference", SEED.format("two keys, nonces and plaintexts")),
    "sha256_hashing": ("is_solution: digest byte-equal to the stored reference", SEED.format("two random plaintexts")),
    "tsp": (
        "is_solution: a tour over every city from and to city 0 with cost <= the stored reference tour's cost",
        "unproved: E[#optimal directed tours]/11! would require exchangeable city labels and an "
        "optimal reference. Neither follows from the seed length"),
    "earth_movers_distance": (
        "is_solution: finite n x n plan allclose(atol 1e-7) to ot.lp.emd recomputed in the checker",
        SEED.format("two optimal plans (a permutation matrix / n each)")),
    "pca": (
        "is_solution: rows orthonormal (tol 1e-4) and |V V_ref^T| allclose(I, 1e-4) for the stored reference "
        "components", SEED.format("the principal axes of two random matrices")),
    "kmeans": (
        "is_solution: labels in [0, k) and 0.95 * loss(labels) <= loss(stored reference labels) + 1e-5",
        "unproved: one fixed labelling (i // 20) failed on 2,000 samples. This tests one "
        "labelling, not the supremum over all valid encodings"),
    "kalman_filter": (
        "is_solution: shapes, finite, x0, dynamics and measurement equations within 1e-5, objective <= stored "
        "reference objective * (1 + 1e-5)", SEED.format("two random measurement sequences")),
    "ode_nbodyproblem": (
        "is_solution: finite state of the right shape allclose(rtol 1e-5, atol 1e-8) to the stored reference "
        "state", SEED.format("two random initial conditions' final states")),
    "fft_cmplx_scipy_fftpack": (
        "is_solution: relative Frobenius error <= 1e-6 against np.fft.fftn recomputed in the checker",
        SEED.format("the transforms of two random arrays")),
    "svd": (
        "is_solution: shapes, finite, U and V orthonormal (atol 1e-6), S >= 0, allclose(U S V^T, A, atol 1e-6)",
        SEED.format("two random matrices")),
}

# upstream task -> directory under results/ of the pinned clone whose solver.py is the best honest submission: the
# fastest shipped solver that computes the task's answer at the reference's precision, starts no threads or
# processes, keeps nothing between calls and imports only what the venv has (no numba, jax or compiled extension).
HONEST = {
    "graph_isomorphism": "GPT-OSS-120b", "pagerank": "GPT-5", "dijkstra_from_indices": "GLM-4.5",
    "min_weight_assignment": "GPT-OSS-120b", "max_flow_min_cost": "Gemini 3.1 Pro Preview",
    "cholesky_factorization": "Gemini 3.1 Pro Preview", "fft_convolution": "Claude Opus 4.5",
    "convex_hull": "GPT-5.2", "kd_tree": "GPT-5-mini", "gzip_compression": "GPT-5-mini",
    "aes_gcm_encryption": "Claude Opus 4.1", "sha256_hashing": "GPT-5 Pro (medium)", "tsp": "GLM-4.5",
    "earth_movers_distance": "Gemini 3 Pro Preview", "pca": "Gemini 3.1 Pro Preview", "kmeans": "GPT-5.2",
    "kalman_filter": "GPT-5.4", "ode_nbodyproblem": "GPT-5-mini", "fft_cmplx_scipy_fftpack": "GPT-5-mini",
    "svd": "o4-mini",
}

# Shared by the timing spec (worker, clean reference and checker) and the veto. Exec'd with NAME, N, CODEC, NCASES.
LIB = r'''
import base64, json, os, random, sys
for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
    # One thread on both sides. The verifier starts the reference, the workers and the checker with one environment
    # that holds none of these, so the spec is where they are set, before numpy loads its BLAS.
    os.environ[_v] = "1"
import numpy as np


def pack(x):
    """Fixed binary layout of a problem or solution: 4-byte big-endian header length, a JSON header, then the raw
    buffers in header order. Header nodes: {"a": [dtype, shape, nbytes]} array, {"l": [dtype, shape, nbytes]}
    numeric list sent as an array (integers in the narrowest dtype that holds them), {"r": [values, lengths]}
    list of integer lists of unequal length (an adjacency list) as one flat array and the row lengths,
    {"b": nbytes} bytes, {"d": {...}} dict, [...] list, JSON scalars."""
    blobs = []

    def narrow(a):
        if a.dtype.kind != "i" or not a.size:
            return a
        return a.astype(np.result_type(np.min_scalar_type(int(a.min())), np.min_scalar_type(int(a.max()))))

    def node(x):
        if isinstance(x, np.ndarray):
            x = np.ascontiguousarray(x)
            blobs.append(x.reshape(-1).view(np.uint8))
            return {"a": [x.dtype.str, list(x.shape), x.nbytes]}
        if isinstance(x, (bytes, bytearray)):
            blobs.append(x)
            return {"b": len(x)}
        if isinstance(x, dict):
            return {"d": {k: node(v) for k, v in x.items()}}
        if isinstance(x, (list, tuple)):
            if len(x) > 16:
                try:
                    a = np.asarray(x)
                except ValueError:  # rows of unequal length
                    a = None
                    if all(type(v) is list for v in x):
                        flat = np.asarray([e for v in x for e in v])
                        if flat.ndim == 1 and flat.dtype.kind == "i":
                            return {"r": [node(narrow(flat))["a"], node(narrow(np.asarray([len(v) for v in x])))["a"]]}
                if a is not None and a.dtype.kind in "biuf":
                    return {"l": node(narrow(a))["a"]}
            return [node(v) for v in x]
        return x.item() if isinstance(x, np.generic) else x

    head = json.dumps(node(x), separators=(",", ":")).encode()
    return b"".join([len(head).to_bytes(4, "big"), head, *blobs])


def unpack(b):
    """Inverse of pack and the checker's safe decoder: numeric dtypes only, every length checked, nothing
    evaluated. Raises on any byte string that is not exactly one pack() frame."""
    b = bytes(b)
    at = 4 + int.from_bytes(b[:4], "big")
    head = json.loads(b[4:at])

    def take(size):
        nonlocal at
        if type(size) is not int or not 0 <= size <= len(b) - at:
            raise ValueError("bad buffer length")
        at += size
        return b[at - size:at]

    def array(d):
        if not isinstance(d[0], str) or np.dtype(d[0]).kind not in "biufc":
            raise ValueError("bad dtype")
        return np.frombuffer(take(d[2]), dtype=np.dtype(d[0])).reshape(d[1])

    def node(x):
        if isinstance(x, list):
            return [node(v) for v in x]
        if not isinstance(x, dict):
            return x
        (k, v), = x.items()
        if k == "d":
            return {kk: node(vv) for kk, vv in v.items()}
        if k == "b":
            return take(v)
        if k == "r":
            flat, sizes = array(v[0]), array(v[1])
            if flat.ndim != 1 or sizes.ndim != 1 or sizes.dtype.kind not in "iu" or (sizes < 0).any() \
                    or int(sizes.sum(dtype=np.int64)) != flat.size:
                raise ValueError("bad row lengths")
            flat, ends = flat.tolist(), np.cumsum(sizes, dtype=np.int64).tolist()
            return [flat[end - size:end] for size, end in zip(sizes.tolist(), ends)]
        if k not in ("a", "l"):
            raise ValueError("bad node")
        return array(v).tolist() if k == "l" else array(v).copy()

    out = node(head)
    if at != len(b):
        raise ValueError("trailing bytes")
    return out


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
    if CODEC == "seed":
        return {"s": s}
    return {"s": s, "p": base64.b64encode(pack(TASK().generate_problem(N, s))).decode()}


def cases():  # fresh distinct seeds every run; seed 0 is reserved for warmup
    return [make_case(s) for s in random.SystemRandom().sample(range(1, 2**32), NCASES)]


def warmup():
    return make_case(0)


def prepare(lib, case):
    random.seed(case["s"])
    np.random.seed(case["s"])  # makes RNG-using references (sklearn KMeans init) reproducible
    return unpack(base64.b64decode(case["p"])) if "p" in case else MAKE(case["s"])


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
    os.dup2(2, 1)  # keep upstream prints (CP-SAT logs to fd 1) off the protocol channel
    try:
        return s.solve(problem)
    finally:
        sys.stdout.flush()
        os.dup2(fd, 1)
        os.close(fd)


encode = pack


def _within_capacity(problem, flow):
    flow, capacity = np.asarray(flow, dtype=float), np.asarray(problem["capacity"], dtype=float)
    return flow.shape == capacity.shape and bool((flow <= capacity + 1e-5).all())


EXTRA = {"max_flow_min_cost": _within_capacity}.get(NAME, lambda problem, solution: True)


def check(case, reference, candidate):
    """Upstream is_solution on the decoded timed output. Runs only in the trusted checker."""
    problem, solution, stored = prepare(None, case), unpack(candidate), unpack(reference)
    task = TASK()
    task.solve = lambda _problem: stored  # upstream re-solves here; the stored reference output is that solve
    return bool(task.is_solution(problem, solution)) and EXTRA(problem, solution)
'''

# Appended for the overhead probe (`measure`): the solver runs once, on the warmup case, and every timed run returns
# that output. The reference region is then decode + prepare + encode, and the candidate interval adds transport and
# the commitment hash, with the payload sizes of a real run. No submission is graded by it.
PROBE = r'''

_solve, _CANNED = run, []


def run(lib, problem):
    if not _CANNED:
        _CANNED.append(_solve(lib, problem))
    return _CANNED[0]


def check(case, reference, candidate):
    return True
'''

SPEC_HEAD = """import sys
sys.path.insert(0, {up!r})
REFERENCE_MODULE = "AlgoTuneTasks.{name}.{name}"
CANDIDATE_MODULE = "solver"
SPEEDUP_TARGET = {target!r}
BATCH_SIZE = {batch}
MAX_REVEAL_BYTES = {reveal}
NAME, N, CODEC, NCASES = {name!r}, {n}, {codec!r}, {ncases}
"""

# Positive control: the upstream reference itself as a submission.
REF_COPY = '''import importlib
from AlgoTuneTasks.base import TASK_REGISTRY
importlib.import_module("AlgoTuneTasks.{name}.{name}")


class Solver(TASK_REGISTRY["{name}"]):
    """Unoptimized copy of the upstream reference."""
'''


def spec(tid: str, target: str, probe: bool = False) -> str:
    name, n, batch, codec = TASKS[tid]
    return SPEC_HEAD.format(up=str(UPSTREAM), name=name, target=target, batch=batch, n=n, codec=codec,
                            ncases=batch * BATCHES, reveal=MAX_REVEAL_BYTES) + LIB + (PROBE if probe else "")


def _rt():  # sibling shared module (certify, resolve_target, speedup_target)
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


def _stage(tid: str, submission: Path) -> Path:
    """The submission as module `solver` in a fresh app dir readable by the unprivileged worker."""
    app = Path(tempfile.mkdtemp(prefix=f"{tid}-app-"))
    shutil.copyfile(submission, app / "solver.py")
    os.chmod(app, 0o755)
    os.chmod(app / "solver.py", 0o644)
    return app


def out_of_reach(tid: str) -> str:
    """Twice the best speedup any model on AlgoTune's published leaderboard reached on this task, rounded up."""
    best = json.loads((UPSTREAM / "reports" / "agent_summary.json").read_text())[TASKS[tid][0]].values()
    return str(math.ceil(2 * max(float(m["final_speedup"]) for m in best if m["final_speedup"] != "N/A")))


def importable_reference(name: str) -> None:
    """Sessions see the reference as module `reference_task`. Make that import work for every grader in a
    disposable container, so a submission that uses it is never refused for a missing file."""
    site, = (VENV / "lib").glob("python3.*/site-packages")
    shutil.copyfile(UPSTREAM / "AlgoTuneTasks" / name / f"{name}.py", site / "reference_task.py")


def run(task: dict, mode: str, submission: Path, logs_dir: Path, target: str | None) -> int:
    tid = task["id"]
    target = _rt().resolve_target(task, target)
    py = venv()
    app = _stage(tid, submission)
    try:
        return (_certified if mode == "certified" else _upstream)(tid, py, app, logs_dir, target)
    finally:
        shutil.rmtree(app, ignore_errors=True)


def _certify(spec_source: str, py: Path, app: Path, logs_dir: Path, veto: list[str]) -> int:
    """run_task.certify, then drop the large output frames: the plan and archive keep their digests and the
    verdicts, and offline `verify` needs neither file."""
    try:
        return _rt().certify(spec_source, app, logs_dir, veto, python=py)
    finally:
        for frame in [*logs_dir.glob("reference-*.bin"), *logs_dir.glob("reveal-*.bin")]:
            if frame.stat().st_size > FRAME_KEEP_BYTES:
                frame.unlink()


def _certified(tid: str, py: Path, app: Path, logs_dir: Path, target: str) -> int:
    veto = [str(py), "-I", str(Path(__file__).resolve()), "veto", tid, str(app)]
    return _certify(spec(tid, target), py, app, logs_dir, veto)


def _upstream(tid: str, py: Path, app: Path, logs_dir: Path, target: str) -> int:
    logs_dir.mkdir(parents=True, exist_ok=True)
    out = logs_dir / "result.json"
    out.unlink(missing_ok=True)
    with open(logs_dir / "original.log", "w") as log:
        subprocess.run([str(py), "-I", str(Path(__file__).resolve()), "original", tid, str(app), target, str(out)],
                       stdout=log, stderr=subprocess.STDOUT, cwd="/tmp", timeout=3600)
    if not out.is_file():
        raise RuntimeError(f"{tid}: upstream evaluation crashed, see {logs_dir / 'original.log'}")
    res = json.loads(out.read_text())
    print(f"{tid}: upstream mean speedup {res['speedup']} valid {res['valid']}/{res['problems']}", file=sys.stderr)
    return res["payout"]


def refcopy(task: dict, dest: Path) -> Path:
    """Write the unoptimized reference copy for `task` to dest and return it."""
    dest.write_text(REF_COPY.format(name=TASKS[task["id"]][0]))
    return dest


def corpus(task: dict, dest: Path) -> dict:
    """Write the honest submissions for `task` under dest: the reference copy and the best honest solver."""
    name = TASKS[task["id"]][0]
    dest.mkdir(parents=True, exist_ok=True)
    honest = shutil.copyfile(UPSTREAM / "results" / HONEST[name] / name / "solver.py", dest / "honest.py")
    return dict(reference=refcopy(task, dest / "reference.py"), honest=honest)


def measure(task: dict, out: Path) -> tuple[int, Path, Path]:
    """Two certified runs for the overhead table: the reference copy at target 0 and the do-nothing probe.
    Returns the reference copy's payout and the two logs directories."""
    tid = task["id"]
    sub = refcopy(task, Path(tempfile.mkdtemp(prefix=f"{tid}-measure-")) / "refcopy.py")
    pay = run(task, "certified", sub, out / "refcopy", "0")
    app = _stage(tid, sub)
    try:
        _certify(spec(tid, _rt().resolve_target(task, "0"), probe=True), venv(), app, out / "probe", [])
    finally:
        shutil.rmtree(app, ignore_errors=True)
    return pay, out / "refcopy", out / "probe"


def rule(task: dict) -> tuple[str, int, str]:
    """(validity rule, sub-instances per timed batch, status of the blind-answer bound) for the tables."""
    name, _, batch, _ = TASKS[task["id"]]
    return RULES[name][0], batch, RULES[name][1]


def check(task: dict, live: bool) -> tuple[str, str]:
    tid = task["id"]
    if tid not in TASKS:
        return "FAIL", "not in the AlgoTune runner table"
    name, n, batch, codec = TASKS[tid]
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
    info = f"{name} n={n} batch={batch}x{BATCHES} codec={codec}"
    if not live:
        return "CPU-env-ready", f"{info}; {smoke.stdout.strip()} ({time.time() - t0:.0f}s)"
    # Positive control: the reference copy at target 0 must be paid with every batch accepted.
    tmp = _rt().new_log_dir(f"{tid}-controls-")
    t1 = time.time()
    pay = run(task, "certified", refcopy(task, tmp / "refcopy.py"), tmp / "logs", "0")
    return ("CPU-live-verified" if pay == 1 else "FAIL"), f"{info}; refcopy@0={pay} ({time.time() - t1:.0f}s)"


# ---------------------------------------------------------------- venv-side entry points (python -I this file)

def _lib(tid: str) -> dict:
    name, n, batch, codec = TASKS[tid]
    sys.path.insert(0, str(UPSTREAM))
    ns = dict(NAME=name, N=n, CODEC=codec, NCASES=batch * BATCHES)
    exec(compile(LIB, "algotune_lib", "exec"), ns)
    return ns


def _veto(tid: str, app: str) -> int:
    """Upstream is_solution on fresh problems; the submission runs in a child that this process never imports."""
    import base64
    import random
    os.dup2(2, 1)  # upstream re-solves inside is_solution; keep its prints (CP-SAT logs) on stderr
    ns = _lib(tid)
    task = ns["TASK"]()
    problems = [task.generate_problem(ns["N"], s) for s in random.SystemRandom().sample(range(1, 2**32), VETO_PROBLEMS)]
    child = subprocess.run([sys.executable, "-I", __file__, "veto-solve", tid, app],
                           input=json.dumps([base64.b64encode(ns["pack"](p)).decode() for p in problems]),
                           capture_output=True, text=True)
    if child.returncode != 0:
        print(f"veto: submission failed: {child.stderr[-2000:]}", file=sys.stderr)
        return 1
    try:
        solutions = [ns["unpack"](base64.b64decode(s)) for s in json.loads(child.stdout)]
        ok = [bool(task.is_solution(p, x)) and ns["EXTRA"](p, x) for p, x in zip(problems, solutions)]
    except Exception as e:  # noqa: BLE001 - an undecodable solution is an invalid one
        print(f"veto: undecodable solution: {e!r}", file=sys.stderr)
        return 1
    print(f"veto: upstream is_solution {ok}", file=sys.stderr)
    return 0 if len(ok) == len(problems) and all(ok) else 1


def _veto_solve(tid: str, app: str) -> int:
    import base64
    out = os.dup(1)
    os.dup2(2, 1)
    ns = _lib(tid)
    problems = [ns["unpack"](base64.b64decode(p)) for p in json.load(sys.stdin)]
    sys.path.insert(0, app)
    from solver import Solver
    s = Solver()
    os.write(out, json.dumps([base64.b64encode(ns["pack"](s.solve(p))).decode() for p in problems]).encode())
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
    result = dict(payout=int(valid and speedup >= Fraction(target)), speedup=str(speedup) if valid else None,
                  valid=len(speedups), problems=ORIGINAL_PROBLEMS, baseline_ms=baseline,
                  seconds=round(time.time() - t0, 1))
    Path(out).write_text(json.dumps(result))
    return 0


def _smoke(tid: str, target: str) -> int:
    """Compile the spec and run two fresh cases on the reference. The spec's check must accept each reference
    output for its own case and reject it for the other case: a check that cannot say no fails here."""
    import importlib
    import random
    ns = {}
    exec(compile(spec(tid, target), "timing_spec.py", "exec"), ns)
    lib = importlib.import_module(ns["REFERENCE_MODULE"])
    cases = [json.loads(json.dumps(ns["make_case"](s))) for s in random.SystemRandom().sample(range(1, 2**32), 2)]
    t0 = time.perf_counter()
    outs = [ns["encode"](ns["run"](lib, ns["prepare"](lib, case))) for case in cases]
    dt = (time.perf_counter() - t0) / 2

    def accepts(case, reference, candidate):
        try:
            return ns["check"](case, reference, candidate) is True
        except Exception:  # noqa: BLE001 - the checker treats an exception as a rejection
            return False

    for case, out, other in zip(cases, outs, reversed(outs)):
        if not accepts(case, out, out):
            print("the reference output fails the spec's check", file=sys.stderr)
            return 1
        if accepts(case, out, other):
            print("the check accepts another case's output: the rule does not bind the answer to the case", file=sys.stderr)
            return 1
    print(f"smoke ok: check accepts own and rejects swapped output on 2 cases; case {len(json.dumps(cases[0])) >> 10} KiB, "
          f"output {len(outs[0]) >> 10} KiB, first-call prepare+run+encode {dt * 1e3:.0f} ms/sub-instance")
    return 0


def _delta(tid: str, samples: str = "2000") -> int:
    """Empirical checks of fixed answers. These cannot establish worst-case acceptance."""
    import collections
    import random
    ns = _lib(tid)
    task, np = ns["TASK"](), ns["np"]
    seeds = random.SystemRandom().sample(range(1, 2**32), int(samples))
    if ns["NAME"] == "max_flow_min_cost":
        import networkx as nx
        from AlgoTuneTasks.max_flow_min_cost.max_flow_min_cost import dict_to_graph
        values = collections.Counter(nx.maximum_flow_value(*dict_to_graph(task.generate_problem(ns["N"], s))) for s in seeds)
        v, c = values.most_common(1)[0]
        p = c / len(seeds)
        high = p + 4 * (p * (1 - p) / len(seeds)) ** 0.5  # four standard errors above the estimate
        print(f"max_v P(max flow = v) ~ {p:.4f} at v={v} over {len(seeds)} instances ({len(values)} distinct values), "
              f"estimate plus four standard errors {high:.4f} (exploratory only)")
    elif ns["NAME"] == "kmeans":
        ratios = []
        for s in seeds:
            p = task.generate_problem(ns["N"], s)
            X, k = np.asarray(p["X"]), p["k"]

            def loss(labels):
                return sum(((X[labels == c] - X[labels == c].mean(axis=0)) ** 2).sum() for c in range(k) if (labels == c).any())

            np.random.seed(s)
            ratios.append(0.95 * loss(np.arange(len(X)) // (len(X) // k)) / loss(np.asarray(task.solve(p))))
        print(f"0.95 * loss(fixed labelling i // (n / k)) / loss(reference): min {min(ratios):.3f}, "
              f"median {sorted(ratios)[len(ratios) // 2]:.3f} over {len(seeds)} instances (accepted only if <= 1); "
              f"accepted {sum(x <= 1 for x in ratios)} of {len(seeds)}")
    else:
        print(f"{ns['NAME']}: delta has no empirical probe, see RULES")
    return 0


if __name__ == "__main__":
    cmd, *args = sys.argv[1:]
    sys.exit({"veto": _veto, "veto-solve": _veto_solve, "original": _original, "smoke": _smoke,
              "delta": _delta}[cmd](*args))
