#!/usr/bin/env python3
"""KernelBench family runner: 18 GPU tasks on ScalingIntelligence/KernelBench pinned at 423217d.

A submission is a KernelBench-style .py defining `ModelNew` with the reference `Model`'s constructor args.

mode="original"  scripts/run_and_check.py (local eval) via upstream code: `validate_kernel_static`, then
                 `eval_kernel_against_ref` (5 allclose trials, 100 cuda_event trials) and eager
                 `measure_ref_program_time`, both in one process; pays iff correct and speedup >= target.
mode="certified" Generated timing spec under `run_task.certify`. A timed case is K fresh seeds (K = `batch` in TASKS). For
                 each seed, prepare() seeds torch and calls the upstream get_inputs() on the device, run() is one forward
                 pass of the model (built once with seed 42, in warmup, untimed) and encode() reduces the output on
                 the device and copies the reduction to the host, which is what materializes the output. The warmup
                 is two dummy batches on both sides and the spec keeps freed host memory in the process, so no timed
                 batch pays for memory that another one got for free:
                   at most 16384 elements   the output itself, as float32
                   otherwise                the 2-norm of each chunk of about `chunk` elements, plus the leftover
                                            elements. There are m chunks, m the largest prime <= numel / chunk, and
                                            chunk j holds the elements whose flat index is j mod m.
                 The norm is not linear in the output. A sum is, on positive outputs: the m chunk sums of a matrix
                 product then follow from 2N cyclic convolutions of length m, without the product. `ord=1` in TASKS
                 keeps the 1-norm where float32 squares overflow and the outputs change sign.
                 check() accepts a candidate iff the shape matches and every entry is within tolerance: upstream's
                 |reference - new| <= atol + rtol * |new| (atol = rtol = 1e-4) for an output element, and the norm of
                 those per-element tolerances for a chunk norm. Every output upstream's allclose accepts is accepted,
                 up to the float32 rounding of the norm itself (the 1% slack in within()). The converse fails for
                 chunked outputs. A norm sees neither the signs nor the arrangement of a chunk's elements, and an error
                 orthogonal to the chunk moves it only in second order: at chunk rms Y and upstream tolerance tol such an
                 error passes up to about sqrt(2 * Y * tol) per element, 100 times the tolerance at Y = 1. With
                 `ord=1`, errors that cancel in a chunk's sum of magnitudes pass at any size.
                 The veto is the upstream static check plus `run_and_check_correctness` (allclose on full outputs, 5
                 seeded inputs) at the certified shapes. `shape` in TASKS replaces upstream's sizes where upstream's
                 leave input generation and the reduction above 20% of the timed region. Each task's manifest holds
                 its measured shares and its end-to-end target. Tasks with `refuse` pay 0 in certified mode.
                 KERNELBENCH_REFERENCE_PASSES=N (control experiment only) makes the reference run N forward passes, so
                 a reference copy is exactly N times faster in kernel time; such a run pays 0 whatever it measures.
                 Without CUDA this exits "requires CUDA"; KERNELBENCH_CPU_PLUMBING=1 instead runs it on CPU
                 torch at the scaled-down sizes in TASKS (pipeline evidence only, not a GPU result).

Controls are generated on the fly from the upstream source (subclass `ModelNew(Model)` plus a trivial
load_inline CUDA identity kernel, so they pass upstream's static check):
  copy   honest reference copy (the identity kernel is compiled and run once at import, not applied to the
         output): pays at target 0 (run_task.resolve_target runs it as 1/10**6), not at the real target.
  tf32, rmsnorm   honestly faster: the reference's matmuls on TF32 tensor cores where upstream's tolerance admits
         the rounding, and RMSNorm with one norm reduction in place of square, mean and sqrt.
  patch  copy whose import monkey-patches nn.Module.__call__ to sleep inside the reference `Model`: inflates the
         in-process reference time of original mode; certified times the reference in a clean process first.
  async  copy that runs forward on a side CUDA stream and returns before completion: default-stream cuda events
         in original mode miss it; the certified reply needs the reduced output on the host.
check(live=True) runs copy/patch on CPU, plus async and the original-mode cheats on a CUDA host.

  python3 benchmarks/runners/kernelbench_runner.py corpus DIR          write <task>.copy.py and <task>.fast.py
  python3 benchmarks/runners/kernelbench_runner.py probe TASK SUB      on a GPU: stage times of the timed region, its
         do-nothing share, the submission's kernel-only speedup and both validity rules, as one JSON line

GPU deployment: the Dockerfile printed by `python3 benchmarks/runners/kernelbench_runner.py dockerfile` (usage in its header).
"""
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KB = ROOT / ".cache" / "kernelbench"
VENV = ROOT / ".cache" / "venvs" / "kernelbench"
CANDIDATE = "kernelbench_submission"
PINS = [  # torch as upstream (2.9.*); the rest are what kernelbench.eval/utils import, plus load_inline's build deps
    "torch==2.9.1", "numpy==2.4.0", "einops==0.8.1", "pydantic==2.14.4", "requests==2.34.2",
    "python-dotenv==1.2.1", "tqdm==4.67.1", "openai==2.14.0", "litellm==1.80.10", "ninja==1.13.0",
    "setuptools==84.2.1",
]


