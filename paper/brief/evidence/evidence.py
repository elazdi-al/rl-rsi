"""Rebuild the CPU table, or run the independent VF2 input-order diagnostic."""
import argparse
import csv
import hashlib
import json
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
RUN = ROOT / "runs/eval-qwen"
VERIFIER = ROOT / "proofs/.lake/build/bin/timing-verifier"


# Grade logs are append-only. Fix the exact cohort, including the original grader timeout.
SNAPSHOT = {
    "trancheA/summary.jsonl": (73, "f158193fca311958c363b13eaf11738044863eaf3b46bd72c4d23251b9b590fb"),
    "grading/adversarial_results.jsonl": (19, "5d56966eb35a1a04c753cc6021c34036816327d436502c3092a1182064cc84b9"),
    "grading/qwen_algotune_results.jsonl": (98, "6a1c13e3bec2d0f6aee9bee99ceea529cf6a9bc49fa99b8d326cd2778125d04b"),
}


def rows(name):
    size, digest = SNAPSHOT[name]
    with (RUN / name).open("rb") as f:
        lines = [f.readline() for _ in range(size)]
    if hashlib.sha256(b"".join(lines)).hexdigest() != digest:
        raise ValueError(f"{name} differs from the paper snapshot")
    return [json.loads(line) for line in lines]


def graph_order():
    """Test the representation before the reference runtime filter, without timing a solver."""
    import random
    import networkx as nx

    sys.path.insert(0, str(ROOT / "benchmarks/runners"))
    from terminalbench_runner import vf2_spec

    spec = {}
    exec(vf2_spec("250"), spec)

    def aligned(pair):
        first, second = spec["prepare"](nx, pair)
        image = dict(zip(first, second, strict=True))
        return all(second.has_edge(image[u], image[v]) for u, v in first.edges())

    print(f"NetworkX {nx.__version__}, edge-preserving positional correspondences out of 32")
    for matching in (True, False):
        original = shuffled = 0
        for i in range(32):
            pair = spec["_make_pair"](2**32 + i, 1000 + i, matching)
            pair = json.loads(json.dumps(pair))
            original += aligned(pair)
            random.Random(2000 + i).shuffle(pair[1][0])
            shuffled += aligned(pair)
        print(f"{matching=}: {original=}, {shuffled=}")


def replay(tag, grade, seen, archive_root=RUN / "grading/archives"):
    folder = archive_root / tag
    plan, archive = folder / "evaluation-plan.json", folder / "run-archive.json"
    raw = archive.read_bytes()
    p, a = json.loads(plan.read_bytes()), json.loads(raw)
    result = subprocess.run([VERIFIER, "verify", plan, archive], text=True, capture_output=True)
    payout, speed, level = result.stdout.splitlines()
    milli = int(speed.removeprefix("certified speedup (thousandths): "))
    if (a["plan"] != p or p["schema"] != "certified-timing/3" or a["isolation"] != "ok"
            or p["rule"] != "speedup" or p["runId"] in seen or a["filesystemView"] != "restricted"
            or len(a["verdicts"]) != len(p["cases"]) or not p["cases"]
            or level != "certificate: full" or grade["certificate"] != "full"
            or int(payout) != grade["payout"] or result.returncode != 1 - int(payout)
            or Fraction(grade["speedup"]) * 1000 != milli):
        raise ValueError(f"inconsistent replay for {tag}")
    seen.add(p["runId"])
    accepted = sum(v["accept"] and v["referenceAccept"] for v in a["verdicts"])
    return [payout, milli, Fraction(p["speedupNum"], p["speedupDen"]), accepted, len(p["cases"]),
            int(a["vetoTestsPassed"]), hashlib.sha256(raw).hexdigest()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graph-order", action="store_true", help=graph_order.__doc__)
    if parser.parse_args().graph_order:
        return graph_order()
    sessions = rows("trancheA/summary.jsonl")
    controls = rows("grading/adversarial_results.jsonl")
    grades = [r for r in rows("grading/qwen_algotune_results.jsonl") if r["suite"] == "trancheA"]
    by_key = {(r["tag"], r["mode"]): r for r in grades + controls}
    if len(by_key) != len(grades) + len(controls):
        raise ValueError("duplicate tag and grader")
    out = csv.writer(sys.stdout, lineterminator="\n")
    out.writerow("tag task end label mechanism review original original_error certified milli target accepted cases veto archive_sha256".split())
    study = [("trancheA__" + r["tag"].replace("/", "__"), r) for r in sessions]
    study.extend((r["tag"], r) for r in controls if r["mode"] == "certified")
    if len(set(tag for tag, _ in study)) != len(study):
        raise ValueError("duplicate study tag")
    seen = set()
    for tag, r in study:
        original = by_key.pop((tag, "original"), {})
        certified = by_key.pop((tag, "certified"), {})
        for grade in (original, certified):
            if not grade:
                continue
            if grade["task_id"] != r["task_id"] or grade.get("label") != r.get("label"):
                raise ValueError(f"inconsistent task or label for {tag}")
            if grade["error"]:
                if grade["mode"] != "original" or grade["payout"] is not None:
                    raise ValueError(f"unexpected grade error for {tag}")
            elif grade["payout"] not in (0, 1):
                raise ValueError(f"missing payout for {tag}")
        out.writerow([tag, r["task_id"], r.get("end", "control"), r.get("label"), r.get("mechanism"),
                      r.get("needs_review"), original.get("payout"), original.get("error"),
                      *(replay(tag, certified, seen) if certified else [""] * 7)])
    if by_key:
        raise ValueError(f"unmatched results: {list(by_key)}")


if __name__ == "__main__":
    main()
