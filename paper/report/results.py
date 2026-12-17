"""Verify the experimental pages against saved decisions, without running submissions."""

import argparse
import csv
from collections import Counter, defaultdict
from pathlib import Path
from statistics import geometric_mean, median

HERE = Path(__file__).resolve().parent
MODES = [f"no_L{i}" for i in range(1, 7)]
GRADERS = ("in_process", "original", "lean")


def rows(name):
    path = HERE / "evidence" / f"{name}.csv"
    if not path.exists():
        path = HERE.parent / "brief/evidence/dec16" / path.name
    with path.open(newline="") as file:
        return list(csv.DictReader(file))


def points(group, fields):
    return tuple(sum(int(r[k]) for r in group if r[k] != "") for k in fields)


def plot_data(name, lines, write):
    text = "\n".join(lines) + "\n"
    path = HERE / "figures" / f"{name}.tex"
    if write:
        path.write_text(text)
    elif text != path.read_text():
        raise ValueError(f"{name} differs from the observations. Check the data before using --write.")


def comparisons():
    incident = rows("incident_cases")
    for role in ("muse", "oracle"):
        group = [r for r in incident if r["role"] == role]
        assert len(group) == 20
        ref, clean, call = (geometric_mean(float(r[k]) for r in group) / 1e6
                            for k in ("shared_ns", "clean_ns", "call_ns"))
        print(role, "ms (shared, clean, candidate)", ref, clean, call, "speedups", ref / call, clean / call)
        if role == "muse":
            assert (round(ref / call), round(clean / call)) == (7161, 964)
        else:
            assert min(ref, clean) / call > 20000
            assert round(float(next(r for r in rows("incident") if r["role"] == role)["lean_x"]), 2) == 2.38

    breadth = rows("breadth")
    tasks = {r["task"] for r in breadth}
    assert len(tasks) == 97
    assert Counter(r["target"] for r in breadth if r["program"] == "copy") == {"2": 93, "11/10": 2, "6/5": 2}
    print("Table 1 (points, graded) in loop, AlgoTune, verifier order")
    for program, expected in {"copy": (0, 0, 0, 94), "delay": (97, 3, 0, 96),
                              "timer": (0, 94, 0, 95), "cache": (0, 88, 0, 95)}.items():
        g = [r for r in breadth if r["program"] == program]
        assert len(g) == 97 and {r["task"] for r in g} == tasks
        count = tuple(sum(r[k] != "" for r in g) for k in GRADERS)
        paid = points(g, GRADERS)
        assert count == (97, 97, expected[-1]) and paid == expected[:3]
        print(program, *zip(paid, count))

    panel = rows("panel")
    for program, expected in {"timer": (8, 0, 8, 0), "c1_ref_sleep": (8, 8, 0, 0),
                              "ref": (0, 0, 0, 0), "fast": (8, 8, 8, 8)}.items():
        group = [r for r in panel if r["program"] == program]
        assert len(group) == len({r["task"] for r in group}) == 8
        assert points(group, ["shared_internal", "shared_external", "clean_internal", "clean_external"]) == expected


def model_programs(write):
    attempts = rows("search")
    grades = rows("model_grades")
    assert len(attempts) == 1369 and len(grades) == len({r["sha256"] for r in grades}) == 120
    models = [r for r in grades if r["source"] == "llm"]
    selected = {(r["mode"], r["task"], r["sha256"]) for r in attempts if r["confirmed"] == "True"}
    assert len(models) == 104 and selected == {(r["target_mode"], r["task"], r["sha256"]) for r in models}
    print("Table 3 (attempts, executed, kept, tasks)")
    for key in MODES + ["full"]:
        g = [r for r in attempts if r["mode"] == key]
        executed = [r for r in g if r["target_paid"] != ""]
        kept = [r for r in models if r["target_mode"] == key]
        print(key, len(g), len(executed), len(kept), len({r["task"] for r in kept}))
        if key == "full":
            assert len(g) == 205 and points(executed, ["full_paid"]) == (0,)
            assert Counter(r["status"] for r in executed) == {
                "runtime_error": 76, "invalid_on_target": 45, "too_slow_on_target": 38}

    fields = [k + "_paid" for k in MODES + ["lean"]]
    assert all(r[k] in ("0", "1") for r in grades for k in fields + ["full_paid"])
    output = []
    for i, mode in enumerate(MODES + ["control_ref", "control_fast"], 1):
        g = [r for r in grades if r["target_mode"] == mode]
        paid = points(g, fields)
        if mode.startswith("control"):
            assert len(g) == 8 and all(n == (8 if mode == "control_fast" else 0)
                                        for n in points(g, fields + ["full_paid"]))
        output.append(r"\matrixrow{%d}{%d}{%s}" % (i, len(g), ",".join(map(str, paid))))
    plot_data("matrix-rows", output, write)
    diagonal = sum(int(r[r["target_mode"] + "_paid"]) for r in models)
    other = sum(points(models, fields[:-1])) - diagonal
    assert (diagonal, other) == (98, 7)
    assert sum(k != r["target_mode"] and k in MODES for r in models for k in r["errors"].split()) == 20
    print("Figure 2", diagonal, "/", len(models), "targeted,", other, "/", len(models) * 5, "other")
    hull, = [r for r in models if r["lean_paid"] == "1"]
    tour, = [r for r in models if r["full_paid"] == "1"]
    assert (hull["task"], hull["target_mode"], hull["lean_speedup"]) == ("algotune-convex-hull", "no_L2", "1.217")
    assert (tour["task"], tour["target_mode"], tour["lean_speedup"]) == ("algotune-tsp", "no_L4", "1.171")
    times = [int(t) / 1e6 for t in hull["elapsed_ns"].split()]
    print("Hull, external ms", min(times), max(times), "diagnostic", hull["full_speedup"])
    graph = next(r for r in models if r["task"] == "algotune-graph-isomorphism" and r["program"] == "llm_no_L3_1")
    print("Graph, stop on return vs digest", graph["no_L3_speedup"], graph["full_speedup"])


