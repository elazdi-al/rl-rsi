#!/usr/bin/env python3
"""Readiness of the benchmark bank: each family runner's check(task, live), one row per task.

  python3 benchmarks/runners/check_readiness.py [--live] [task-id ...]

Prints index, id, family, status, reply mode (where the runner's TASKS table exposes it) and a one-line detail,
then the count per status. Runner and Lean output goes to stderr. --live runs each runner's live controls (minutes
per CPU task; run nothing else heavy alongside). Exits 0 iff no task is FAIL or missing-deps.
"""
import argparse
import os
import sys
from collections import Counter

import run_task


def reply_mode(module, task_id: str) -> str:
    row = getattr(module, "TASKS", {}).get(task_id)
    if isinstance(row, dict):
        return row.get("reply", "")
    return row[-1] if isinstance(row, tuple) and isinstance(row[-1], str) else ""


def check(task: dict, live: bool) -> tuple[str, str]:
    sys.stdout.flush()
    saved = os.dup(1)
    os.dup2(2, 1)  # keep runner and Lean prints out of the table
    try:
        return run_task.family(task).check(task, live)
    except (Exception, SystemExit) as e:  # noqa: BLE001 - one task must not stop the table
        return "FAIL", f"check raised {type(e).__name__}: {e}"
    finally:
        sys.stdout.flush()
        os.dup2(saved, 1)
        os.close(saved)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--live", action="store_true", help="run the live controls")
    ap.add_argument("ids", nargs="*", help="task ids (default: all)")
    a = ap.parse_args()
    ids = a.ids or [p.name for p in run_task.TASKS_DIR.iterdir() if (p / "task.json").is_file()]
    tasks = sorted((run_task.load_task(i) for i in ids), key=lambda t: t["index"])
    counts = Counter()
    print(f"{'#':>2}  {'id':<34}  {'family':<14}  {'status':<17}  {'reply':<40}  detail", flush=True)
    for task in tasks:
        bench = task["source"]["benchmark"]
        fam = next((p for p in run_task.FAMILIES if bench.startswith(p)), bench)
        status, detail = check(task, a.live)
        reply = reply_mode(run_task.family(task), task["id"]) if fam in run_task.FAMILIES else ""
        counts[status] += 1
        print(f"{task['index']:>2}  {task['id']:<34}  {fam:<14}  {status:<17}  {reply:<40}  "
              f"{' '.join(str(detail).split())}", flush=True)
    print("summary: " + ", ".join(f"{s} {n}" for s, n in counts.most_common()) + f" ({sum(counts.values())} tasks)")
    return int(bool(counts["FAIL"] or counts["missing-deps"]))


if __name__ == "__main__":
    raise SystemExit(main())
