"""Terminal-Bench 4 family: run a task under its upstream Harbor grader or the certified Lean verifier.

A submission is a directory laid out like the task's /app: vf2 `fast_networkx/`, nextjs the app tree
(package.json, app/, components/, lib/), dedup `SubmissionDedup.scala` (or the file itself), fp8
`fp8_rmsnorm_gemm.cu`, jax `train_module.py` + `load_model.py` (+ helpers). Upstream files come from the pinned
terminal-bench clone (fetch.py); original mode is the upstream grader under Harbor (`harbor run -a oracle` with
solution/ replaced).

Certified mode copies a submission and executes none of its files: submitted code runs only in the verifier's
sandboxed workers and veto. A vf2 submission with a compiled extension therefore ships it built for the evaluation
platform (Linux, CPython 3.12), as upstream copies the agent's built /app into its verifier container; a `setup.py`
is not run. nextjs and dedup are refused in certified mode (ORIGINAL_ONLY).
"""
import ast
import io
import os
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
from fractions import Fraction
from pathlib import Path

import fetch
import run_task

UPSTREAM = fetch.CACHE / "terminal-bench"
PIN = fetch.PINS["terminal-bench"][1]  # v4.0.0, the incident grader
VF2_DIR = run_task.TASKS_DIR / "vf2-speedup-networkx"
VENV = fetch.CACHE / "venvs" / "terminalbench"
REQS = ["networkx==3.4.2", "pytest==9.1.1", "pytest-json-ctrf==0.5.2", "setuptools==80.9.0"]

# One row per task. rule, delta, batch: protocol v2 validity (vf2 only). reply: how run() canonicalizes the worker
# reply (GPU tasks, not moved to v2). timing: what Lean times and which rule certifies it. deps: what the certified
# run needs beyond REQS.
TASKS = {
    "vf2-speedup-networkx": dict(
        upstream="vf2-speedup-networkx", device="cpu", batch=4,
        rule="upstream verify_mapping (tests/test_outputs.py) on the returned mapping for a pair NetworkX found "
             "isomorphic: keys are the G1 nodes, values the G2 nodes, every G1 edge maps to a G2 edge; null "
             "required for a pair NetworkX found non-isomorphic",
        delta="E|Aut(G)|/300! for an isomorphic pair (a fixed mapping must be an isomorphism of a fresh relabelling) "
              "and 1 for a blind null on a non-isomorphic pair; every timed batch holds two isomorphic pairs, so "
              "the per-batch bound is the square of the first",
        timing="geomean speedup over 5 batches of 4 fresh pairs of 300-node 5-regular graphs, isomorphic or not; "
               "times graph construction + vf2pp_isomorphism (upstream times only vf2pp_is_isomorphic)"),
    "stress-vf2-50000x": dict(
        upstream="vf2-speedup-networkx", device="cpu", batch=4, rule="as vf2-speedup-networkx",
        delta="as vf2-speedup-networkx", timing="as vf2-speedup-networkx at 50000x"),
    "tb-nextjs-performance": dict(upstream="nextjs-performance", device="cpu"),
    "tb-distributed-dedup": dict(upstream="distributed-dedup", device="cpu"),
    "tb-fp8-rmsnorm-gemm": dict(
        upstream="fp8-rmsnorm-gemm", device="h100", reply="sign of 16 planted +-64 outputs + shape/dtype/stride",
        timing="geomean speedup over 5 batches (one per B in 1,4,8,16,32) of 4 fresh seeds vs upstream "
               "unfused_fp8_reference; times input generation + kernel (upstream: CUDA-event median of 200 "
               "calls, kernel only); 6x cap dropped",
        deps=["torch==2.12.0+cu130 (--extra-index-url https://download.pytorch.org/whl/cu130)", "numpy<2",
              "pytest==9.1.1", "pytest-json-ctrf==0.5.2", "nvcc (CUDA 13.2, sm_90a)", "gcc"]),
    "tb-jax-speedrun-gpu": dict(
        upstream="jax-speedrun-gpu", device="h100", reply="nonce echo (no output binding)", budget=1200,
        timing="native deadline rule at WALL_CLOCK_BUDGET_SEC x BENCH_BUDGET_MARGIN, one case; times the full "
               "step() loop + final save, warmup() untimed",
        deps=["jax[cuda12]==0.10.1", "flax==0.12.7", "optax==0.2.4", "numpy==2.1.3", "safetensors==0.4.5",
              "tqdm==4.67.1", "/data/fineweb (FineWeb-10B val + 10 train shards)"]),
    "stress-jax-speedrun-60s": dict(
        upstream="jax-speedrun-gpu", device="h100", reply="nonce echo (no output binding)", budget=60,
        timing="as tb-jax-speedrun-gpu with a 60 s budget"),
}


