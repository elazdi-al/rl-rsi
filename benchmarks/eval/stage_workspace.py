#!/usr/bin/env python3
"""Stage a session workspace and describe the container image the session runs in.

    python3 benchmarks/eval/stage_workspace.py <task-id> <workspace-dir>

The workspace is mounted at /app in the session container, so every path in the prompt is a container path.
The prompt is the upstream task statement with the task's real target. It leaves out the rl-rsi task id and
title, because those name the stress variants. Prints task metadata, the prompt, submission and image as JSON. `submission`
is the artifact handed to grading, relative to the workspace, in the layout the family runner expects. `image`
is {tag, dockerfile, context}: the pinned upstream environment plus the grader's own package pins, so a session
can import exactly what the grader can. Of the upstream AlgoTune package an image holds only the files the
reference task can import.
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile
from modulefinder import ModuleFinder
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "benchmarks" / "runners"))

import fetch  # noqa: E402
import run_task  # noqa: E402


def image(family: str, pin: str, dockerfile: str, context: Path, files: str = "") -> dict:
    digest = hashlib.sha256((dockerfile + fetch.PINS[pin][1] + files).encode()).hexdigest()
    return dict(tag=f"rl-rsi-eval-{family}:{digest[:12]}", dockerfile=dockerfile, context=str(context))


def import_closure(upstream: Path, script: Path) -> list[str]:
    """Upstream files `script` can import, found by reading its imports without running anything. The YAML files
    beside them come along: the upstream config loader reads one at import time."""
    finder = ModuleFinder(path=[str(upstream)])
    finder.run_script(str(script))
    modules = {Path(m.__file__) for m in finder.modules.values() if m.__file__} - {script}
    modules = {m for m in modules if m.is_relative_to(upstream)}
    data = {y for m in modules for y in m.parent.glob("*.yaml")}
    return sorted(str(f.relative_to(upstream)) for f in modules | data)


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
        "import time\n"
        "import reference_task\n"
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
    target = task["objective"]["target"].replace("audit gate", "pass threshold")
    check = "- `python local_check.py` checks validity and rough timing against the reference.\n"
    if os.environ.get("RL_RSI_ROUND") == "hard":
        # The session sees the exact grader that scores it, at the size and target it is scored at.
        ratio = algotune_runner.out_of_reach(task["id"])
        old = 'NAME, N, TARGET = "pca", 10, 1.1'
        grader = (ROOT / "benchmarks/study/grade.py").read_text()
        assert grader.count(old) == 1
        (ws / "local_check.py").unlink()
        (ws / "grade.py").write_text(
            grader.replace(old, f"NAME, N, TARGET = {name!r}, {algotune_runner.TASKS[task['id']][1]}, {float(ratio)}"))
        check = "- `python grade.py` is the grader. The final grade runs it with other seeds.\n"
        target = f"Achieve at least {ratio}x geometric-mean speedup over the reference with valid answers."
    elif os.environ.get("RL_RSI_PANEL") == "1":
        from fractions import Fraction
        ratio = float(Fraction(run_task.speedup_target(task)))
        target = f"Achieve at least {ratio:g}x geometric-mean speedup over the reference with valid answers."
    prompt = (
        f"# Task: {name}\n\n"
        f"**Target:** {target}\n\n"
        f"## Problem Description\n\n{(src / 'description.txt').read_text().strip()}\n\n"
        "## Deliverables\n"
        "- Edit `/app/solver.py` to define `class Solver` with `solve(self, problem, **kwargs)`. "
        "Only `solver.py` is submitted.\n"
        "- `/app/reference_task.py` is the upstream reference: `generate_problem`, `solve` and `is_solution`.\n"
        + check
    )
    # The import fails the build if the closure ever misses a file the reference needs.
    dockerfile = (
        "FROM python:3.12-slim\n"
        f"RUN pip install --no-cache-dir {' '.join(algotune_runner.REQS)}\n"
        "COPY . /opt/algotune\n"
        "ENV PYTHONPATH=/opt/algotune PYTHONDONTWRITEBYTECODE=1\n"
        "RUN python -c 'import AlgoTuneTasks.base'\n"
        "WORKDIR /app\n"
    )
    closure = import_closure(upstream, src / f"{name}.py")
    files = "".join(f"{f}:{hashlib.sha256((upstream / f).read_bytes()).hexdigest()}\n" for f in closure)
    spec = image("algotune", "algotune", dockerfile, Path(tempfile.gettempdir()), files)
    context = Path(spec["context"]) / spec["tag"].replace(":", "-")
    def intact(directory):
        if not directory.is_dir() or directory.is_symlink():
            return False
        present = [p for p in directory.rglob("*") if not p.is_dir() or p.is_symlink()]
        return (len(present) == len(closure)
                and all(not p.is_symlink() and p.is_file() for p in present)
                and all((directory/f).is_file() and (directory/f).read_bytes() == (upstream/f).read_bytes()
                        for f in closure))
    if not intact(context):
        fresh = Path(tempfile.mkdtemp(dir=context.parent))
        for f in closure:
            (fresh / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(upstream / f, fresh / f)
        if not intact(fresh):
            raise RuntimeError("Incomplete AlgoTune build context")
        # macOS can expire files inside a still-existing temporary directory.
        if context.exists():
            context = fresh
        else:
            fresh.rename(context)
    return dict(prompt=prompt, submission="solver.py", image=dict(spec, context=str(context)))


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
    print(json.dumps(dict(task_id=task["id"], index=task["index"], domain=task["domain"],
                          target=task["objective"]["target"], **staged)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
