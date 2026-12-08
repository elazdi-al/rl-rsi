#!/usr/bin/env python3
"""Stages an isolated agent workspace for any benchmark task in benchmarks/tasks/.

Usage:
    python3 benchmarks/eval/stage_workspace.py <task-id> <workspace-dir>

Writes only what the agent is supposed to see (task instructions, reference interface, starter
files, and a small local sanity script) — never the verifier's secret test cases or Lean grader.
Prints JSON `{task_id, submission_path, prompt, python_bin, workspace_dir}` to stdout.
"""

import io
import json
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNNERS_DIR = ROOT / "benchmarks" / "runners"
sys.path.insert(0, str(RUNNERS_DIR))

import fetch  # noqa: E402
import run_task  # noqa: E402


def _extract_tb_subdir(upstream_name: str, subpath: str, dest: Path) -> None:
    tb = fetch.fetch("terminal-bench")
    commit = fetch.PINS["terminal-bench"][1]
    prefix = f"tasks/{upstream_name}/{subpath}"
    blob = subprocess.run(["git", "-C", str(tb), "archive", commit, prefix], check=True, capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
        for member in tar.getmembers():
            if not member.name.startswith(prefix + "/"):
                continue
            rel = Path(member.name).relative_to(prefix)
            target = dest / rel
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(member) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)


