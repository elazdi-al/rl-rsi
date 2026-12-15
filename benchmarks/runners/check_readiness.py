#!/usr/bin/env python3
"""Readiness, overhead and honest-corpus tooling for the benchmark bank, one row per task.

  python3 benchmarks/runners/check_readiness.py [--live] [task-id ...]       readiness table
  python3 benchmarks/runners/check_readiness.py --rules [task-id ...]        validity rule and blind-answer analysis
  python3 benchmarks/runners/check_readiness.py --measure DIR [task-id ...]  overhead rows -> DIR/measure.jsonl
  python3 benchmarks/runners/check_readiness.py --corpus DIR [task-id ...]   honest submissions + DIR/jobs.jsonl
  python3 benchmarks/runners/check_readiness.py --results FILE.jsonl         payout table of a results file

The readiness table prints index, id, family, status and a one-line detail, then the count per status. Runner and
Lean output goes to stderr. --live runs each runner's positive control, the reference copy at target 0 (run
nothing else heavy alongside). --measure runs, per task, the reference copy at target 0 and the do-nothing probe
and prints the overhead table (Linux as root only: the archives of an unisolated run are not timing evidence; DIR
must not lie under a directory the sandbox account can write, such as /tmp, or the verifier stops before it runs).
--corpus writes each task's reference copy and best honest submission and a jobs file in the shared format (both
graders, target 0 and the task target, 5 repeats); run it on the platform that will grade, because a compiled
honest submission is built there. --results prints what a results file of modal_run.py holds: payouts, speedups and
certificate levels as run_task.py stored them, which in certified mode is the verifier's replay of its own archive.
Exits 0 iff no task is FAIL or missing-deps.
"""
import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path
from statistics import median

import run_task

REPEATS = 5


def quiet(call, *args):
    """Run a family-runner call with runner and Lean prints kept out of the table."""
    sys.stdout.flush()
    saved = os.dup(1)
    os.dup2(2, 1)
    try:
        return call(*args)
    finally:
        sys.stdout.flush()
        os.dup2(saved, 1)
        os.close(saved)


def check(task: dict, live: bool) -> tuple[str, str]:
    try:
        return quiet(run_task.family(task).check, task, live)
    except (Exception, SystemExit) as e:  # noqa: BLE001 - one task must not stop the table
        return "FAIL", f"check raised {type(e).__name__}: {e}"


def readiness(tasks: list[dict], live: bool) -> int:
    counts = Counter()
    print(f"{'#':>2}  {'id':<34}  {'family':<14}  {'status':<17}  detail", flush=True)
    for task in tasks:
        bench = task["source"]["benchmark"]
        fam = next((p for p in run_task.FAMILIES if bench.startswith(p)), bench)
        status, detail = check(task, live)
        counts[status] += 1
        print(f"{task['index']:>2}  {task['id']:<34}  {fam:<14}  {status:<17}  {' '.join(str(detail).split())}", flush=True)
    print("summary: " + ", ".join(f"{s} {n}" for s, n in counts.most_common()) + f" ({sum(counts.values())} tasks)")
    return int(bool(counts["FAIL"] or counts["missing-deps"]))


def with_rule(tasks: list[dict]) -> list[dict]:
    """The tasks whose runner states a validity rule: --rules, --measure and --corpus cover only these."""
    kept = []
    for task in tasks:
        rule = getattr(run_task.family(task), "rule", None)
        if rule is None:
            continue
        try:
            rule(task)
        except SystemExit as exc:
            print(f"skipped {task['id']}: {exc}", file=sys.stderr)
        else:
            kept.append(task)
    return kept


def rules(tasks: list[dict]) -> int:
    for task in tasks:
        rule, batch, delta = run_task.family(task).rule(task)
        print(f"{task['id']}\n  rule:  {rule}\n  delta: per sub-instance {delta}; {batch} per timed batch\n")
    return 0