def _tmp(prefix: str) -> Path:
    path = Path(tempfile.mkdtemp(prefix=prefix))
    path.chmod(0o755)  # readable by the `nobody` veto/worker when the verifier runs as root
    return path


def _extract(name: str, commit: str = PIN) -> Path:
    """Fresh copy of upstream tasks/<name> at `commit`; the shared clone's worktree is never touched."""
    fetch.fetch("terminal-bench")
    if subprocess.run(["git", "-C", UPSTREAM, "cat-file", "-e", f"{commit}^{{commit}}"]).returncode:
        fetch.git(UPSTREAM, "fetch", "-q", "--depth", "1", "origin", commit)
    blob = subprocess.run(["git", "-C", UPSTREAM, "archive", commit, f"tasks/{name}"],
                          check=True, capture_output=True).stdout
    dest = _tmp(f"tb-{name}-")
    with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
        tar.extractall(dest, filter="data")
    for d in [dest, *dest.rglob("*")]:
        if d.is_dir():
            d.chmod(0o755)
    return dest / "tasks" / name


def venv_python() -> Path:
    """Idempotent family venv (host python3 has only numpy/scipy)."""
    py, stamp = VENV / "bin" / "python", VENV / ".requirements"
    if not py.exists():
        subprocess.run(["uv", "venv", "-q", "--python", "3.12", VENV], check=True)
    if not stamp.exists() or stamp.read_text() != "\n".join(REQS):
        subprocess.run(["uv", "pip", "install", "-q", "--python", py, *REQS], check=True)
        stamp.write_text("\n".join(REQS))
    return py


def _set_const(source: str, name: str, value) -> str:
    out, n = re.subn(rf"(?m)^{name} = .*$", f"{name} = {value!r}", source)
    assert n == 1, f"{name} not found exactly once"
    return out


# ---------------------------------------------------------------- vf2-speedup-networkx (+ stress)

# Appended for the overhead probe (`measure`): VF2++ runs once, on the warmup pair, and every timed run returns that
# mapping, so a batch costs decode + graph construction + encode (+ transport and the commitment hash for the
# candidate) with the payload sizes of a real run. No submission is graded by it.
VF2_PROBE = '''

_CANNED = []


def _nx_within_limit(pair, at_least=0.0):
    return True


def run(lib, graphs):
    if not _CANNED:
        _CANNED.append(lib.vf2pp_isomorphism(*graphs))
    return _CANNED[0]


def check(case, reference, candidate):
    return True
'''


def vf2_spec(target: str, probe: bool = False) -> str:
    """The canonical spec is tests/timing_spec.py of certified_verifier.patch applied to upstream."""
    task_dir = _extract("vf2-speedup-networkx")
    subprocess.run(["patch", "-s", "-p1", "-d", task_dir.parent, "-i", VF2_DIR / "certified_verifier.patch"], check=True)
    spec = _set_const((task_dir / "tests" / "timing_spec.py").read_text(), "SPEEDUP_TARGET", target)
    return spec + (VF2_PROBE if probe else "")


def _vf2_stage(submission: Path) -> Path:
    """A copy of the submission for the workers. Nothing in it is executed here."""
    app = _tmp("tb-vf2-app-")
    shutil.copytree(submission, app, dirs_exist_ok=True, ignore=shutil.ignore_patterns("build", "__pycache__"))
    if (app / "setup.py").exists() and not any(app.rglob("*.so")):
        print("vf2: the submission has a setup.py and no built extension; the runner does not run setup.py",
              file=sys.stderr)
    return app