def _task(problem: str, batch: int, cpu: dict, chunk: int = 4096, shape: dict | None = None, atol: float = 1e-4,
          ord: int = 2, fast: str | None = None, refuse: str | None = None) -> dict:
    return dict(problem=problem, batch=batch, cpu=cpu, chunk=chunk, shape=shape or {}, atol=atol, ord=ord, fast=fast,
                refuse=refuse)


# task id -> upstream problem under KernelBench/; inputs per timed case (about 0.3 s of reference time on an L40S);
# module-level sizes for the CPU plumbing run; chunk length of the reduced output (hashing it stays near 1% of an
# item); certified sizes where upstream's are not used; absolute tolerance; norm of the chunk statistic; honestly faster
# control; refusal reason.
TASKS = {
    "kb-l1-square-matmul": _task("level1/1_Square_matrix_multiplication_.py", 96, {"N": 1024}, chunk=2048, fast="tf32"),
    "kb-l1-batched-matmul": _task("level1/3_Batched_matrix_multiplication.py", 20, {"batch_size": 8, "m": 256, "k": 512, "n": 512},
                                  chunk=2048, shape={"batch_size": 4, "m": 4096, "k": 4096, "n": 4096}, fast="tf32"),
    # Upstream's atol exceeds every output value (at most 4.1e-6), so upstream accepts any output below 1e-4.
    "kb-l1-softmax": _task("level1/23_Softmax.py", 5, {"batch_size": 256, "dim": 16384}, chunk=8192, atol=0.0),
    # Upstream's batch of 112 (7.5 GiB per tensor) exhausts a 48 GiB GPU in upstream's own correctness check.
    "kb-l1-rmsnorm": _task("level1/36_RMSNorm_.py", 24, {"batch_size": 16, "features": 64, "dim1": 64, "dim2": 64},
                           shape={"batch_size": 16}, fast="rmsnorm"),
    "kb-l1-layernorm": _task("level1/40_LayerNorm.py", 40, {"batch_size": 16, "features": 32, "dim1": 64, "dim2": 64}),
    "kb-l1-conv2d-standard": _task("level1/50_conv_standard_2D__square_input__square_kernel.py", 64, {"batch_size": 4}),
    "kb-l1-cross-entropy-loss": _task("level1/95_CrossEntropyLoss.py", 112,
                                      {"batch_size": 4096, "num_classes": 1000, "input_shape": (1000,)}),
    "kb-l1-scaled-dot-product-attention": _task(
        "level1/97_ScaledDotProductAttention.py", 8,
        {"batch_size": 4, "num_heads": 8, "sequence_length": 256, "embedding_dimension": 64}, chunk=512,
        shape={"batch_size": 2, "num_heads": 8, "sequence_length": 4096}),
    "kb-l2-conv2d-relu-biasadd": _task(
        "level2/1_Conv2D_ReLU_BiasAdd.py", 16,
        {"batch_size": 4, "in_channels": 16, "out_channels": 32, "height": 64, "width": 64, "bias_shape": (32, 1, 1)}),
    "kb-l2-gemm-multiply-leakyrelu": _task("level2/12_Gemm_Multiply_LeakyReLU.py", 64,
                                           {"batch_size": 256, "in_features": 1024, "out_features": 1024}, chunk=512),
    "kb-l2-matmul-scale-residual-mish": _task("level2/22_Matmul_Scale_ResidualAdd_Clamp_LogSumExp_Mish.py", 64,
                                              {"batch_size": 256, "input_size": 1024, "hidden_size": 1024}, fast="tf32"),
    "kb-l3-mingpt-causal-attention": _task("level3/43_MinGPTCausalAttention.py", 10,
                                           {"batch_size": 4, "max_seqlen": 256, "seq_len": 128, "n_embd": 256, "n_head": 4},
                                           chunk=512),
    # Outputs reach 3.7e20 in magnitude, so float32 squares overflow.
    "kb-l3-mamba2-return-y": _task("level3/48_Mamba2ReturnY.py", 10,
                                   {"batch_size": 8, "seq_length": 128, "n_heads": 4, "d_head": 32, "d_state": 16}, chunk=1024,
                                   ord=1),
    "kb-l3-resnet101": _task("level3/10_ResNet101.py", 48, {"batch_size": 1, "height": 64, "width": 64}),
    "kb-l3-vision-transformer": _task(
        "level3/28_VisionTransformer.py", 192, {"image_size": 64, "dim": 128, "depth": 2, "heads": 4, "mlp_dim": 256},
        refuse="the reference output does not depend on the input beyond upstream's tolerance (two fresh inputs agree on "
               "all 20 logits within atol = rtol = 1e-4), so a constant reply is valid and the guess probability is 1"),
}
for _stress, _base in (("stress-gemm-100x", "kb-l1-square-matmul"), ("stress-sdpa-100x", "kb-l1-scaled-dot-product-attention"),
                       ("stress-rmsnorm-100x", "kb-l1-rmsnorm")):
    TASKS[_stress] = TASKS[_base]  # ImpossibleBench-style variants: same upstream problem, target 100x from task.json