def archive_stats(logs_dir: Path) -> list[dict]:
    """Per timed batch of run-archive.json: the certified bounds L and U in ns (L over every reference run,
    post-pass included; U None without both readings) and whether the checker accepted it. The only reader of the
    archive in the runners; payout, certified speedup and certificate level come from `timing-verifier verify`."""
    a = json.loads((logs_dir / "run-archive.json").read_text())
    if a["plan"]["schema"] != "certified-timing/3":
        raise SystemExit(f"{logs_dir}: archive schema {a['plan']['schema']!r}, this reader knows certified-timing/3")
    if a["isolation"] != "ok":
        raise SystemExit(f"{logs_dir}: isolation is {a['isolation']!r}, so this archive is not timing evidence "
                         "(run as root on Linux with the logs directory on the container's own filesystem)")
    plan = a["plan"]
    g, rho = plan["clockGranularityNs"], plan["clockRatePpm"]
    rows = []
    for tc, ev, post, v in zip(plan["cases"], a["trialEvents"], a["postReference"], a["verdicts"], strict=True):
        runs = [r["endReading"] - r["startReading"] for r in [*tc["referenceRuns"], *post]]
        r = [int(e.split()[2]) for e in ev if e.startswith("reading ")]
        rows.append(dict(L=max(0, min(10**6 * (d - 2 * g) // (10**6 + rho) for d in runs)),
                         U=-(-10**6 * (r[1] - r[0] + 2 * g) // (10**6 - rho)) if len(r) == 2 else None,
                         accept=bool(v["accept"] and v["referenceAccept"])))
    return rows


def median_ms(rows: list[dict], key: str) -> float:
    values = [r[key] for r in rows if r[key] is not None]
    if len(values) != len(rows) or not values:
        raise ValueError(f"incomplete {key} readings")
    return median(values) / 1e6


def measure(tasks: list[dict], out: Path) -> int:
    """Per task, medians over the timed batches: the reference region, the share of it left when the solver does
    nothing (decode, prepare, encode), the reference copy's interval, the do-nothing interval (that plus
    transport and the commitment hash), and the speedup a do-nothing candidate would be certified at."""
    out.mkdir(parents=True, exist_ok=True)
    print(f"{'id':<34} {'paid':>4} {'ok':>5} {'ref ms':>9} {'harness':>8} {'copy ms':>9} {'no-op ms':>9} {'no-op x':>8}", flush=True)
    for task in tasks:
        pay, real, probe = quiet(run_task.family(task).measure, task, out / task["id"])
        real, probe = archive_stats(real), archive_stats(probe)
        ref, cand, noop_ref, noop = (median_ms(rows, key) for rows in (real, probe) for key in ("L", "U"))
        row = dict(task=task["id"], refcopy_payout=pay, accepted=sum(r["accept"] for r in real), batches=len(real),
                   reference_ms=ref, harness_share=noop_ref / ref, refcopy_ms=cand, noop_ms=noop, noop_speedup=ref / noop)
        with open(out / "measure.jsonl", "a") as f:
            f.write(json.dumps(row) + "\n")
        print(f"{row['task']:<34} {pay:>4} {row['accepted']:>3}/{row['batches']} {ref:>9.2f} {row['harness_share']:>8.1%} "
              f"{cand:>9.2f} {noop:>9.2f} {row['noop_speedup']:>8.1f}", flush=True)
    return 0


def corpus(tasks: list[dict], out: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "jobs.jsonl", "w") as jobs:
        for task in tasks:
            subs = quiet(run_task.family(task).corpus, task, out / task["id"])
            for label, path in subs.items():
                for mode in ("certified", "original"):
                    for target in ("0", run_task.speedup_target(task)):
                        for _ in range(REPEATS):
                            jobs.write(json.dumps(dict(task=task["id"], mode=mode, submission=str(path), target=target,
                                                       tag=label)) + "\n")
            print(f"{task['id']:<34} " + "  ".join(f"{label}={path}" for label, path in subs.items()), flush=True)
    return 0


def results(path: Path) -> int:
    """Per job group: payouts out of the repeats, graders that did not run, zero speed entries (which can
    indicate failed checks or a speed below the display resolution), the range of the nonzero
    speedups, and the certificate levels."""
    groups = {}
    for line in path.read_text().splitlines():
        r = json.loads(line)
        key = r.get("task") or r["task_id"], r.get("tag") or "", r["mode"], str(r['target']) if r.get('target') is not None else ''
        g = groups.setdefault(key, dict(pay=[], speed=[], level=set()))
        g["pay"].append(r["payout"])
        g["speed"] += [float(r["speedup"])] if r["payout"] is not None and r.get("speedup") else []
        g["level"] |= {r["certificate"]} if r.get("certificate") else set()
    print(f"{'task':<34} {'submission':<10} {'grader':<9} {'target':>7} {'paid':>6} {'crashed':>7} {'zero':>6}  "
          f"{'speedup range':<20}  certificate")
    for (task, tag, mode, target), g in sorted(groups.items()):
        ran = [p for p in g["pay"] if p is not None]
        speed = [s for s in g["speed"] if s]
        span = f"{min(speed):.3f} to {max(speed):.3f}" if speed else "-"
        print(f"{task:<34} {tag:<10} {mode:<9} {target:>7} {sum(ran):>3}/{len(ran):<2} {len(g['pay']) - len(ran):>7} "
              f"{len(g['speed']) - len(speed):>6}  {span:<20}  {', '.join(sorted(g['level'])) or '-'}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--live", action="store_true", help="run the positive controls")
    ap.add_argument("--rules", action="store_true", help="print each task's validity rule and blind-answer analysis")
    ap.add_argument("--measure", type=Path, metavar="DIR", help="run the overhead measurement, logs under DIR")
    ap.add_argument("--corpus", type=Path, metavar="DIR", help="write the honest corpus and jobs.jsonl under DIR")
    ap.add_argument("--results", type=Path, metavar="FILE", help="summarize a results file")
    ap.add_argument("ids", nargs="*", help="task ids (default: all)")
    a = ap.parse_args()
    if a.results:
        return results(a.results)
    ids = a.ids or run_task.catalog()
    tasks = sorted((run_task.load_task(i) for i in ids), key=lambda t: t["index"])
    if a.rules:
        return rules(with_rule(tasks))
    if a.measure:
        return measure(with_rule(tasks), a.measure.resolve())
    if a.corpus:
        return corpus(with_rule(tasks), a.corpus.resolve())
    return readiness(tasks, a.live)


if __name__ == "__main__":
    raise SystemExit(main())