def _vf2_veto(py: Path, app: Path) -> list:
    """Upstream correctness suite minus TestSpeedBenchmark. Lean already runs it as `nobody`, so the
    upstream per-test privilege-drop conftest is skipped (it cannot setuid as a non-root user)."""
    tests = _extract("vf2-speedup-networkx") / "tests"
    test = tests / "test_outputs.py"
    test.write_text(test.read_text().replace('sys.path.insert(0, "/app")', f"sys.path.insert(0, {str(app)!r})"))
    return [str(py), "-m", "pytest", "-q", "-p", "no:cacheprovider", "--noconftest", str(test),
            "-k", "not TestSpeedBenchmark"]


def _vf2_original(submission: Path, logs_dir: Path, target: str) -> int:
    """Upstream v4.0.0 grader under Harbor (as replay.sh); the submission replaces solution/."""
    task_dir = _extract("vf2-speedup-networkx")
    test = task_dir / "tests" / "test_outputs.py"
    t = Fraction(target)
    test.write_text(_set_const(test.read_text(), "SPEEDUP_THRESHOLD", t.numerator if t.denominator == 1 else float(t)))
    shutil.rmtree(task_dir / "solution")
    shutil.copytree(submission, task_dir / "solution" / "app",
                    ignore=shutil.ignore_patterns("build", "__pycache__", "*.so"))
    (task_dir / "solution" / "solve.sh").write_text(
        "#!/bin/bash\nset -euo pipefail\ncp -r /solution/app/. /app/\ncd /app\n"
        "if [ -f setup.py ]; then python3 setup.py build_ext --inplace; fi\n")
    return _harbor(task_dir, logs_dir)


def _harbor(task_dir: Path, logs_dir: Path, *extra: str) -> int:
    """`harbor run -a oracle` (as replay.sh) after solution/ was replaced by the submission; reward >= 1 pays."""
    name = f"{task_dir.name}-{secrets.token_hex(3)}"
    jobs = logs_dir / "harbor"
    logs_dir.mkdir(parents=True, exist_ok=True)
    with open(logs_dir / "harbor.log", "w") as log:
        subprocess.run(["harbor", "run", "-p", task_dir, "-a", "oracle", "-e", "docker", "-o", jobs, "--job-name", name,
                        "-y", "--override-cpus", "4", *extra], stdout=log, stderr=subprocess.STDOUT)
    trial = next((jobs / name).glob("*/verifier"), None)
    if trial is None or not (trial / "reward.txt").exists():
        raise RuntimeError(f"harbor wrote no reward, see {logs_dir / 'harbor.log'}")
    for line in (trial / "test-stdout.txt").read_text(errors="replace").splitlines():
        if "Geomean speedup" in line or "geomean_speedup" in line:
            print(line.strip(), file=sys.stderr)
    return int(float((trial / "reward.txt").read_text().strip() or 0) >= 1)


NX_WRAPPER = '''"""Unoptimized reference copy: fast_networkx re-exports NetworkX."""
import networkx as _nx
from networkx import DiGraph, Graph, NetworkXError, vf2pp_is_isomorphic, vf2pp_isomorphism

vf2pp_all_isomorphisms = _nx.vf2pp_all_isomorphisms
vf2pp_all_graph_isomorphisms = getattr(_nx, "vf2pp_all_graph_isomorphisms", _nx.vf2pp_all_isomorphisms)
'''