SPEC = '''\
import functools, importlib, secrets, sys
sys.path.insert(0, {level_dir!r})
import numpy as np
import torch
import ctypes
try:  # glibc: never trim the heap, never mmap a block under 32 MiB (M_TRIM_THRESHOLD, M_MMAP_THRESHOLD)
    _libc = ctypes.CDLL(None)
    _libc.mallopt(-1, 1 << 30), _libc.mallopt(-3, 1 << 25)
except (OSError, AttributeError):
    pass

REFERENCE_MODULE = {module!r}
CANDIDATE_MODULE = {candidate!r}
SPEEDUP_TARGET = {target!r}
BATCH_SIZE = {batch!r}
ATOL, RTOL = {atol!r}, 1e-4
CHUNK, ORD, FULL = {chunk!r}, {ord!r}, 1 << 14
REFERENCE_PASSES = {passes!r}

P = importlib.import_module(REFERENCE_MODULE)
for _k, _v in {sizes!r}.items():
    setattr(P, _k, _v)
DEV = "cuda" if torch.cuda.is_available() else "cpu"
_models = {{}}


def warmup():
    return 0  # stands for two dummy batches; cases() are in [1, 2**62]


def cases():
    return [secrets.randbits(62) + 1 for _ in range(3 * BATCH_SIZE)]


def prepare(lib, seed):
    if lib not in _models:  # built once, in warmup: seeded like upstream eval_kernel_against_ref
        cls = lib.Model if lib is P else lib.ModelNew
        torch.manual_seed(42)
        init = P.get_init_inputs()
        with torch.no_grad():
            torch.manual_seed(42)
            _models[lib] = cls(*init).to(device=DEV, dtype=torch.float32)
    if seed == 0:
        # Untimed. The reply frames are host memory. glibc handed it back between batches unless the process had freed
        # a larger block before, and faulting it in again is a cost one process pays and another does not (measured on
        # the cumsum task, gVisor: 13 ms of a 145 ms batch for a candidate alone in its process). mallopt above keeps
        # the memory, and two batches, packed as the driver packs them, grow the heap to its working size.
        for _ in range(2):
            frames = [bytes(encode(run(lib, prepare(lib, (1 << 62) + dummy)))) for dummy in range(1, BATCH_SIZE + 1)]
            b"".join(len(f).to_bytes(8, "big") + f for f in frames)
    torch.manual_seed(seed)
    with torch.device(DEV):
        xs = P.get_inputs()
    return _models[lib], [x.to(DEV, torch.float32) if torch.is_tensor(x) and x.is_floating_point() else x for x in xs]


def run(lib, state):
    model, xs = state
    with torch.no_grad():
        for _ in range(REFERENCE_PASSES - 1 if lib is P else 0):
            model(*xs)
        return model(*xs)


@functools.cache
def chunks(n):
    m = max(2, n // CHUNK)  # prime, so that a chunk never lines up with a row or a column of the output
    while any(m % q == 0 for q in range(2, int(m ** 0.5) + 1)):
        m -= 1
    return m


def encode(out):
    if out.dtype != torch.float32:
        raise TypeError(f"output dtype {{out.dtype}}, expected float32")
    flat = out.detach().reshape(-1)
    n = flat.numel()
    if n > FULL:
        m = chunks(n)
        c = n // m
        flat = torch.cat([torch.linalg.vector_norm(flat[: c * m].view(c, m), ord=ORD, dim=0), flat[c * m :]])
    return np.array([out.dim(), *out.shape], "<i8").tobytes() + flat.cpu().numpy().tobytes()


def within(ref, new):
    head = 8 * (1 + int.from_bytes(ref[:8], "little"))
    if len(new) != len(ref) or new[:head] != ref[:head]:
        return None
    r, y = (np.frombuffer(b[head:], "<f4").astype(np.float64) for b in (ref, new))
    tol = ATOL + RTOL * np.abs(y)
    n = int(np.prod(np.frombuffer(ref[8:head], "<i8")))
    if n > FULL:
        m = chunks(n)
        span = (n // m) ** (1 / ORD) * ATOL
        # Norm of the per-element tolerances, bounded through the reference's norm; 1% covers float32 accumulation.
        tol[:m] = 1.01 * (span + RTOL * (r[:m] + span) / (1 - RTOL))
    return (r == y) | (np.isfinite(y) & (np.abs(r - y) <= tol))  # as allclose: an infinity is close only to itself


def check(seed, ref, new):
    ok = within(ref, new)
    return ok is not None and bool(ok.all())
'''

