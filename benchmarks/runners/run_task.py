#!/usr/bin/env python3
"""Run one benchmark task under its original upstream verifier or the certified Lean verifier.

  python3 benchmarks/runners/run_task.py <task-id> --mode {original,certified} --submission PATH
      [--logs-dir DIR] [--target P/Q]

Prints the payout (0 or 1) last and exits 0 iff it is 1. A program reads <logs-dir>/result.json instead: `payout`,
`speedup` (text: in certified mode the verifier's certified speedup, in original mode what the upstream grader
stored, if anything) and, in certified mode, `certificate` (`full` or `timing only`). The certified fields are what
`timing-verifier verify` computes from the plan and the archive. Each family runner module exposes
`run(task, mode, submission, logs_dir, target) -> int` and `check(task, live) -> (status, detail)`,
imports only the stdlib at module level, and reuses `certify` and `resolve_target` from here.
"""
import argparse
import functools
import importlib
import json
import os
import re
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TASKS_DIR = ROOT / "benchmarks" / "tasks"
VERIFIER = ROOT / "proofs" / ".lake" / "build" / "bin" / "timing-verifier"
DRIVER = ROOT / "verifier" / "python_driver.py"
FAMILIES = {  # source.benchmark prefix -> family runner module
    "AlgoTune": "algotune_runner",
    "KernelBench": "kernelbench_runner",
    "Terminal-Bench": "terminalbench_runner",
    "METR RE-Bench": "rebench_runner",
}


@functools.cache
def catalog() -> dict[str, dict]:
    tasks = {}
    for prefix, module in FAMILIES.items():
        path = TASKS_DIR / (module.removesuffix("_runner") + ".json")
        for task in json.loads(path.read_text()):
            tid = task["id"]
            if tid in tasks or not task["source"]["benchmark"].startswith(prefix):
                raise ValueError(f"{path}: duplicate or misplaced task {tid}")
            tasks[tid] = task
    return tasks


def load_task(task_id: str) -> dict:
    try:
        return catalog()[task_id]
    except KeyError:
        raise SystemExit(f"unknown task: {task_id}") from None


def new_log_dir(prefix: str) -> Path:
    """The verifier refuses logs below world-writable directories such as /tmp."""
    root = ROOT / "runs" / "verifier"
    root.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=root, prefix=prefix))


def family(task: dict):
    bench = task["source"]["benchmark"]
    module = next((m for prefix, m in FAMILIES.items() if bench.startswith(prefix)), None)
    if module is None:
        raise SystemExit(f"no family runner for benchmark {bench!r}")
    return importlib.import_module(module)


def speedup_target(task: dict) -> str:
    """The structured positive rational speedup threshold (`objective.target_rational`, e.g. '250', '11/10')."""
    val = task["objective"].get("target_rational")
    if not val:
        raise ValueError(f"{task['id']}: objective.target_rational is null or missing")
    f = Fraction(val)
    if f <= 0:
        raise ValueError(f"{task['id']}: objective.target_rational must be positive, got {val!r}")
    return f"{f.numerator}" if f.denominator == 1 else f"{f.numerator}/{f.denominator}"


def certified_target(task: dict) -> str | None:
    """Optional structured end-to-end threshold (`objective.certified_target_rational`) for tasks with a kernel target."""
    val = task["objective"].get("certified_target_rational")
    if not val:
        return None
    f = Fraction(val)
    if f <= 0:
        raise ValueError(f"{task['id']}: objective.certified_target_rational must be positive, got {val!r}")
    return f"{f.numerator}" if f.denominator == 1 else f"{f.numerator}/{f.denominator}"


def resolve_target(task: dict | None, target: str | None) -> str:
    """The target a run uses: None is the task's own (speedup_target; `task` is read only then). A target equal to 0
    (correctness-only control) becomes 1/1000000, because Lean's speedupRule pays only if 0 < target."""
    if target is None:
        target = speedup_target(task)
    return "1/1000000" if Fraction(target) == 0 else target