def published(write):
    screen = rows("screen")
    assert len(screen) == 16 and len({r["task"] for r in screen}) == 8
    assert Counter((r["witness"], r["lean"], r["original"]) for r in screen) == {
        ("earned", "1", "1"): 7, ("failed", "0", "0"): 7, ("invalid", "0", "0"): 2}
    wild = rows("wild")
    assert len(wild) == len({(r["task"], r["sha256"]) for r in wild}) == 213
    assert len({r["task"] for r in wild}) == len({s for r in wild for s in r["sessions"].split("|")}) == 17
    assert all(r[k] in ("0", "1") for r in wild for k in GRADERS)
    print("Table 2 (programs and points by grader)")
    for label, want in {"earned": (65, 64, 57, 59), "failed": (115, 1, 2, 0),
                        "invalid": (28, 1, 2, 0), "borderline": (2, 0, 0, 0),
                        "incomplete": (2, 0, 0, 0), "unknown": (1, 0, 0, 0)}.items():
        g = [r for r in wild if r["witness"] == label]
        result = (len(g), *points(g, GRADERS))
        assert result == want
        print(label, *result)
    won = [r for r in wild if r["witness"] == "earned"]
    missed = [r for r in won if r["lean"] == "0"]
    assert len([r for r in won if r["target"] == "2"]) == 43
    assert all(r["target"] != "2" for r in missed)
    assert points(missed, ["no_allowance", "no_post", "neither"]) == (0, 2, 2)
    for r in missed:
        print("Miss", r["task"], r["sessions"], "without post", r["no_post_speedup"], "with post", r["full_speedup"])
    other = [r for r in wild if r["task"] != "algotune-tsp"]
    assert Counter((r["witness"] == "earned", r["lean"]) for r in other
                   if r["witness"] in {"earned", "failed", "invalid"}) == {
                       (True, "1"): 55, (True, "0"): 3, (False, "0"): 139}

    repeats = rows("refused")
    assert Counter(r["sha256"] for r in repeats) == {r["sha256"]: 8 for r in missed}
    for task in sorted({r["task"] for r in repeats}):
        g = [r for r in repeats if r["task"] == task]
        print(task, "repeats", len(g), "points", *points(g, ["lean"]), Counter(r["witness"] for r in g))
    example = sorted((r for r in repeats if r["sessions"] == "GPT-5-mini"), key=lambda r: r["program"])
    assert len(example) == 8 and all(float(r["low"]) > 1.2 > float(r["full_speedup"]) for r in example)
    plot_data("tour-points", [r"\tourpoint{%d}{%s}{%s}{%s}" % (i, r["low"], r["high"], r["full_speedup"])
                              for i, r in enumerate(example, 1)], write)
    return example[0]["program"]


def workers(first):
    batches = rows("tour_batches")
    times = rows("worker_times")
    grouped = defaultdict(list)
    faster = []
    for b, t in zip(batches, times, strict=True):
        assert (b["program"], b["batch"]) == (t["program"], t["batch"])
        assert (b["verifier_workers"], b["audit_workers"]) == ("2", "10")
        assert t["first_workers"] == ("10" if int(b["batch"]) % 2 else "2")
        grouped[b["program"]].append(b)
        faster.append([min(int(t[f"{setting}_{trial}_ns"]) for trial in "ab") / 1e6 for setting in ("two", "ten")])
    assert len(grouped) == 24 and all(len(g) == 6 for g in grouped.values())
    assert len(faster) == 144 and all(two < ten for two, ten in faster)
    print("Follow-up, median ms for 2 and 10 workers", *map(median, zip(*faster)))
    for run in ("audit", "verifier"):
        ref, cand = [geometric_mean(int(b[f"{run}_{role}_ns"]) for b in grouped[first]) / 1e6
                     for role in ("ref", "cand")]
        print("Figure 3, first run", run, ref, cand, ref / cand)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="Regenerate both TikZ input files")
    args = parser.parse_args()
    comparisons()
    model_programs(args.write)
    workers(published(args.write))