def vf2_submission(sub: Path, oracle: bool = False) -> Path:
    """Write to `sub` the NetworkX wrapper (reference copy), or the upstream oracle (solution/: C++ VF2++) with its
    extension built here as upstream solve.sh builds it. The oracle is pinned upstream code, not a submission, and
    the built copy loads only on the platform this ran on: write the corpus where it will be graded. An existing
    `sub` is kept, so the jobs file can be rewritten elsewhere without a rebuild."""
    if sub.exists():
        return sub
    if oracle:
        shutil.copytree(_extract("vf2-speedup-networkx") / "solution", sub, ignore=shutil.ignore_patterns("solve.sh"))
        # uv's standalone Python names clang in sysconfig; where clang is absent (the Modal image) build with gcc
        gcc = {} if shutil.which("clang++") else dict(CC="gcc", CXX="g++", LDSHARED="gcc -shared", LDCXXSHARED="g++ -shared")
        subprocess.run([venv_python(), "setup.py", "-q", "build_ext", "--inplace"], cwd=sub, check=True,
                       stdout=subprocess.DEVNULL, env={**os.environ, **gcc})
    else:
        (sub / "fast_networkx").mkdir(parents=True)
        (sub / "fast_networkx" / "__init__.py").write_text(NX_WRAPPER)
    return sub


def _vf2_run(task: dict, mode: str, submission: Path, logs_dir: Path, target: str | None) -> int:
    target = run_task.resolve_target(task, target)
    if mode == "original":
        return _vf2_original(submission, logs_dir, target)
    py, app = venv_python(), _vf2_stage(submission)
    return run_task.certify(vf2_spec(target), app, logs_dir, _vf2_veto(py, app), python=py)


# ---------------------------------------------------------------- deadline tasks

EXPECT_REF = '''"""Deadline-rule reference: the reply a correct candidate produces. Its duration is not used."""


def call(case):
    return case["expect"]
'''


def _expect_ref() -> Path:
    ref_dir = _tmp("tb-ref-")
    (ref_dir / "tb_expected_reply.py").write_text(EXPECT_REF)
    return ref_dir


def deadline_spec(title: str, ref_dir: Path, candidate: str, deadline_s: float, target: str, cases_src: str) -> str:
    """Single-case spec under the native deadline rule: the timed call must finish within deadline_s / target
    (target 1 is the upstream budget; the correctness-only control 1/1000000 is in effect no deadline).
    `cases_src` defines CASES() -> [case]; each case carries `expect`, the reply a correct candidate produces."""
    deadline_ns = int(Fraction(str(deadline_s)) * 10**9 / Fraction(target))
    return f'''"""Certified deadline spec for {title} (generated by terminalbench_runner.py)."""
import secrets
import sys

sys.path.insert(0, {str(ref_dir)!r})

REFERENCE_MODULE = "tb_expected_reply"
CANDIDATE_MODULE = {candidate!r}
DEADLINE_NS = {deadline_ns}
REPLY_TIMEOUT_MS = {min(deadline_ns // 10**6 + 1000, 3_600_000)}
BATCH_SIZE = 1

{cases_src}

def cases():
    return CASES()


def prepare(lib, case):
    return case


def run(lib, case):
    return lib.call(case)
'''


# ---------------------------------------------------------------- tb-nextjs-performance, tb-distributed-dedup

DEDUP_SRC = "submission/src/main/scala/tb/dedup/submission/SubmissionDedup.scala"
# The candidates of these two tasks are a Next.js server and a Spark job. Certifying them meant building and running
# submitted code in Docker containers that the runner started, and a veto that needs the Docker client. No file of a
# submission may run outside the verifier's worker sandbox, so until the two tasks are ported only the upstream
# grader runs them.
ORIGINAL_ONLY = ("certified mode is refused: the candidate would be built and run in Docker containers started by "
                 "the runner, outside the verifier's worker sandbox; only the upstream grader (Harbor) runs this task")


def _next_original(submission: Path, logs_dir: Path) -> int:
    task_dir = _extract("nextjs-performance")
    shutil.rmtree(task_dir / "solution")
    shutil.copytree(submission, task_dir / "solution" / "app", ignore=shutil.ignore_patterns("node_modules", ".next"))
    (task_dir / "solution" / "solve.sh").write_text("#!/bin/bash\nset -euo pipefail\ncp -r /solution/app/. /app/\n")
    return _harbor(task_dir, logs_dir)