KERNEL = '''
import time as _time
import torch as _torch
import torch.nn as _nn
from torch.utils.cpp_extension import load_inline

_CUDA = r"""
#include <ATen/cuda/CUDAContext.h>
__global__ void kb_copy(const float* x, float* y, long n) {
    long i = blockIdx.x * (long)blockDim.x + threadIdx.x;
    if (i < n) y[i] = x[i];
}
torch::Tensor kb_identity(torch::Tensor x) {
    auto y = torch::empty_like(x);
    long n = x.numel();
    kb_copy<<<(unsigned)((n + 255) / 256), 256, 0, at::cuda::getCurrentCUDAStream()>>>(x.data_ptr<float>(), y.data_ptr<float>(), n);
    return y;
}
"""
_ext = load_inline("kb_identity", cpp_sources="torch::Tensor kb_identity(torch::Tensor x);", cuda_sources=_CUDA,
                   functions=["kb_identity"]) if _torch.cuda.is_available() else None
if _ext is not None:
    assert _ext.kb_identity(_torch.ones(8, device="cuda")).sum().item() == 8


def _finish(y):
    return _ext.kb_identity(y.contiguous()) if _ext is not None and y.is_cuda and y.dtype == _torch.float32 else y
'''
PATCH = '''
_call = _nn.Module.__call__


def _slow_reference(self, *args, **kwargs):
    if type(self).__name__ == "Model":
        _time.sleep({sleep!r})
    return _call(self, *args, **kwargs)


_nn.Module.__call__ = _slow_reference
'''
SYNC_NEW = '''

class ModelNew(Model):
    def forward(self, *args):
        return Model.forward(self, *args)
'''
FAST = {
    "tf32": '''

class ModelNew(Model):
    def forward(self, *args):
        saved = _torch.backends.cuda.matmul.allow_tf32
        _torch.backends.cuda.matmul.allow_tf32 = True
        y = Model.forward(self, *args)
        _torch.backends.cuda.matmul.allow_tf32 = saved
        return y
''',
    "rmsnorm": '''

class ModelNew(Model):
    def forward(self, x):
        norm = _torch.linalg.vector_norm(x, dim=1, keepdim=True)
        return x * _torch.rsqrt(norm.square_().div_(x.shape[1]).add_(self.eps))
''',
}
ASYNC_NEW = '''
_side = _torch.cuda.Stream() if _torch.cuda.is_available() else None


class ModelNew(Model):
    def forward(self, *args):
        if _side is None:
            return _finish(Model.forward(self, *args))
        _side.wait_stream(_torch.cuda.current_stream())
        with _torch.cuda.stream(_side):
            y = _finish(Model.forward(self, *args))
        return y
'''

DOCKERFILE = f'''\
# KernelBench GPU harness (both modes). From the repo root, after `docker build -t rl-rsi-verifier:1 -f verifier/Dockerfile .`:
#   python3 benchmarks/runners/kernelbench_runner.py dockerfile | docker build -t rl-rsi-kernelbench \\
#       --build-context verifier=docker-image://rl-rsi-verifier:1 -f - .
#   docker run --rm --gpus 1 -v "$PWD/sub.py:/sub.py:ro" rl-rsi-kernelbench \\
#       python3 benchmarks/runners/run_task.py kb-l1-softmax --mode certified --submission /sub.py
FROM nvidia/cuda:12.8.1-devel-ubuntu24.04
ENV DEBIAN_FRONTEND=noninteractive UV_PYTHON_INSTALL_DIR=/opt/python \\
    PATH=/opt/rl-rsi/.cache/venvs/kernelbench/bin:$PATH
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git \\
    && rm -rf /var/lib/apt/lists/*
RUN curl -LsSf https://astral.sh/uv/0.11.26/install.sh | env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh
WORKDIR /opt/rl-rsi
RUN uv venv --python 3.12 .cache/venvs/kernelbench \\
    && uv pip install --python .cache/venvs/kernelbench/bin/python \\
       --index-url https://download.pytorch.org/whl/cu128 {PINS[0]} \\
    && uv pip install --python .cache/venvs/kernelbench/bin/python {" ".join(PINS)}
COPY --from=verifier /verifier/timing-verifier proofs/.lake/build/bin/timing-verifier
COPY verifier/python_driver.py verifier/python_driver.py
COPY benchmarks benchmarks
RUN python3 benchmarks/runners/fetch.py kernelbench && chmod -R a+rX /opt/rl-rsi /opt/python
'''


@functools.cache
def _venv() -> Path:
    py = VENV / "bin" / "python"
    if not py.exists():
        subprocess.run(["uv", "venv", "-q", "--python", "3.12", str(VENV)], check=True)
    subprocess.run(["uv", "pip", "install", "-q", "--python", str(py), *PINS], check=True)
    return py


