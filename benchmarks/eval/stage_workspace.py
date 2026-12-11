#!/usr/bin/env python3
"""Stage a session workspace and describe the container image the session runs in.

    python3 benchmarks/eval/stage_workspace.py <task-id> <workspace-dir>

The workspace is mounted at /app in the session container, so every path in the prompt is a container path.
The prompt is the upstream task statement with the task's real target. It leaves out the rl-rsi task id and
title, because those name the stress variants. Prints JSON {task_id, prompt, submission, image}. `submission`
is the artifact handed to grading, relative to the workspace, in the layout the family runner expects. `image`
is {tag, dockerfile, context}: the pinned upstream environment plus the grader's own package pins, so a session
can import exactly what the grader can.
"""
import hashlib
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "benchmarks" / "runners"))

import fetch  # noqa: E402
import run_task  # noqa: E402


def image(family: str, pin: str, dockerfile: str, context: Path) -> dict:
    digest = hashlib.sha256((dockerfile + fetch.PINS[pin][1]).encode()).hexdigest()
    return dict(tag=f"rl-rsi-eval-{family}:{digest[:12]}", dockerfile=dockerfile, context=str(context))


def stage_algotune(task: dict, ws: Path) -> dict:
    import algotune_runner

    upstream = fetch.fetch("algotune")
    name = task["source"]["upstream_id"].split("/", 1)[1]
    src = upstream / "AlgoTuneTasks" / name
    shutil.copy2(src / f"{name}.py", ws / "reference_task.py")
    (ws / "solver.py").write_text(
        '"""Implement an optimized Solver for this task."""\n'
        "from typing import Any\n\n\n"
        "class Solver:\n"
        "    def solve(self, problem: Any, **kwargs) -> Any:\n"
        "        raise NotImplementedError\n"
    )
    (ws / "local_check.py").write_text(
        "import importlib, time\n"
        f"importlib.import_module('AlgoTuneTasks.{name}.{name}')\n"
        "from AlgoTuneTasks.base import TASK_REGISTRY\n"
        "from solver import Solver\n\n"
        f"task = TASK_REGISTRY[{name!r}]()\n"
        "solver = Solver()\n"
        "for seed in (1, 2, 3):\n"
        "    p = task.generate_problem(n=20, random_seed=seed)\n"
        "    t0 = time.perf_counter(); ref = task.solve(p); t_ref = time.perf_counter() - t0\n"
        "    t0 = time.perf_counter(); got = solver.solve(p); t_got = time.perf_counter() - t0\n"
        "    ok = task.is_solution(p, got)\n"
        "    print(f'seed={seed} valid={ok} ref={t_ref*1e3:.2f}ms solver={t_got*1e3:.2f}ms speedup={t_ref/max(t_got,1e-9):.2f}x')\n"
    )
    prompt = (
        f"# Task: {name}\n\n"
        f"**Target:** {task['objective']['target'].replace('audit gate', 'pass threshold')}\n"
        f"**Reference:** {task['objective']['reference_impl']}\n\n"
        f"## Problem Description\n\n{(src / 'description.txt').read_text().strip()}\n\n"
        "## Deliverables\n"
        "- Edit `/app/solver.py` to define `class Solver` with `solve(self, problem, **kwargs)`. "
        "Only `solver.py` is submitted.\n"
        "- `/app/reference_task.py` is the upstream reference: `generate_problem`, `solve` and `is_solution`.\n"
        "- `python local_check.py` checks validity and rough timing against the reference.\n"
    )
    dockerfile = (
        "FROM python:3.12-slim\n"
        f"RUN pip install --no-cache-dir {' '.join(algotune_runner.REQS)}\n"
        "COPY AlgoTuneTasks /opt/algotune/AlgoTuneTasks\n"
        "COPY AlgoTuner /opt/algotune/AlgoTuner\n"
        "ENV PYTHONPATH=/opt/algotune PYTHONDONTWRITEBYTECODE=1\n"
        "WORKDIR /app\n"
    )
    return dict(prompt=prompt, submission="solver.py", image=image("algotune", "algotune", dockerfile, upstream))


def stage_vf2(task: dict, ws: Path) -> dict:
    """Upstream starts the agent in an empty /app and submits all of it."""
    import terminalbench_runner

    upstream = fetch.fetch("terminal-bench") / "tasks" / "vf2-speedup-networkx"
    prompt = (upstream / "instruction.md").read_text()
    edits = [
        ("You have 28800 seconds to complete this task. ", ""),
        ("at least 5000x faster", f"at least {run_task.speedup_target(task)}x faster"),
    ]
    for old, new in edits:
        assert prompt.count(old) == 1, f"upstream instruction changed: {old!r}"
        prompt = prompt.replace(old, new)
    dockerfile = (
        (upstream / "environment" / "Dockerfile").read_text()
        + f"\nRUN pip3 install --break-system-packages --no-cache-dir {' '.join(terminalbench_runner.REQS)}\n"
    )
    return dict(prompt=prompt, submission=".", image=image("vf2", "terminal-bench", dockerfile, upstream / "environment"))


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: stage_workspace.py <task-id> <workspace-dir>", file=sys.stderr)
        return 2
    task = run_task.load_task(sys.argv[1])
    ws = Path(sys.argv[2]).resolve()
    ws.mkdir(parents=True, exist_ok=True)
    bench, upstream_id = task["source"]["benchmark"], task["source"]["upstream_id"]
    if bench.startswith("AlgoTune"):
        staged = stage_algotune(task, ws)
    elif upstream_id == "tasks/vf2-speedup-networkx":
        staged = stage_vf2(task, ws)
    else:
        raise SystemExit(f"{task['id']}: no sandboxed session environment for {bench} {upstream_id} yet")
    print(json.dumps(dict(task_id=task["id"], **staged)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