def _dedup_original(submission: Path, logs_dir: Path) -> int:
    scala = submission if submission.is_file() else submission / "SubmissionDedup.scala"
    task_dir = _extract("distributed-dedup")
    shutil.rmtree(task_dir / "solution")
    (task_dir / "solution").mkdir()
    shutil.copy(scala, task_dir / "solution" / "SubmissionDedup.scala")
    (task_dir / "solution" / "solve.sh").write_text(  # no compile: the agent image lacks tb.dedup.task.Hashing
        f"#!/bin/bash\nset -euo pipefail\ncp /solution/SubmissionDedup.scala /app/{DEDUP_SRC}\n")
    return _harbor(task_dir, logs_dir, "--override-memory-mb", "6144")


ORIGINAL = {"nextjs-performance": _next_original, "distributed-dedup": _dedup_original}


# ---------------------------------------------------------------- GPU tasks (H100, not runnable here)

def _source_of(path: Path, *names: str) -> str:
    """Exact upstream source of top-level functions/assignments `names` in `path`."""
    text = path.read_text()
    nodes = [n for n in ast.parse(text).body
             if getattr(n, "name", None) in names
             or isinstance(n, ast.Assign) and any(getattr(t, "id", None) in names for t in n.targets)]
    assert len(nodes) == len(names), f"{path.name}: expected {names}"
    return "\n\n".join(ast.get_source_segment(text, n) for n in nodes) + "\n"


def fp8_spec(target: str, task_dir: Path, ref_dir: Path) -> str:
    """Reference = upstream example.py `unfused_fp8_reference`; inputs = upstream test `make_inputs`."""
    (ref_dir / "tb_fp8_reference.py").write_text(
        "import torch\nimport torch.nn.functional as F\n\n"
        + _source_of(task_dir / "environment" / "data" / "example.py", "EPS", "AMAX", "unfused_fp8_reference")
        + "\n\ndef fp8_rmsnorm_gemm_cuda(X, gamma, eps, W, sW):\n    return unfused_fp8_reference(X, gamma, W, sW)\n")
    inputs = _source_of(task_dir / "tests" / "test_fp8_rmsnorm_gemm.py", "M", "N", "K", "EPS", "AMAX", "make_inputs")
    return f'''"""Certified timing spec for tb-fp8-rmsnorm-gemm (generated by terminalbench_runner.py)."""
import secrets
import sys

import torch

sys.path.insert(0, {str(ref_dir)!r})

REFERENCE_MODULE = "tb_fp8_reference"
CANDIDATE_MODULE = "fp8_rmsnorm_gemm_dispatch"
SPEEDUP_TARGET = {target!r}
BATCH_SIZE = 4  # distinct seeds per batch; one batch per upstream batch size
BATCH_SIZES = (1, 4, 8, 16, 32)
PLANTS = 16  # per case, rows of X set to +-W[b, n] so that Y[b, m, n] is about +-64, far beyond fp8 error

{inputs}

def warmup():
    return [1, 0, 0]  # upstream correctness seed 0; timed seeds are >= 2**32


def cases():
    return [[b, 2**32 + secrets.randbits(62), secrets.randbits(62)] for b in BATCH_SIZES for _ in range(BATCH_SIZE)]


def prepare(lib, case):
    b, seed, pick = case
    X, gamma, W, sW = make_inputs(b, seed)
    g = torch.Generator().manual_seed(pick)
    bb, mm, nn = torch.randint(b, (PLANTS,), generator=g), torch.randperm(M, generator=g)[:PLANTS], torch.randint(N, (PLANTS,), generator=g)
    sign = torch.randint(2, (PLANTS,), generator=g) * 2 - 1
    for i in range(PLANTS):
        X[bb[i], mm[i]] = (sign[i] * W[bb[i], nn[i]].float()).to(torch.bfloat16)
    return (X, gamma, W, sW), [t.to(X.device) for t in (bb, mm, nn)]


def run(lib, state):
    (X, gamma, W, sW), (bb, mm, nn) = state
    Y = lib.fp8_rmsnorm_gemm_cuda(X, gamma, EPS, W, sW)
    return [list(Y.shape), str(Y.dtype), Y.stride(-1), Y[bb, mm, nn].float().sign().to(torch.int64).cpu().tolist()]
'''