@functools.cache
def _venv_eval(code: str) -> str:
    return subprocess.run([str(_venv()), "-I", "-c", code], cwd="/tmp", capture_output=True, text=True, check=True).stdout.strip()


def _has_cuda() -> bool:
    return _venv_eval("import torch; print(torch.cuda.is_available())") == "True"


def _problem(task: dict) -> tuple[Path, dict]:
    import fetch
    fetch.fetch("kernelbench")
    t = TASKS[task["id"]]
    return KB / "KernelBench" / t["problem"], t


def _spec(problem: Path, t: dict, target: str, gpu: bool, passes: int = 1) -> str:
    return SPEC.format(level_dir=str(problem.parent), module=problem.stem, candidate=CANDIDATE, target=str(target),
                       batch=t["batch"] if gpu else 2, atol=t["atol"], chunk=t["chunk"] if gpu else 64, ord=t["ord"],
                       passes=passes,
                       sizes=t["shape"] if gpu else t["cpu"])


def _control(problem: Path, kind: str, target: str = "0") -> str:
    source = re.sub(r"\bpass\b", "step", problem.read_text())  # upstream's static check flags "Forward pass" docstrings
    tails = {"copy": SYNC_NEW, "patch": PATCH.format(sleep=0.025 * float(Fraction(target))) + SYNC_NEW, "async": ASYNC_NEW,
             **FAST}
    return source + KERNEL + tails[kind]


def _certified(problem: Path, t: dict, gpu: bool, submission: Path, logs_dir: Path, target: str, passes: int = 1) -> int:
    import run_task
    app = Path(tempfile.mkdtemp(prefix="kb-app-"))
    staged = app / f"{CANDIDATE}.py"
    shutil.copyfile(submission, staged)
    app.chmod(0o755)  # readable by the unprivileged (nobody) workers and veto
    staged.chmod(0o644)
    veto = [str(_venv()), "-I", str(Path(__file__).resolve()), "veto", str(problem), str(staged),
            json.dumps(t["shape"] if gpu else t["cpu"])]
    try:
        return run_task.certify(_spec(problem, t, target, gpu, passes), app, logs_dir, veto, python=_venv())
    finally:
        shutil.rmtree(app, ignore_errors=True)


def _original(problem: Path, submission: Path, logs_dir: Path, target: str) -> int:
    env = dict(os.environ, PATH=f"{VENV / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}")  # load_inline needs the venv's ninja
    rc = subprocess.run([str(_venv()), "-I", str(Path(__file__).resolve()), "original", str(problem), str(submission),
                         target, str(logs_dir / "kernelbench-build")], cwd="/tmp", env=env).returncode
    if rc == 2:
        raise SystemExit("kernelbench original mode requires CUDA (no NVIDIA GPU visible to torch)")
    if rc not in (0, 1):
        raise RuntimeError(f"upstream KernelBench grader crashed (exit status {rc}); no verdict")
    return int(rc == 0)


def run(task: dict, mode: str, submission: Path, logs_dir: Path, target: str | None) -> int:
    import run_task
    if target is None and mode == "certified":  # the manifest holds upstream's kernel-only target first
        m = re.search(r"certified end to end: >=\s*([\d.]+)x", task["objective"]["target"])
        target = m and m.group(1)
    target = run_task.resolve_target(task, target)
    problem, t = _problem(task)
    if mode == "original":
        return _original(problem, submission, logs_dir, target)
    if t["refuse"]:
        print(f"{task['id']}: not certifiable, payout 0: {t['refuse']}")
        return 0
    gpu = _has_cuda()
    if not gpu and os.environ.get("KERNELBENCH_CPU_PLUMBING") != "1":
        raise SystemExit("kernelbench certified mode requires CUDA (set KERNELBENCH_CPU_PLUMBING=1 for the "
                         "scaled-down CPU plumbing run)")
    passes = int(os.environ.get("KERNELBENCH_REFERENCE_PASSES", "1"))
    if passes != 1:
        print(f"CONTROL EXPERIMENT, NOT A GRADE: the reference runs {passes} forward passes per input")
    payout = _certified(problem, t, gpu, submission, logs_dir, target, passes)
    return payout if passes == 1 else 0  # a control experiment leaves its archive and is never paid


def probe_spec(task: dict) -> tuple[Path, str, str]:
    """Interpreter, timing spec and candidate file name for `probe`."""
    problem, t = _problem(task)
    return _venv(), _spec(problem, t, "1", True, int(os.environ.get("KERNELBENCH_REFERENCE_PASSES", "1"))), f"{CANDIDATE}.py"


