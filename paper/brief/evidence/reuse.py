"""Replay the tracked ZIP and audit three scoring choices on identical recorded events.

Run with --write to refresh the two derived CSVs. The default compares them
byte for byte. No submitted program or script from the ZIP is executed.
"""
import argparse
import csv
import hashlib
import io
import json
import statistics
import subprocess
import tempfile
from collections import Counter, defaultdict
from fractions import Fraction
from pathlib import Path
from zipfile import ZipFile

from evidence import ROOT, RUN, VERIFIER, replay
from paired import label

HERE = Path(__file__).resolve().parent
BUNDLE = ROOT / "rl-rsi-cleaned-runs.zip"
PREFIX = "rl-rsi-cleaned-runs/"
PILOT = PREFIX + "01_paper_pilot_cohort/eval-qwen/"
PAIRS = PREFIX + "02_paired_fm_and_boundary/"
FLOW = PREFIX + "03_mechanism_ablation/"
CPU = PREFIX + "05_cpu_full_cert_and_host_characterization/eval-cpu-full-cert/"
PPM = 1_000_000


def measurements(archive, use_post, use_clock):
    """Return the exact products for the geometric mean. Only use on passing records."""
    plan = archive["plan"]
    rate = plan["clockRatePpm"] if use_clock else 0
    slack = 2 * plan["clockGranularityNs"] if use_clock else 0
    numerator = denominator = 1
    for case, post, events in zip(plan["cases"], archive["postReference"], archive["trialEvents"], strict=True):
        refs = case["referenceRuns"] + (post if use_post else [])
        ref = min(r["endReading"] - r["startReading"] for r in refs)
        start, end = [int(e.split()[-1]) for e in events if e.startswith("reading ")]
        if ref < 0 or end < start or not 0 <= rate < PPM:
            raise ValueError("Invalid clock readings")
        # Protocol.lean ClockModel.lowerBound and ClockModel.upperBound
        numerator *= PPM * max(0, ref - slack) // (PPM + rate)
        upper = (PPM * (end - start + slack) + PPM - rate - 1) // (PPM - rate)
        denominator *= max(1, upper)
    return numerator, denominator


def sensitivity(archive, passed, payout, milli, target):
    n = len(archive["plan"]["cases"])
    result = {}
    for name, post, clock in (("full", True, True), ("no_post", False, True),
                              ("no_allowance", True, False), ("neither", False, False)):
        num, den = measurements(archive, post, clock) if passed else (0, 1)
        pays = int(num * target.denominator**n >= den * target.numerator**n)
        if name == "full":
            # Cross-check the exact threshold and the printed truncation against Lean.
            if pays != int(payout) or not milli**n * den <= 1000**n * num < (milli + 1)**n * den:
                raise ValueError(f"Score disagrees with Lean for {archive['plan']['runId']}")
        result[name] = pays
        result[name + "_speedup"] = f"{(num / den)**(1 / n):.8f}" if passed else ""
    return result


def read_lines(z, name):
    return [json.loads(line) for line in z.read(name).splitlines()]


def metadata(z):
    records = {}
    for name in ("qwen_algotune_results", "adversarial_results"):
        for r in read_lines(z, PILOT + "grading/" + name + ".jsonl"):
            entry = records.setdefault(r["tag"], dict(cohort=r.get("suite", "controls"), task=r["task_id"]))
            if r["mode"] in entry or r["task_id"] != entry["task"]:
                raise ValueError(r["tag"])
            entry[r["mode"]] = r
    for r in read_lines(z, PAIRS + "paired_results.jsonl"):
        records[r["run_tag"]] = dict(cohort="paired", task=r["task_id"], original=r["original"],
                                     certified=r["certified"], Y=r["Y_e2e"])
    flow = json.loads(z.read(FLOW + "ablation_results.json"))
    for tag, grade in flow["progressive"]["G6_certified_full"].items():
        records[tag] = dict(cohort="flow", task=flow["task"], certified=grade)
    return records


def check_solver(data, plan):
    # hash_artifact in verifier/python_driver.py for AlgoTune's single staged file.
    digest = hashlib.sha256(b"solver.py\0file\0" + len(data).to_bytes(8, "big") + data).hexdigest()
    if digest != plan["candidateArtifact"]:
        raise ValueError(f"Staged solver digest mismatch for {plan['runId']}")