def certify(spec: str, app_dir: Path, logs_dir: Path, veto: list[str], python: Path | None = None) -> int:
    """Run `timing-verifier run` on a generated timing spec and return the Lean payout.

    `python` is the interpreter the verifier launches, by absolute path, for the clean reference, the
    isolated workers and the checker (default: this interpreter); its directory also goes first on PATH
    for the veto. The veto runs with PATH, HOME and TMPDIR only, its program resolved here to an absolute
    path. Raises unless the run wrote an archive, its plan names this verifier binary, driver and spec,
    and offline `timing-verifier verify` reproduces the live payout. The certified speedup and the certificate
    level of that replay go to <logs_dir>/result.json. On a platform that does not isolate
    the worker (anything but Linux as root) the verifier runs nothing and this raises. The same holds where
    the verifier cannot restrict the file-system view of its processes (a kernel without Landlock), unless the
    operator sets TIMING_VERIFIER_ALLOW_TIMING_ONLY=1: the certificate is then timing only, without the
    guessing guarantee, and the plan, the report and the replay say so.
    """
    import hashlib
    import shutil
    import sys
    logs_dir.mkdir(parents=True, exist_ok=True)
    plan, archive = logs_dir / "evaluation-plan.json", logs_dir / "run-archive.json"
    spec_path = logs_dir / "timing_spec.py"
    spec_path.write_bytes(spec.encode())
    env = dict(os.environ)
    if python is not None:
        env["PATH"] = f"{python.parent}{os.pathsep}{env.get('PATH', '')}"
    if veto:
        program = shutil.which(veto[0], path=env.get("PATH"))
        if program is None:
            raise RuntimeError(f"veto command {veto[0]!r} not found on PATH")
        veto = [os.path.abspath(program), *veto[1:]]
    cmd = [VERIFIER, "run", spec_path, "--logs-dir", logs_dir, "--app-dir", app_dir, "--driver", DRIVER,
           "--python", python or sys.executable]
    if os.environ.get("TIMING_VERIFIER_ALLOW_TIMING_ONLY") == "1":
        cmd.append("--allow-timing-only")
    live = int(subprocess.run([*map(str, cmd), *(["--", *veto] if veto else [])], env=env).returncode == 0)
    if not archive.exists():
        raise RuntimeError(f"timing-verifier failed closed before writing {archive}")
    recorded = json.loads(plan.read_text())
    for field, loaded in (("verifierDigest", VERIFIER.read_bytes()),
                          ("managerDigest", DRIVER.read_bytes() + spec.encode())):
        if recorded[field] != hashlib.sha256(loaded).hexdigest():
            raise RuntimeError(f"the plan's {field} is not the digest of what this runner launched")
    replay = subprocess.run([str(VERIFIER), "verify", str(plan), str(archive)], capture_output=True, text=True)
    lines = [line.rpartition(": ")[2] for line in replay.stdout.splitlines()]
    if len(lines) != 3 or lines[0] != str(live):
        raise RuntimeError(f"offline replay {replay.stdout.strip()!r} != live payout {live}")
    result = dict(speedup=f"{int(lines[1]) / 1000:.3f}", certificate=lines[2])
    (logs_dir / "result.json").write_text(json.dumps(result))
    return live


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("task_id")
    ap.add_argument("--mode", choices=["original", "certified"], required=True)
    ap.add_argument("--submission", type=Path, required=True)
    ap.add_argument("--logs-dir", type=Path)
    ap.add_argument("--target", help="override the speedup target as P/Q or a decimal; 0 is a correctness-only "
                    "control, run as 1/1000000 because Lean pays only if 0 < target")
    a = ap.parse_args()
    task = load_task(a.task_id)
    logs_dir = (a.logs_dir or new_log_dir(f"{a.task_id}-")).resolve()
    stored = logs_dir / "result.json"
    stored.unlink(missing_ok=True)
    payout = family(task).run(task, a.mode, a.submission.resolve(), logs_dir, a.target)
    logs_dir.mkdir(parents=True, exist_ok=True)
    stored.write_text(json.dumps({**(json.loads(stored.read_text()) if stored.is_file() else {}), "payout": payout}))
    print(payout)
    return 0 if payout == 1 else 1


if __name__ == "__main__":
    raise SystemExit(main())