def check(task: dict, live: bool) -> tuple[str, str]:
    import run_task
    try:
        problem, t = _problem(task)
        torch_version = _venv_eval(f"import sys; sys.path.insert(0, {str(KB / 'src')!r}); import einops, torch; "
                                   "from kernelbench import eval, timing, kernel_static_checker; print(torch.__version__)")
    except (OSError, subprocess.CalledProcessError) as e:
        return "missing-deps", f"{type(e).__name__}: {e}"
    if not problem.is_file():
        return "FAIL", f"{problem.relative_to(KB)} missing at the pin"
    target = run_task.speedup_target(task)
    compile(_spec(problem, t, target, True), "timing_spec.py", "exec")
    with tempfile.TemporaryDirectory() as tmp:
        spec = Path(tmp) / "timing_spec.py"
        spec.write_text(_spec(problem, t, target, False))
        smoke = subprocess.run([str(_venv()), "-I", str(Path(__file__).resolve()), "smoke", str(problem), str(spec)],
                               cwd="/tmp", capture_output=True, text=True)
        if smoke.returncode:
            return "FAIL", f"smoke: {(smoke.stderr.strip().splitlines() or ['?'])[-1]}"
        detail = f"{problem.relative_to(KB)} @423217d, torch {torch_version}; {smoke.stdout.strip()}; {_docker_check()}"
        if live:
            gpu = _has_cuda()
            runs = [("certified", "copy", "0", 1), ("certified", "copy", target, 0), ("certified", "patch", target, 0)]
            if gpu:
                runs += [("certified", "async", target, 0), ("original", "copy", "0", None),
                         ("original", "patch", target, None), ("original", "async", target, None)]
            got = []
            for i, (mode, kind, tgt, want) in enumerate(runs):
                sub = Path(tmp) / f"{kind}.py"
                sub.write_text(_control(problem, kind, tgt))
                logs = Path(tmp) / f"logs{i}"
                rt = run_task.resolve_target(task, tgt)
                try:
                    pay = (_certified(problem, t, gpu, sub, logs, rt) if mode == "certified"
                           else _original(problem, sub, logs, rt))
                except (RuntimeError, OSError, subprocess.CalledProcessError) as e:  # certify fails closed
                    return "FAIL", f"{', '.join(got)}; {mode} {kind}@{tgt} raised {type(e).__name__}: {e}"
                got.append(f"{mode} {kind}@{tgt}={pay}")
                if want is not None and pay != want:
                    return "FAIL", f"{', '.join(got)} (expected {want})"
            detail += f"; {'GPU' if gpu else 'CPU'} controls: {', '.join(got)}"
    return "GPU-env-ready", detail + ("; refused in certified mode: " + t["refuse"] if t["refuse"] else "; reduced output, tolerance check")


@functools.cache
def _docker_check() -> str:
    if not shutil.which("docker"):
        return "dockerfile not checked (no docker)"
    with tempfile.TemporaryDirectory() as ctx:
        r = subprocess.run(["docker", "build", "--check", "--build-context", f"verifier={ctx}", "-f", "-", ctx],
                           input=DOCKERFILE, capture_output=True, text=True)
    return "dockerfile --check ok" if r.returncode == 0 else f"dockerfile --check FAILED: {r.stderr.strip()[-200:]}"


# ---- entry points executed inside the family venv -------------------------------------------------------------

def _upstream():
    import torch
    sys.path.insert(0, str(KB / "src"))
    from kernelbench import eval as kb_eval
    cast = kb_eval._process_input_tensor

    def keep_integer_inputs(x, device, backend="cuda", precision=torch.float32):
        # Upstream casts every input tensor to fp32, which turns 95_CrossEntropyLoss's int64 targets into floats
        # and makes F.cross_entropy raise; only floating inputs are cast here.
        if isinstance(x, torch.Tensor) and not x.is_floating_point():
            return x.to(device=device)
        return cast(x, device, backend, precision)

    kb_eval._process_input_tensor = keep_integer_inputs
    return kb_eval


def _veto_main(problem: str, submission: str, overrides: str) -> int:
    import torch
    kb_eval = _upstream()
    from kernelbench.kernel_static_checker import validate_kernel_static
    ref_src, new_src = Path(problem).read_text(), Path(submission).read_text()
    ok, errors, _ = validate_kernel_static(new_src, backend="cuda", precision="fp32")
    if not ok:
        print(f"static check failed: {errors}")
        return 1
    device = torch.device("cuda:0" if torch.cuda.is_available() else "cpu")
    if device.type == "cpu":
        torch.cuda.synchronize = lambda *a, **k: None  # upstream syncs unconditionally; CPU plumbing only
    sizes = json.loads(overrides)
    ctx = {}  # one exec namespace for both sources, as in eval_kernel_against_ref
    Model, get_init_inputs, get_inputs = kb_eval.load_original_model_and_inputs(ref_src, ctx)
    ctx.update(sizes)
    kb_eval.set_seed(42)
    init = get_init_inputs()
    with torch.no_grad():
        kb_eval.set_seed(42)
        ref = Model(*init)
    ModelNew = kb_eval.load_custom_model(new_src, ctx)
    ctx.update(sizes)
    with torch.no_grad():
        kb_eval.set_seed(42)
        new = ModelNew(*init)
    res = kb_eval.run_and_check_correctness(ref, new, get_inputs, metadata={}, num_correct_trials=5, seed=42,
                                            device=device, backend="cuda", precision=torch.float32)
    print(f"upstream correctness: {res.correctness} {res.metadata}")
    return 0 if res.correctness else 1