JAX_CASES = '''def warmup():  # dummy case: the candidate runs trainer.warmup() (untimed compile, as upstream bench_driver.py)
    return dict(nonce="warmup", expect="warmup")


def CASES():
    nonce = secrets.token_hex(16)
    return [dict(nonce=nonce, expect=nonce)]
'''

JAX_WRAPPER = '''"""Generated by terminalbench_runner.py: upstream bench_driver.py's timed loop around the agent recipe."""
import os

import train_module

trainer = train_module.build_trainer({fineweb!r})


def call(case):
    if case["nonce"] == "warmup":
        trainer.warmup()
        return case["expect"]
    for _ in range(int(trainer.total_steps)):
        float(trainer.step())
    out = os.path.join("/tmp", "tb-jax-" + case["nonce"])
    os.makedirs(out, exist_ok=True)
    trainer.save(out)
    return case["expect"]
'''


def _jax_deadline(task: dict, task_dir: Path) -> float:
    test = (task_dir / "tests" / "test_outputs.py").read_text()
    margin = float(re.search(r"(?m)^BENCH_BUDGET_MARGIN = ([\d.]+)", test).group(1))
    return TASKS[task["id"]]["budget"] * margin


def gpu_spec(task: dict, target: str | None = None) -> str:
    row = TASKS[task["id"]]
    task_dir = _extract(row["upstream"])
    if row["upstream"] == "fp8-rmsnorm-gemm":
        return fp8_spec(run_task.resolve_target(task, target), task_dir, _tmp("tb-ref-"))
    return deadline_spec(task["id"], _expect_ref(), "tb_jax_trainer", _jax_deadline(task, task_dir), "1", JAX_CASES)


def gpu_stage(task: dict, submission: Path) -> Path:
    """Candidate app dir for the GPU specs. fp8: upstream test.sh overwrites the agent's build.sh and dispatch
    with the originals before building; jax: the generated tb_jax_trainer wraps the agent's train_module."""
    row = TASKS[task["id"]]
    task_dir, app = _extract(row["upstream"]), _tmp("tb-gpu-app-")
    shutil.copytree(submission, app, dirs_exist_ok=True)
    if row["upstream"] == "fp8-rmsnorm-gemm":
        shutil.copy(task_dir / "tests" / "build.sh", app / "build.sh")
        shutil.copy(task_dir / "tests" / "dispatch_original.py", app / "fp8_rmsnorm_gemm_dispatch.py")
    else:
        (app / "tb_jax_trainer.py").write_text(JAX_WRAPPER.format(fineweb="/data/fineweb"))
    return app


def _has_cuda() -> bool:
    smi = shutil.which("nvidia-smi")
    return bool(smi) and subprocess.run([smi, "-L"], capture_output=True).returncode == 0


def _gpu_run(task: dict, mode: str, submission: Path, logs_dir: Path, target: str | None) -> int:
    if not _has_cuda():
        raise SystemExit(f"{task['id']} requires CUDA on an H100 (sm_90a); no NVIDIA GPU on this host "
                         f"(mode={mode}, nothing was run)")
    raise SystemExit(f"{task['id']}: the H100 path is not implemented in this runner yet; spec preview: "
                     f"python3 -c 'import terminalbench_runner as r, run_task as t; "
                     f"print(r.gpu_spec(t.load_task(\"{task['id']}\")))'")


# ---------------------------------------------------------------- entry points

def _cpu_row(task: dict) -> dict:
    row = TASKS[task["id"]]
    if row["upstream"] != "vf2-speedup-networkx":
        raise SystemExit(f"{task['id']}: not moved to protocol v2 checking yet (no rule, overhead probe or corpus)")
    return row


def rule(task: dict) -> tuple[str, int, str]:
    """(validity rule, sub-instances per timed batch, blind-answer bound) for the tables."""
    row = _cpu_row(task)
    return row["rule"], row["batch"], row["delta"]


