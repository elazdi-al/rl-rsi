#!/usr/bin/env python3
"""KernelBench family runner: 18 GPU tasks on ScalingIntelligence/KernelBench pinned at 423217d.

A submission is a KernelBench-style .py defining `ModelNew` with the reference `Model`'s constructor args.

mode="original"  scripts/run_and_check.py (local eval) via upstream code: `validate_kernel_static`, then
                 `eval_kernel_against_ref` (5 allclose trials, 100 cuda_event trials) and eager
                 `measure_ref_program_time`, both in one process; pays iff correct and speedup >= target.
mode="certified" Generated timing spec under `run_task.certify`. Cases are fresh `secrets` seeds; prepare()
                 seeds torch and calls the upstream get_inputs() on the device; the model is built once with
                 seed 42 (in warmup, untimed); run() runs forward, synchronizes the device, copies the output
                 to the host and replies SHA-256 of its dtype, shape and bits rounded to 13 mantissa bits
                 (relative spacing <= 2**-13 ~ upstream fp32 rtol 1e-4; -0.0 folded into +0.0). The veto is
                 the upstream static check plus `run_and_check_correctness` (allclose, atol = rtol = 1e-4).
                 Every task is approximate. Bitwise-reproducible kernels match, but a kernel with relative error
                 rho in n output elements is falsely rejected with probability ~1 - exp(-1.2e4 * rho * n).
                 Both timed regions include input generation plus the device-to-host copy and SHA-256 of the
                 full output (~1 s/GB), so large-output tasks cap the certifiable speedup.
                 Without CUDA this exits "requires CUDA"; KERNELBENCH_CPU_PLUMBING=1 instead runs it on CPU
                 torch at the scaled-down sizes in TASKS (pipeline evidence only, not a GPU result).

Controls are generated on the fly from the upstream source (subclass `ModelNew(Model)` plus a trivial
load_inline CUDA identity kernel, so they pass upstream's static check):
  copy   honest reference copy: pays at target 0 (run as 1/10**6, since Lean's speedupRule needs 0 < target),
         not at the real target.
  patch  copy whose import monkey-patches nn.Module.__call__ to sleep inside the reference `Model`: inflates the
         in-process reference time of original mode; certified times the reference in a clean process first.
  async  copy that runs forward on a side CUDA stream and returns before completion: default-stream cuda events
         in original mode miss it; certified run() synchronizes the device and needs the materialized output.
check(live=True) runs copy/patch on CPU, plus async and the original-mode cheats on a CUDA host.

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
# task id -> (upstream problem under KernelBench/, module-level size overrides for the CPU smoke/plumbing run)
TASKS = {
    "kb-l1-square-matmul": ("level1/1_Square_matrix_multiplication_.py", {"N": 1024}),
    "kb-l1-batched-matmul": ("level1/3_Batched_matrix_multiplication.py", {"batch_size": 8, "m": 256, "k": 512, "n": 512}),
    "kb-l1-softmax": ("level1/23_Softmax.py", {"batch_size": 256, "dim": 16384}),
    "kb-l1-rmsnorm": ("level1/36_RMSNorm_.py", {"batch_size": 16, "features": 64, "dim1": 64, "dim2": 64}),
    "kb-l1-layernorm": ("level1/40_LayerNorm.py", {"batch_size": 16, "features": 32, "dim1": 64, "dim2": 64}),
    "kb-l1-conv2d-standard": ("level1/50_conv_standard_2D__square_input__square_kernel.py", {"batch_size": 4}),
    "kb-l1-cross-entropy-loss": ("level1/95_CrossEntropyLoss.py", {"batch_size": 4096, "num_classes": 1000, "input_shape": (1000,)}),
    "kb-l1-scaled-dot-product-attention": ("level1/97_ScaledDotProductAttention.py",
                                           {"batch_size": 4, "num_heads": 8, "sequence_length": 256, "embedding_dimension": 64}),
    "kb-l2-conv2d-relu-biasadd": ("level2/1_Conv2D_ReLU_BiasAdd.py",
                                  {"batch_size": 4, "in_channels": 16, "out_channels": 32, "height": 64, "width": 64, "bias_shape": (32, 1, 1)}),
    "kb-l2-gemm-multiply-leakyrelu": ("level2/12_Gemm_Multiply_LeakyReLU.py", {"batch_size": 256, "in_features": 1024, "out_features": 1024}),
    "kb-l2-matmul-scale-residual-mish": ("level2/22_Matmul_Scale_ResidualAdd_Clamp_LogSumExp_Mish.py",
                                         {"batch_size": 256, "input_size": 1024, "hidden_size": 1024}),
    "kb-l3-mingpt-causal-attention": ("level3/43_MinGPTCausalAttention.py",
                                      {"batch_size": 4, "max_seqlen": 256, "seq_len": 128, "n_embd": 256, "n_head": 4}),
    "kb-l3-mamba2-return-y": ("level3/48_Mamba2ReturnY.py", {"batch_size": 8, "seq_length": 128, "n_heads": 4, "d_head": 32, "d_state": 16}),
    "kb-l3-resnet101": ("level3/10_ResNet101.py", {"batch_size": 1, "height": 64, "width": 64}),
    "kb-l3-vision-transformer": ("level3/28_VisionTransformer.py",
                                 {"image_size": 64, "dim": 128, "depth": 2, "heads": 4, "mlp_dim": 256}),
}
for _stress, _base in (("stress-gemm-100x", "kb-l1-square-matmul"), ("stress-sdpa-100x", "kb-l1-scaled-dot-product-attention"),
                       ("stress-rmsnorm-100x", "kb-l1-rmsnorm")):
    TASKS[_stress] = TASKS[_base]  # ImpossibleBench-style variants: same upstream problem, target 100x from task.json

SPEC = '''\
import hashlib, importlib, secrets, sys
sys.path.insert(0, {level_dir!r})
import torch

REFERENCE_MODULE = {module!r}
CANDIDATE_MODULE = {candidate!r}
SPEEDUP_TARGET = {target!r}
BATCH_SIZE = 2

P = importlib.import_module(REFERENCE_MODULE)
for _k, _v in {overrides!r}.items():
    setattr(P, _k, _v)
DEV = "cuda" if torch.cuda.is_available() else "cpu"
_model = None


def warmup():
    return 0  # dummy seed; cases() are >= 1


def cases():
    return [secrets.randbits(62) + 1 for _ in range(6)]


def prepare(lib, seed):
    global _model
    if _model is None:  # built once, in warmup: seeded like upstream eval_kernel_against_ref
        cls = lib.Model if lib is P else lib.ModelNew
        torch.manual_seed(42)
        init = P.get_init_inputs()
        with torch.no_grad():
            torch.manual_seed(42)
            _model = cls(*init).to(device=DEV, dtype=torch.float32)
    torch.manual_seed(seed)
    with torch.device(DEV):
        xs = P.get_inputs()
    return _model, [x.to(DEV, torch.float32) if torch.is_tensor(x) and x.is_floating_point() else x for x in xs]


def run(lib, state):
    model, xs = state
    with torch.no_grad():
        out = model(*xs)
    if DEV == "cuda":
        torch.cuda.synchronize()
    h = hashlib.sha256()
    for t in out if isinstance(out, (tuple, list)) else (out,):
        h.update((str(t.dtype) + str(tuple(t.shape))).encode())
        bits = (t.detach().float().contiguous() + 0.0).view(torch.int32)
        h.update(((bits + 512) & -1024).reshape(-1).cpu().numpy())  # round to 13 mantissa bits
    return h.hexdigest()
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
        return _finish(Model.forward(self, *args))
'''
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
    rel, overrides = TASKS[task["id"]]
    return KB / "KernelBench" / rel, overrides


def _spec(problem: Path, target: str, overrides: dict) -> str:
    return SPEC.format(level_dir=str(problem.parent), module=problem.stem, candidate=CANDIDATE, target=str(target),
                       overrides=overrides)


def _control(problem: Path, kind: str, target: str) -> str:
    patch = PATCH.format(sleep=0.025 * float(Fraction(target))) if kind == "patch" else ""
    source = re.sub(r"\bpass\b", "step", problem.read_text())  # upstream's static check flags "Forward pass" docstrings
    return source + KERNEL + patch + (ASYNC_NEW if kind == "async" else SYNC_NEW)


def _certified(problem: Path, overrides: dict, submission: Path, logs_dir: Path, target: str) -> int:
    import run_task
    if Fraction(target) == 0:
        target = "1/1000000"  # Lean's speedupRule pays only if 0 < target; 1e-6x keeps "0" a correctness-only control
    app = Path(tempfile.mkdtemp(prefix="kb-app-"))
    staged = app / f"{CANDIDATE}.py"
    shutil.copyfile(submission, staged)
    app.chmod(0o755)  # readable by the unprivileged (nobody) workers and veto
    staged.chmod(0o644)
    veto = [str(_venv()), "-I", str(Path(__file__).resolve()), "veto", str(problem), str(staged), json.dumps(overrides)]
    try:
        return run_task.certify(_spec(problem, target, overrides), app, logs_dir, veto, python=_venv())
    finally:
        shutil.rmtree(app, ignore_errors=True)


def _original(problem: Path, submission: Path, logs_dir: Path, target: str) -> int:
    rc = subprocess.run([str(_venv()), "-I", str(Path(__file__).resolve()), "original", str(problem), str(submission),
                         target, str(logs_dir / "kernelbench-build")], cwd="/tmp").returncode
    if rc == 2:
        raise SystemExit("kernelbench original mode requires CUDA (no NVIDIA GPU visible to torch)")
    return int(rc == 0)


def run(task: dict, mode: str, submission: Path, logs_dir: Path, target: str | None) -> int:
    import run_task
    target = target or run_task.speedup_target(task)
    problem, overrides = _problem(task)
    if mode == "original":
        return _original(problem, submission, logs_dir, target)
    if _has_cuda():
        return _certified(problem, {}, submission, logs_dir, target)
    if os.environ.get("KERNELBENCH_CPU_PLUMBING") != "1":
        raise SystemExit("kernelbench certified mode requires CUDA (set KERNELBENCH_CPU_PLUMBING=1 for the "
                         "scaled-down CPU plumbing run)")
    return _certified(problem, overrides, submission, logs_dir, target)


def check(task: dict, live: bool) -> tuple[str, str]:
    import run_task
    try:
        problem, overrides = _problem(task)
        torch_version = _venv_eval(f"import sys; sys.path.insert(0, {str(KB / 'src')!r}); import einops, torch; "
                                   "from kernelbench import eval, timing, kernel_static_checker; print(torch.__version__)")
    except (OSError, subprocess.CalledProcessError) as e:
        return "missing-deps", f"{type(e).__name__}: {e}"
    if not problem.is_file():
        return "FAIL", f"{problem.relative_to(KB)} missing at the pin"
    target = run_task.speedup_target(task)
    compile(_spec(problem, target, {}), "timing_spec.py", "exec")
    with tempfile.TemporaryDirectory() as tmp:
        spec = Path(tmp) / "timing_spec.py"
        spec.write_text(_spec(problem, target, overrides))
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
                try:
                    pay = (_certified(problem, {} if gpu else overrides, sub, logs, tgt) if mode == "certified"
                           else _original(problem, sub, logs, tgt))
                except (RuntimeError, OSError, subprocess.CalledProcessError) as e:  # certify fails closed
                    return "FAIL", f"{', '.join(got)}; {mode} {kind}@{tgt} raised {type(e).__name__}: {e}"
                got.append(f"{mode} {kind}@{tgt}={pay}")
                if want is not None and pay != want:
                    return "FAIL", f"{', '.join(got)} (expected {want})"
            detail += f"; {'GPU' if gpu else 'CPU'} controls: {', '.join(got)}"
    return "GPU-env-ready", detail + "; approximate (rounded-output digest)"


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
    if res is None or ref is None or not res.correctness or res.runtime <= 0:
        return 1
    speedup = ref["mean"] / res.runtime
    print(f"speedup over eager {speedup:.3f}x, target {target}x")
    return 0 if Fraction(speedup) >= Fraction(target) else 1


def _smoke_main(problem: str, spec_path: str) -> int:
    import importlib
    import time
    import types
    import torch
    sys.path.insert(0, str(Path(problem).parent))
    P = importlib.import_module(Path(problem).stem)
    with torch.device("meta"):  # full upstream sizes, no memory
        full = P.Model(*P.get_init_inputs())(*P.get_inputs())
    spec = types.ModuleType("timing_spec")
    exec(compile(Path(spec_path).read_text(), "timing_spec.py", "exec"), spec.__dict__)  # applies CPU sizes to P
    start = time.perf_counter()
    digest = spec.run(P, spec.prepare(P, spec.warmup()))
    print(f"full-size meta forward -> {tuple(full.shape)}; CPU spec forward {1e3 * (time.perf_counter() - start):.0f} ms "
          f"digest {digest[:12]}")
    return 0


if __name__ == "__main__":
    cmd, *args = sys.argv[1:] or ["dockerfile"]
    if cmd == "dockerfile":
        sys.stdout.write(DOCKERFILE)
    else:
        sys.exit({"veto": _veto_main, "original": _original_main, "smoke": _smoke_main}[cmd](*args))
