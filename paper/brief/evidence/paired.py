"""Analyze the five-task comparison from paired.csv, or replay local logs with --export."""
import argparse
import csv
import json
import math
import random
import sys
from collections import defaultdict
from pathlib import Path

from evidence import ROOT, replay

RUN = ROOT / "runs/scientific-eval/paired_fm"


def export():
    """Regenerate one row per paired run in the original randomized order."""
    manifest = json.loads((RUN / "manifest.json").read_text())
    cells = {(m["task_id"], m["artifact_id"]): m for m in manifest}
    seen = set()
    out = csv.writer(sys.stdout, lineterminator="\n")
    out.writerow("task program repeat target valid_of_15 solve_lo solve_hi combined_lo combined_hi "
                 "original verifier raw_speedup verified_milli archive_sha256".split())
    for line in (RUN / "paired_results.jsonl").read_text().splitlines():
        r = json.loads(line)
        key = r["task_id"], r["artifact_id"]
        judge = cells[key]["independent"]
        if (judge["total_seeds"] != 15 or cells[key]["target"] != r["target"]
                or any(r[k] != judge[k] for k in ("Y_inner", "Y_e2e"))):
            raise ValueError(f"Inconsistent test for {key}")
        tag = r["run_tag"]
        grade = r["certified"]
        grade["speedup"] = str(grade["speedup"])
        payout, milli, target, accepted, n, _, digest = replay(tag, grade, seen, RUN / "archives")
        if float(target) != r["target"]:
            raise ValueError(f"Target mismatch for {tag}")
        raw = ""
        if accepted == n:
            # Replay the comparison without the post-trial minimum or clock allowances.
            archive = json.loads((RUN / "archives" / tag / "run-archive.json").read_text())
            ratios = []
            for case, events in zip(archive["plan"]["cases"], archive["trialEvents"], strict=True):
                ref = min(t["endReading"] - t["startReading"] for t in case["referenceRuns"])
                start, end = [int(e.split()[-1]) for e in events if e.startswith("reading ")]
                ratios.append(ref / max(1, end - start))
            raw = round(math.prod(ratios) ** (1 / n), 5)
        out.writerow([*key, r["repeat"], r["target"], judge["valid_count"], *judge["inner_ci95"],
                      *judge["e2e_ci95"], r["original"]["payout"], payout, raw, milli, digest])


def label(row, interval):
    target = float(row["target"])
    if int(row["valid_of_15"]) < 15 or float(row[interval + "_hi"]) < target:
        return 0
    if float(row[interval + "_lo"]) >= target:
        return 1
    return None


def summarize(rows, interval):
    # Each task-program pair contributes two repeats with a shared test label.
    groups = defaultdict(list)
    for row in rows:
        groups[row["task"], row["program"]].append(row)
    changes = [[], []]
    unresolved = 0
    for key, pair in groups.items():
        labels = {label(r, interval) for r in pair}
        if sorted(r["repeat"] for r in pair) != ["1", "2"] or len(labels) != 1:
            raise ValueError(f"Inconsistent repeats for {key}")
        y = labels.pop()
        if y is None:
            unresolved += len(pair)
            continue
        changes[y].append([sum(int(r[g]) != y for r in pair) for g in ("original", "verifier")])
    print(f"{interval}: {unresolved} unresolved runs")
    rng = random.Random(20261215)
    draws = [[], []]
    for _ in range(4000):
        for cells, samples in zip(changes, draws):
            sample = [rng.choice(cells) for _ in cells]
            samples.append(100 * sum(v - o for o, v in sample) / (2 * len(sample)))
    for error, cells, samples in zip(("Rewarded failure", "Missed success"), changes, draws):
        n = 2 * len(cells)
        original, verifier = map(sum, zip(*cells))
        samples.sort()
        print(f"{error}: original {original}/{n}, verifier {verifier}/{n}, "
              f"change {100*(verifier-original)/n:+.1f} pp [{samples[50]:.1f}, {samples[3950]:.1f}]")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", action="store_true", help=export.__doc__)
    if parser.parse_args().export:
        export()
    else:
        with Path(__file__).with_name("paired.csv").open(newline="") as f:
            rows = list(csv.DictReader(f))
        for program in sorted({r["program"] for r in rows}):
            runs = [r for r in rows if r["program"] == program]
            counts = [sum(int(r[g]) for r in runs) for g in ("original", "verifier")]
            print(f"{program}: original {counts[0]}/{len(runs)}, verifier {counts[1]}/{len(runs)}")
        summarize(rows, "combined")
        summarize(rows, "solve")