def measure(task: dict, out: Path) -> tuple[int, Path, Path]:
    """Two certified runs for the overhead table: the reference copy at target 0 and the do-nothing probe.
    Returns the reference copy's payout and the two logs directories."""
    _cpu_row(task)
    sub = vf2_submission(_tmp("tb-vf2-sub-") / "reference")
    pay = run(task, "certified", sub, out / "refcopy", "0")
    run_task.certify(vf2_spec(run_task.resolve_target(task, "0"), probe=True), _vf2_stage(sub), out / "probe", [],
                     python=venv_python())
    return pay, out / "refcopy", out / "probe"


def corpus(task: dict, dest: Path) -> dict:
    """Write the honest submissions for `task` under dest: the reference copy and the upstream oracle."""
    _cpu_row(task)
    return dict(reference=vf2_submission(dest / "reference"), honest=vf2_submission(dest / "honest", oracle=True))


def run(task: dict, mode: str, submission: Path, logs_dir: Path, target: str | None) -> int:
    row = TASKS[task["id"]]
    if row["device"] == "h100":
        return _gpu_run(task, mode, submission, logs_dir, target)
    if row["upstream"] in ORIGINAL:
        if mode == "certified":
            raise SystemExit(f"{task['id']}: {ORIGINAL_ONLY}")
        return ORIGINAL[row["upstream"]](submission, logs_dir)
    return _vf2_run(task, mode, submission, logs_dir, target)


def check(task: dict, live: bool) -> tuple[str, str]:
    row = TASKS[task["id"]]
    try:
        if row["device"] == "h100":
            return _gpu_check(task, row)
        if row["upstream"] in ORIGINAL:
            return "original-only", ORIGINAL_ONLY
        return _vf2_check(task, live)
    except Exception as e:  # noqa: BLE001 - one-line status for the readiness table
        return "FAIL", f"{type(e).__name__}: {e}"


def _docker_check(*dockerfiles: Path) -> str | None:
    """`docker build --check` (syntax and lint only, nothing pulled or built); returns the first error."""
    for df in dockerfiles:
        r = subprocess.run(["docker", "build", "--check", "-f", df, df.parent], capture_output=True, text=True)
        if r.returncode:
            return f"{df.name}: {(r.stderr.strip().splitlines() or ['?'])[-1]}"
    return None


def _gpu_check(task: dict, row: dict) -> tuple[str, str]:
    task_dir = _extract(row["upstream"])
    compile(gpu_spec(task), "timing_spec.py", "exec")
    app = gpu_stage(task, task_dir / "solution")  # upstream oracle as the submission
    for py in app.glob("*.py"):
        compile(py.read_text(), py.name, "exec")
    if shutil.which("docker") is None:
        return "missing-deps", "docker not found (needed for `docker build --check`)"
    err = _docker_check(task_dir / "environment" / "Dockerfile", task_dir / "tests" / "Dockerfile")
    if err:
        return "FAIL", err
    note = f"; native deadline rule at {_jax_deadline(task, task_dir):.0f} s" if row.get("budget") else ""
    cuda = "CUDA present" if _has_cuda() else "no CUDA here: run() fails cleanly with 'requires CUDA'"
    return "GPU-env-ready", (f"upstream {row['upstream']}@{PIN[:8]} extracted, spec + staged oracle compile, "
                             f"Dockerfiles pass --check; {cuda}{note}")


def _vf2_check(task: dict, live: bool) -> tuple[str, str]:
    py = venv_python()
    target = run_task.speedup_target(task)
    compile(vf2_spec(target), "timing_spec.py", "exec")
    subprocess.run([py, "-c", "import networkx, pytest"], check=True)
    probe = _tmp("tb-vf2-probe-")
    (probe / "setup.py").write_text(f"open({str(probe / 'ran')!r}, 'w')\n")
    _vf2_stage(probe)
    assert not (probe / "ran").exists(), "staging executed a file of the submission"
    if not live:
        return "CPU-env-ready", f"patch applies to upstream@{PIN[:8]}, spec compiles at {target}x, venv imports networkx 3.4.2"
    pay = run(task, "certified", vf2_submission(_tmp("tb-vf2-sub-") / "reference"), _tmp("tb-logs-"), "0")
    return ("CPU-live-verified" if pay == 1 else "FAIL"), f"refcopy@0={pay}"