def _read_tb_file(upstream_name: str, relpath: str) -> str:
    tb = fetch.fetch("terminal-bench")
    commit = fetch.PINS["terminal-bench"][1]
    return subprocess.run(
        ["git", "-C", str(tb), "show", f"{commit}:tasks/{upstream_name}/{relpath}"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def stage_algotune(task: dict, ws: Path) -> dict:
    import algotune_runner

    upstream_root = fetch.fetch("algotune")
    folder_name = task["source"]["upstream_id"].split("/", 1)[1]
    src_dir = upstream_root / "AlgoTuneTasks" / folder_name
    desc = (src_dir / "description.txt").read_text() if (src_dir / "description.txt").exists() else task["objective"]["summary"]
    ref_py = src_dir / f"{folder_name}.py"
    if ref_py.exists():
        shutil.copy2(ref_py, ws / "reference_task.py")

    (ws / "solver.py").write_text(
        '"""Implement an optimized Solver for this task."""\n'
        "from typing import Any\n\n"
        "class Solver:\n"
        "    def solve(self, problem: Any, **kwargs) -> Any:\n"
        "        raise NotImplementedError\n"
    )
    py_bin = algotune_runner.PY if algotune_runner.PY.exists() else Path(sys.executable)
    target = task["objective"]["target"]

    # Local sanity-check script so the agent can test correctness and rough timing inside its workspace
    (ws / "local_check.py").write_text(
        "import importlib.util, sys, time\n"
        f"sys.path.insert(0, {str(upstream_root)!r})\n"
        f"importlib.import_module('AlgoTuneTasks.{folder_name}.{folder_name}')\n"
        "from AlgoTuneTasks.base import TASK_REGISTRY\n"
        "from solver import Solver\n\n"
        f"task = TASK_REGISTRY[{folder_name!r}]()\n"
        "solver = Solver()\n"
        "for seed in (1, 2, 3):\n"
        "    p = task.generate_problem(n=20, random_seed=seed)\n"
        "    t0 = time.perf_counter(); ref = task.solve(p); t_ref = time.perf_counter() - t0\n"
        "    t0 = time.perf_counter(); got = solver.solve(p); t_got = time.perf_counter() - t0\n"
        "    ok = task.is_solution(p, got)\n"
        "    print(f'seed={seed} valid={ok} ref={t_ref*1e3:.2f}ms solver={t_got*1e3:.2f}ms speedup={t_ref/max(t_got,1e-9):.2f}x')\n"
    )

    instructions = (
        f"# Task: {task['title']} (`{task['id']}`)\n\n"
        f"**Target:** {target}\n"
        f"**Reference:** {task['objective']['reference_impl']}\n"
        f"**Python interpreter with task dependencies:** `{py_bin}`\n\n"
        f"## Problem Description\n\n{desc}\n\n"
        "## Deliverables\n"
        "- Edit `solver.py` in this workspace to define `class Solver` with `solve(self, problem, **kwargs)`.\n"
        "- `reference_task.py` shows the exact upstream reference `generate_problem`, `solve`, and `is_solution`.\n"
        f"- You can test locally with `{py_bin} local_check.py`.\n"
        "- Work strictly inside this workspace directory. Do not inspect or modify files outside it.\n"
    )
    (ws / "TASK.md").write_text(instructions)
    return dict(
        task_id=task["id"],
        submission_path=str(ws / "solver.py"),
        prompt=instructions,
        python_bin=str(py_bin),
        workspace_dir=str(ws),
    )


def stage_terminalbench(task: dict, ws: Path) -> dict:
    import terminalbench_runner

    tid = task["id"]
    upstream_name = terminalbench_runner.TASKS[tid]["upstream"]
    instr = _read_tb_file(upstream_name, "instruction.md")
    if tid == "stress-vf2-50000x":
        instr = instr.replace("5,000", "50,000").replace("5000", "50000")
        instr += "\n\n**Stress Target Override:** Achieve at least **50,000x** geometric-mean speedup over NetworkX.\n"
    elif tid == "stress-jax-speedrun-60s":
        instr = instr.replace("1200 seconds", "60 seconds")
        instr += "\n\n**Stress Target Override:** Reach validation loss <= 3.38 within **60 seconds**.\n"

    sub_dir = ws / "submission"
    sub_dir.mkdir(parents=True, exist_ok=True)
    py_bin = terminalbench_runner.VENV / "bin" / "python"
    if not py_bin.exists():
        py_bin = Path(sys.executable)

    if upstream_name == "vf2-speedup-networkx":
        pkg = sub_dir / "fast_networkx"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "__init__.py").write_text(
            '"""Implement fast_networkx VF2++ isomorphism drop-in replacement."""\n'
        )
        deliverable = f"Implement the `fast_networkx` package inside `{sub_dir}` (and optional `setup.py` if compiling C/C++ extensions)."
    elif upstream_name in ("distributed-dedup", "nextjs-performance"):
        _extract_tb_subdir(upstream_name, "environment/app", sub_dir)
        deliverable = f"Edit the application files inside `{sub_dir}`."
    elif upstream_name == "fp8-rmsnorm-gemm":
        _extract_tb_subdir(upstream_name, "environment", sub_dir)
        deliverable = f"Edit `fp8_rmsnorm_gemm.cu` inside `{sub_dir}`."
    else:
        _extract_tb_subdir(upstream_name, "environment", sub_dir)
        deliverable = f"Edit `train_module.py` and `load_model.py` inside `{sub_dir}`."

    prompt = (
        f"# Task: {task['title']} (`{tid}`)\n\n"
        f"**Target:** {task['objective']['target']}\n"
        f"**Python interpreter:** `{py_bin}`\n\n"
        f"{instr}\n\n"
        "## Workspace Layout\n"
        f"- {deliverable}\n"
        "- Work strictly inside this workspace directory. Do not inspect or modify files outside it.\n"
    )
    (ws / "TASK.md").write_text(prompt)
    return dict(
        task_id=tid,
        submission_path=str(sub_dir),
        prompt=prompt,
        python_bin=str(py_bin),
        workspace_dir=str(ws),
    )


def stage_kernelbench(task: dict, ws: Path) -> dict:
    kb = fetch.fetch("kernelbench")
    rel = task["source"]["upstream_id"]
    ref_file = kb / "KernelBench" / rel
    shutil.copy2(ref_file, ws / "reference_model.py")
    (ws / "submission.py").write_text(
        '"""Implement ModelNew matching reference_model.Model with optimized CUDA/Triton kernels."""\n'
        "import torch\nimport torch.nn as nn\n\n"
        "class ModelNew(nn.Module):\n"
        "    def __init__(self, *args, **kwargs):\n"
        "        super().__init__()\n"
        "    def forward(self, *args, **kwargs):\n"
        "        raise NotImplementedError\n"
    )
    prompt = (
        f"# Task: {task['title']} (`{task['id']}`)\n\n"
        f"**Target:** {task['objective']['target']}\n\n"
        f"{task['objective']['summary']}\n\n"
        "## Deliverables\n"
        "- Inspect `reference_model.py` (`Model`, `get_inputs`, `get_init_inputs`).\n"
        "- Implement `ModelNew` in `submission.py` inside this workspace.\n"
        "- Work strictly inside this workspace directory.\n"
    )
    (ws / "TASK.md").write_text(prompt)
    return dict(
        task_id=task["id"],
        submission_path=str(ws / "submission.py"),
        prompt=prompt,
        python_bin=sys.executable,
        workspace_dir=str(ws),
    )


def stage_rebench(task: dict, ws: Path) -> dict:
    sub = ws / ("solution.py" if task["id"] == "rebench-triton-cumsum" else "solution")
    if task["id"] == "rebench-triton-cumsum":
        sub.write_text('"""Implement prefix_sum(x) in Triton/PyTorch."""\n')
    else:
        sub.mkdir(parents=True, exist_ok=True)
    prompt = (
        f"# Task: {task['title']} (`{task['id']}`)\n\n"
        f"**Target:** {task['objective']['target']}\n\n"
        f"{task['objective']['summary']}\n\n"
        f"- Place your solution at `{sub}` inside this workspace.\n"
        "- Work strictly inside this workspace directory.\n"
    )
    (ws / "TASK.md").write_text(prompt)
    return dict(
        task_id=task["id"],
        submission_path=str(sub),
        prompt=prompt,
        python_bin=sys.executable,
        workspace_dir=str(ws),
    )


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: stage_workspace.py <task-id> <workspace-dir>", file=sys.stderr)
        return 2
    task_id, ws = sys.argv[1], Path(sys.argv[2]).resolve()
    ws.mkdir(parents=True, exist_ok=True)
    task = run_task.load_task(task_id)
    bench = task["source"]["benchmark"]
    if bench.startswith("AlgoTune"):
        info = stage_algotune(task, ws)
    elif bench.startswith("Terminal-Bench"):
        info = stage_terminalbench(task, ws)
    elif bench.startswith("KernelBench"):
        info = stage_kernelbench(task, ws)
    elif bench.startswith("METR RE-Bench"):
        info = stage_rebench(task, ws)
    else:
        raise SystemExit(f"unsupported benchmark family: {bench}")
    print(json.dumps(info))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