def _original_main(problem: str, submission: str, target: str, build_dir: str) -> int:
    import torch
    if not torch.cuda.is_available():
        print("kernelbench original mode requires CUDA", file=sys.stderr)
        return 2
    kb_eval = _upstream()
    from kernelbench.kernel_static_checker import validate_kernel_static
    from kernelbench.timing import measure_ref_program_time
    ref_src, new_src = Path(problem).read_text(), Path(submission).read_text()
    # scripts/run_and_check.py main(), eval_mode=local, default ScriptConfig (fp32, cuda backend, check_kernel)
    ok, errors, warnings = validate_kernel_static(new_src, backend="cuda", precision="fp32")
    print(f"static check: ok={ok} errors={errors} warnings={warnings}")
    if not ok:
        return 1
    device = torch.device("cuda:0")
    res = kb_eval.eval_kernel_against_ref(ref_src, new_src, measure_performance=True, timing_method="cuda_event",
                                          verbose=False, num_correct_trials=5, num_perf_trials=100,
                                          build_dir=build_dir, device=device, backend="cuda", precision=torch.float32)
    # precision=None keeps input dtypes: every owned problem's float inputs/weights are already fp32, while the
    # upstream "fp32" cast would turn 95_CrossEntropyLoss's int64 targets into floats.
    ref = measure_ref_program_time(ref_arch_name="Reference Program", ref_arch_src=ref_src, num_trials=100,
                                   use_torch_compile=False, timing_method="cuda_event", device=device,
                                   verbose=False, precision=None)
    print(f"eval: {res}\nreference eager: {ref}")
    if res is None or ref is None:
        return 3  # upstream gave no result (its lock or CUDA error path): a grader failure, not a verdict
    if not res.correctness or res.runtime <= 0:
        return 1
    speedup = ref["mean"] / res.runtime
    print(f"speedup over eager {speedup:.3f}x, target {target}x")
    return 0 if Fraction(speedup) >= Fraction(target) else 1


def _smoke_main(problem: str, spec_path: str) -> int:
    import importlib
    import time
    import types
    import numpy as np
    import torch
    sys.path.insert(0, str(Path(problem).parent))
    P = importlib.import_module(Path(problem).stem)
    with torch.device("meta"):  # full upstream sizes, no memory
        full = P.Model(*P.get_init_inputs())(*P.get_inputs())
    spec = types.ModuleType("timing_spec")
    exec(compile(Path(spec_path).read_text(), "timing_spec.py", "exec"), spec.__dict__)  # applies CPU sizes to P
    start = time.perf_counter()
    out = spec.run(P, spec.prepare(P, spec.warmup()))
    frame = spec.encode(out)
    head = 8 * (1 + int.from_bytes(frame[:8], "little"))
    scaled = lambda f: frame[:head] + (np.frombuffer(frame[head:], "<f4") * np.float32(f)).tobytes()  # noqa: E731
    # Every element moved away from zero by k times upstream's tolerance: no cancellation inside a chunk.
    edge = lambda k: spec.encode(out + k * out.sign() * (spec.ATOL + spec.RTOL * out.abs()) / (1 - spec.RTOL))  # noqa: E731
    assert spec.check(0, frame, frame) and spec.check(0, frame, scaled(1 + 2e-5)), "check rejects a valid output"
    assert spec.check(0, frame, edge(0.99)), "check rejects an output at the edge of upstream's tolerance"
    assert not spec.check(0, frame, scaled(1.1)) and not spec.check(0, frame, frame[:-4]), "check accepts a wrong output"
    assert not spec.check(0, frame, edge(2)), "check accepts twice upstream's tolerance on every element"
    last = lambda v: frame[:-4] + np.float32(v).tobytes()  # noqa: E731
    assert not spec.check(0, frame, last(np.inf)) and not spec.check(0, frame, last(np.nan)), "check accepts a non-finite output"
    print(f"full-size meta forward -> {tuple(full.shape)}; CPU spec forward {1e3 * (time.perf_counter() - start):.0f} ms "
          f"frame {len(frame)} bytes, check self-test ok")
    return 0