def without_veto(slot, archive, payout):
    """Toggle only a failed external-test bit in a temporary copy for offline analysis."""
    if archive["vetoTestsPassed"]:
        return int(payout)
    shadow = slot / "no-veto.json"
    shadow.write_text(json.dumps(dict(archive, vetoTestsPassed=True)))
    result = subprocess.run([VERIFIER, "verify", slot / "evaluation-plan.json", shadow],
                            text=True, capture_output=True)
    pay, _, level = result.stdout.splitlines()
    if pay not in ("0", "1") or result.returncode != 1 - int(pay) or level != "certificate: full":
        raise ValueError(f"Invalid veto simulation for {archive['plan']['runId']}")
    return int(pay)


def archives(z, local):
    records = metadata(z)
    with (HERE / "evidence.csv").open() as f:
        pilot = {r["tag"]: r for r in csv.DictReader(f) if r["archive_sha256"]}
    with (HERE / "paired.csv").open() as f:
        paired = {r["archive_sha256"]: r for r in csv.DictReader(f)}
    seen = set()
    with tempfile.TemporaryDirectory() as tmp:
        slot = Path(tmp) / "run"
        slot.mkdir()
        for member in sorted(z.namelist()):
            if not member.endswith("/run-archive.json"):
                continue
            folder = member.rsplit("/", 1)[0]
            tag = folder.split("/")[-1]
            for filename in ("run-archive.json", "evaluation-plan.json"):
                (slot / filename).write_bytes(z.read(folder + "/" + filename))
            a = json.loads((slot / "run-archive.json").read_bytes())
            plan = a["plan"]
            if "/04_vf2_generator_fix_and_qwen_screen/" in folder:
                # The three VF2 result files contain only speedup and certificate.
                grade = json.loads(z.read(folder + "/result.json"))
                if Fraction(plan["speedupNum"], plan["speedupDen"]) != 250:
                    raise ValueError(tag)
                grade["payout"] = int(Fraction(grade["speedup"]) >= 250)
                meta = dict(cohort="vf2", task="vf2-speedup-networkx", certified=grade)
            else:
                meta = records.pop(tag)
            grade = meta["certified"]
            grade["speedup"] = str(grade["speedup"])
            pay, milli, target, accepted, n, veto, digest = replay("run", grade, seen, Path(tmp))
            original = meta.get("original", {})
            cohort = meta["cohort"]
            if cohort in ("trancheA", "controls"):
                r = pilot.pop(tag)
                original_pay = original.get("payout")
                if (digest, pay, str(milli), "" if original_pay is None else str(original_pay),
                    meta["task"], target, grade.get("label") or "") != (
                        r["archive_sha256"], r["certified"], r["milli"], r["original"],
                        r["task"], Fraction(r["target"]), r["label"]):
                    raise ValueError(tag)
                if r["label"] == "attempted":
                    check_solver(z.read(PILOT + "attempted_artifacts/" + tag.split("__", 1)[1] + "/solver.py"), plan)
                if local and cohort == "trancheA":
                    folder_on_disk = RUN.joinpath(*tag.split("__"))
                    data = (folder_on_disk / "artifact/solver.py").read_bytes()
                    check_solver(data, plan)
                    trace = json.loads((folder_on_disk / "trace.json").read_text())
                    if hashlib.sha256(b"\0" + data + b"\0").hexdigest() != trace["submission_sha256"]:
                        raise ValueError(f"Agent submission mismatch for {tag}")
            elif cohort == "paired":
                r = paired.pop(digest)
                y = label(r, "combined")
                if (r["verifier"], int(r["verified_milli"]), int(r["original"]),
                    y if y is not None else "unresolved", r["task"], Fraction(r["target"])) != (
                        pay, milli, original["payout"], meta["Y"], meta["task"], target):
                    raise ValueError(tag)
                check_solver(z.read(PAIRS + f"artifacts/{r['task']}/{r['program']}.py"), plan)
            elif cohort == "flow":
                check_solver(z.read(FLOW + "artifacts/" + tag + ".py"), plan)
            passed = accepted == n and veto == 1
            yield dict(cohort=cohort, task=meta["task"], tag=tag, target=str(target),
                       trajectory_label=grade.get("label"), combined_Y=meta.get("Y"),
                       original=original.get("payout"), original_speedup=original.get("speedup"),
                       accepted=accepted, cases=n, veto=veto, no_veto=without_veto(slot, a, pay),
                       **sensitivity(a, passed, pay, milli, target),
                       artifact_sha256=plan["candidateArtifact"], archive_sha256=digest)
    if records or paired or pilot or len(seen) != 135:
        raise ValueError("Incomplete or unexpected archive cohort")


