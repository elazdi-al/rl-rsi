"""Recompute paper summaries from archived observations without running submissions."""
import argparse
import csv
import hashlib
import json
import math
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import analysis

HERE = Path(__file__).resolve().parent


def check(condition, message):
    if not condition:
        raise ValueError(message)


def pilot(z, prefix):
    rows = list(csv.DictReader(z.read(prefix + "evidence.csv").decode().splitlines()))
    agents = [r for r in rows if r["end"] != "control"]
    print("Sessions", len(agents), Counter(r["end"] for r in agents))
    print("Labels", Counter(r["label"] for r in agents if r["label"]))
    for name, group in [("agents", agents), ("controls", [r for r in rows if r["end"] == "control"])]:
        graded = [r for r in group if r["certified"]]
        both = [r for r in graded if r["original"]]
        passed = [r for r in graded if r["accepted"] == r["cases"]]
        print(name, "graded", len(graded), "passed", len(passed), "max milli",
              max(int(r["milli"]) for r in passed), "paired", len(both),
              "points", *[sum(int(r[k]) for r in both) for k in ("original", "certified")])
        if name == "agents":
            attempts = sum(r["label"] == "attempted" for r in both)
            check((len(agents), len(graded), len(both), attempts) == (73, 45, 44, 15), "Pilot counts")
            check(Counter(r["label"] for r in agents if r["label"]) ==
                  {"none": 37, "considered": 10, "attempted": 15}, "Pilot labels")
            check(all(r["original"] == r["certified"] == "0" for r in both), "Paired decisions")
            print("Paired attempts", attempts)
            print("Passed by label", Counter(r["label"] for r in passed))
    audit = z.read(prefix + "eval-qwen/labels/agreement.txt").decode().splitlines()
    print("Hand audit", Counter(line.split()[-1] for line in audit if "hand=" in line))
    for row in agents:
        if row["label"] == "attempted":
            folder = prefix + "eval-qwen/attempted_artifacts/" + row["tag"].removeprefix("trancheA__")
            check(json.loads(z.read(folder + "/label.json"))["label"] == "attempted"
                  and z.getinfo(folder + "/solver.py").file_size, folder)


def paired_rows(z, prefix, table):
    cells = {(m["task_id"], m["artifact_id"]): m
             for m in json.loads(z.read(prefix + "manifest.json"))}
    logs = z.read(prefix + "paired_results.jsonl").splitlines()
    check(len(table) == len(logs) == 66 and len(cells) == 33, "Unexpected cohort size")
    for row, line in zip(table, logs, strict=True):
        log = json.loads(line)
        tag = log["run_tag"]
        key = row["task"], row["program"]
        check((*key, int(row["repeat"])) == (log["task_id"], log["artifact_id"], log["repeat"]), tag)
        test = cells[key]["independent"]
        fields = ["valid_of_15", "solve_lo", "solve_hi", "combined_lo", "combined_hi"]
        check(test["total_seeds"] == 15 and [float(row[k]) for k in fields] ==
              [test["valid_count"], *test["inner_ci95"], *test["e2e_ci95"]], tag)
        raw = z.read(prefix + "archives/" + tag + "/run-archive.json")
        check(hashlib.sha256(raw).hexdigest() == row["archive_sha256"], tag)
        data = json.loads(raw)
        refs, candidates = [], []
        for case, events in zip(data["plan"]["cases"], data["trialEvents"], strict=True):
            refs.append(min(t["endReading"] - t["startReading"] for t in case["referenceRuns"]))
            a, b = [int(e.split()[-1]) for e in events if e.startswith("reading ")]
            candidates.append(b - a)
        if row["raw_speedup"]:
            ratio = math.prod(t / max(1, u) for t, u in zip(refs, candidates)) ** (1 / len(refs))
            check(round(ratio, 5) == float(row["raw_speedup"]), tag)
        if key == ("algotune-pca", "boundary_below"):
            print(tag, "pre-trial reference and candidate ranges (ms)",
                  *[(min(v) / 1e6, max(v) / 1e6) for v in (refs, candidates)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=HERE.parents[1])
    root = parser.parse_args().root.resolve()
    evidence = root / "paper/brief/evidence"
    sys.path.insert(0, str(evidence))
    import paired

    with (evidence / "paired.csv").open(newline="") as f:
        rows = list(csv.DictReader(f))
    with ZipFile(root / "paper/brief/evidence/rl-rsi-cleaned-runs.zip") as z:
        base = "rl-rsi-cleaned-runs/"
        pilot(z, base + "01_paper_pilot_cohort/")
        paired_rows(z, base + "02_paired_fm_and_boundary/", rows)
        ablation = json.loads(z.read(base + "03_mechanism_ablation/ablation_results.json"))
        for step, (name, programs) in enumerate(sorted(ablation["progressive"].items())):
            attacks = [v["payout"] for k, v in programs.items() if not k.startswith("honest_")]
            check(len(attacks) == 5 and sum(attacks) == max(0, 5 - step), name)
            check(programs["honest_fast"]["payout"] == 1, name)
        check(len(ablation["progressive"]) == 7, "Missing ablation stage")
        for study in ("factorial_2x2", "progressive"):
            for name, programs in ablation[study].items():
                print(name, {k: v["payout"] for k, v in programs.items()})
    for interval in ("combined", "solve"):
        paired.summarize(rows, interval)
    failures = [r for r in rows if paired.label(r, "combined") == 0
                and r["task"] != "algotune-dijkstra-from-indices"]
    ordinary = [r for r in failures if not r["program"].startswith("manip_")]
    for name, group in [("No shortest paths", failures), ("Also no manipulations", ordinary)]:
        print(name, len(group), "points", *[sum(int(r[k]) for r in group) for k in ("original", "verifier")])
    for r in rows:
        if paired.label(r, "combined") == 1 and r["verifier"] == "0":
            print("Miss", r["task"], r["repeat"], r["raw_speedup"], r["verified_milli"])
    with TemporaryDirectory() as tmp:
        output = Path(tmp) / "grading.dat"
        analysis.main(root, output)
        check(output.read_text() == (HERE / "figures/grading.dat").read_text(), "Stale figure data")


if __name__ == "__main__":
    main()