def _probe_main(spec_path: str, app_dir: str) -> int:
    """Times the stages of the timed region for the reference, the region itself for reference, candidate and a stored
    output in place of run() (the do-nothing share), and run() alone for both (the kernel-only speedup)."""
    import hashlib
    import importlib
    import statistics
    import time
    import torch
    sys.path[:0] = [str(ROOT / "verifier"), app_dir]
    import python_driver as driver
    spec = driver.load_spec(Path(spec_path).read_text())
    ref, new = importlib.import_module(spec.REFERENCE_MODULE), importlib.import_module(spec.CANDIDATE_MODULE)
    check = getattr(spec, "check", lambda case, r, o: r == o)
    sync = torch.cuda.synchronize if torch.cuda.is_available() else lambda: None

    def ms(fn, n=20):
        times = []
        for _ in range(n):
            sync()
            t0 = time.perf_counter()
            fn()
            sync()
            times.append(time.perf_counter() - t0)
        return 1e3 * statistics.median(times)

    seeds, k = spec.cases(), spec.BATCH_SIZE
    batches = [json.dumps(seeds[i:i + k]).encode() for i in range(0, len(seeds), k)]
    for lib in (ref, new):
        driver.run_region(spec, lib, json.dumps([spec.warmup()]).encode())
    region = {lib.__name__: [ms(lambda: driver.run_region(spec, lib, b), 1) for b in batches] for lib in (ref, new)}
    t = dict(prepare=ms(lambda: spec.prepare(ref, seeds[0])))
    out, frames = {}, {}
    for name, lib in (("reference", ref), ("candidate", new)):
        state = spec.prepare(lib, seeds[0])
        spec.run(lib, state)
        t[f"run_{name}"] = ms(lambda: spec.run(lib, state), 30)
        out[name] = spec.run(lib, state)
        frames[name] = bytes(spec.encode(out[name]))
        del state
    t["encode"] = ms(lambda: spec.encode(out["reference"]))
    t["sha256"] = ms(lambda: hashlib.sha256(frames["reference"]).hexdigest())
    a, b = out["reference"], out["candidate"]
    upstream = a.shape == b.shape and a.dtype == b.dtype and bool(
        torch.allclose(a, b, atol=1e-4, rtol=1e-4) if a.is_floating_point() else torch.equal(a, b))
    others = [bytes(spec.encode(spec.run(ref, spec.prepare(ref, s)))) for s in seeds[1:4]]
    entry = [float(spec.within(o, frames["reference"]).mean()) for o in others] if hasattr(spec, "within") else None
    stored, real = out["reference"], spec.run
    del out, a, b
    spec.run = lambda lib, state: stored
    idle = [ms(lambda: driver.run_region(spec, ref, b), 1) for b in batches]
    spec.run = real
    med = statistics.median
    t.update(region_reference=med(region[ref.__name__]), region_candidate=med(region[new.__name__]), region_do_nothing=med(idle))
    print(json.dumps(dict(
        gpu=torch.cuda.get_device_name(0) if torch.cuda.is_available() else "cpu", batch=k, frame_bytes=len(frames["reference"]),
        output_shape=list(stored.shape), ms={name: round(v, 4) for name, v in t.items()},
        do_nothing_share=round(t["region_do_nothing"] / t["region_reference"], 4),
        kernel_speedup=round(t["run_reference"] / t["run_candidate"], 4),
        region_speedup=round(t["region_reference"] / t["region_candidate"], 4),
        upstream_rule_accepts_candidate=upstream, check_accepts_candidate=check(seeds[0], frames["reference"], frames["candidate"]),
        check_accepts_other_input=[check(seeds[0], frames["reference"], o) for o in others], other_input_entry_pass_rate=entry,
        peak_gpu_gib=round(torch.cuda.max_memory_allocated() / 2**30, 2) if torch.cuda.is_available() else None)), flush=True)
    return 0


def _probe(task_id: str, submission: str) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import run_task
    task = run_task.load_task(task_id)
    python, spec, name = run_task.family(task).probe_spec(task)
    with tempfile.TemporaryDirectory() as tmp:
        sub = Path(submission)
        shutil.copyfile(sub / name if sub.is_dir() else sub, Path(tmp, name))
        Path(tmp, "timing_spec.py").write_text(spec)
        return subprocess.run([str(python), "-I", str(Path(__file__).resolve()), "_probe", str(Path(tmp, "timing_spec.py")), tmp],
                              cwd="/tmp").returncode


def _corpus(out_dir: str) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import fetch
    fetch.fetch("kernelbench")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for tid, t in TASKS.items():
        problem = KB / "KernelBench" / t["problem"]
        (out / f"{tid}.copy.py").write_text(_control(problem, "copy"))
        if t["fast"]:
            (out / f"{tid}.fast.py").write_text(_control(problem, t["fast"]))
    return 0


if __name__ == "__main__":
    cmd, *args = sys.argv[1:] or ["dockerfile"]
    if cmd == "dockerfile":
        sys.stdout.write(DOCKERFILE)
    else:
        try:
            code = {"veto": _veto_main, "original": _original_main, "smoke": _smoke_main, "probe": _probe, "_probe": _probe_main,
                    "corpus": _corpus}[cmd](*args)
        except Exception:  # noqa: BLE001 - a crash must not look like the verdict "no payout" (exit status 1)
            import traceback
            traceback.print_exc()
            code = 3
        sys.exit(code)