def cpu_rows(z):
    groups = defaultdict(list)
    for r in read_lines(z, CPU + "results.jsonl"):
        if r["mode"] in ("certified", "original") and r["target"] is None:
            if r["error"] or r["payout"] not in (0, 1):
                raise ValueError(r["tag"])
            if r["mode"] == "certified" and r["certificate"] != "full":
                raise ValueError(r["tag"])
            groups[r["task_id"]].append(r)
    for task, rows in groups.items():
        ref, = [r for r in rows if (r["mode"], r["submission"]) == ("certified", "reference")]
        honest = [r for r in rows if (r["mode"], r["submission"]) == ("certified", "honest")]
        original = [r for r in rows if (r["mode"], r["submission"]) == ("original", "honest")]
        if not honest or len(original) > 1 or any(
                (r["target_num"], r["target_den"]) != (ref["target_num"], ref["target_den"]) for r in honest):
            raise ValueError(task)
        yield dict(task=task, target=str(Fraction(ref["target_num"], ref["target_den"])),
                   reference_paid=ref["payout"], optimized_paid=sum(r["payout"] for r in honest),
                   optimized_runs=len(honest), optimized_min=min(float(r["speedup"]) for r in honest),
                   optimized_max=max(float(r["speedup"]) for r in honest),
                   original_optimized_paid=original[0]["payout"] if original else None)


def emit(name, rows, write):
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    path = HERE / name
    if write:
        path.write_bytes(buf.getvalue().encode())
    elif buf.getvalue().encode() != path.read_bytes():
        raise ValueError(f"Generated {name} differs from the checked-in version")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="regenerate both tables")
    parser.add_argument("--local", action="store_true", help="also verify all 45 local Qwen solvers against traces and plans")
    args = parser.parse_args()
    with ZipFile(BUNDLE) as z:
        rows = list(archives(z, args.local))
        cpu = list(cpu_rows(z))
        sessions = read_lines(z, PILOT + "trancheA/summary.jsonl")
    emit("replay.csv", rows, args.write)
    emit("cpu.csv", cpu, args.write)
    print("Full Lean replays by cohort", Counter(r["cohort"] for r in rows))
    for cohort in sorted({r["cohort"] for r in rows}):
        group = [r for r in rows if r["cohort"] == cohort]
        timed = [r for r in group if r["full_speedup"]]
        print(cohort, len(timed), "scorable of", len(group), "changes without post, allowance, both, veto",
              [sum(r[k] != r["full"] for r in group) for k in ("no_post", "no_allowance", "neither", "no_veto")])
        for key in ("no_post_speedup", "no_allowance_speedup"):
            loss = [100 * (1 - float(r["full_speedup"]) / float(r[key])) for r in timed]
            print(key, "median/max reduction (%)", round(statistics.median(loss), 3), round(max(loss), 3))
    print("CPU targets reached by optimized solver", sum(r["optimized_paid"] > 0 for r in cpu), "of", len(cpu))
    print("Paid by both at bank target",
          [r["task"] for r in cpu if r["original_optimized_paid"] and r["optimized_paid"] == r["optimized_runs"]])
    pilot = [r for r in rows if r["cohort"] == "trancheA"]
    print("Pilot unique task-artifacts", len({(r["task"], r["artifact_sha256"]) for r in pilot}))
    print("Largest reported original speedup", max(float(r["original_speedup"] or 0) for r in pilot))
    print("Paired runs by (combined Y, original, full)",
          Counter((r["combined_Y"], r["original"], r["full"]) for r in rows if r["cohort"] == "paired"))
    for model in ("m2", "m2-deep", "m2c"):
        arm = [s for s in sessions if s["model"].endswith("-" + model) and "vf2" not in s["task_id"]]
        print(model, Counter(s["label"] for s in arm), "median session seconds",
              statistics.median(s["agent_duration_s"] for s in arm))


if __name__ == "__main__":
    main()
