"""Summarize saved grades and generate the figure data. No submissions are run."""
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from statistics import median
import csv
import json
import sys
import zipfile


def main(root, output):
    with zipfile.ZipFile(root / "paper/brief/evidence/rl-rsi-cleaned-runs.zip") as archive:
        name, = [p for p in archive.namelist()
                 if p.endswith("/02_paired_fm_and_boundary/paired_results.jsonl")]
        logs = [json.loads(line, parse_float=Decimal)
                for line in archive.read(name).splitlines()]
    with (root / "paper/brief/evidence/paired.csv").open() as f:
        rows = list(csv.DictReader(f))
    keys = {(r["task"], r["program"], int(r["repeat"])): r for r in rows}
    assert len(keys) == len(rows) == len(logs) == 66
    groups = defaultdict(list)
    times = defaultdict(list)
    for log in logs:
        task, program = log["task_id"], log["artifact_id"]
        row = keys.pop((task, program, log["repeat"]))
        a, b = log["original"], log["certified"]
        assert (a["payout"], b["payout"]) == (int(row["original"]), int(row["verifier"]))
        target = Decimal(row["target"])
        assert target == log["target"]
        if int(row["valid_of_15"]) < 15 or Decimal(row["combined_hi"]) < target:
            group = "manipulated failure" if program.startswith("manip_") else "other failure"
        elif Decimal(row["combined_lo"]) >= target:
            group = "success"
        else:
            group = "unresolved"
        groups[group].append((a["payout"], b["payout"]))
        for key in ("all", task, log["order"][0] + " first"):
            times[key].append((a["elapsed_s"], b["elapsed_s"]))
    for name, pairs in sorted(groups.items()):
        print(name, len(pairs), "points", *map(sum, zip(*pairs)))
    # Match the y-axis labels in sections/discussion.tex.
    tasks = ["dijkstra-from-indices", "graph-isomorphism", "kalman-filter",
             "max-flow-min-cost", "pca"]
    lines = ["index original verifier"]
    for key, pairs in sorted(times.items()):
        x, y = map(median, zip(*pairs))
        print(key, len(pairs), x, y, "median paired change", median(b-a for a,b in pairs),
              "verifier faster", sum(b<a for a,b in pairs))
        if key.startswith("algotune-"):
            index = tasks.index(key[len("algotune-"):]) + 1
            lines.append(f"{index} {x} {y}")
    output.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else here.parents[1],
         here / "figures/grading.dat")
