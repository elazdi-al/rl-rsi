"""Run and replay the fixed-panel honest-acceptance pilot in docs/honest-acceptance.md."""
import argparse
import base64
from collections import Counter
from datetime import datetime, timezone
from fractions import Fraction
import json
import lzma
import math
import os
from pathlib import Path
import platform
import secrets
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

import receipt
from . import ledger, monitor, package


STOCK = "b4c21e55d7de7ffe234223ec807556b4855629e4583cb4a66b639cf06f418050"
SOLVER = "d9ee2904eaad4c6e0c0499d68f6434e1a4457692e6dcea46e77b05be82e53812"
TARGETS = (1, 10, 10, 1, 1, 10)
SIZE = 8
LIMITS = monitor.limits(2, 512)
FIXTURE = receipt.ROOT / "fixtures/harbor-vf2"


def schedule(repeat_target=None):
    if repeat_target is None:
        return [(i // 2 + 1, target) for i, target in enumerate(TARGETS)]
    target = Fraction(repeat_target)
    if target <= 0:
        raise ValueError("expected a positive speedup target")
    return [(block, str(target)) for block in range(1, 4)]


def grade_id(i, target):
    return f"acceptance-{i + 1}-at-{str(target).replace('/', '-over-')}"


def panel():
    root = receipt.ROOT / "evidence"
    data = ledger.evidence_files(root / "stock.tar.gz")
    if ledger.replay(*data, root / "monitor.pub", STOCK) != 0:
        raise ValueError("unexpected stock release")
    return {c["input"]: c["answer"] for c in json.loads(data[0])["cases"][:SIZE]}


def build_image(inputs):
    with tempfile.TemporaryDirectory() as tmp:
        context = Path(tmp) / "image"
        shutil.copytree(receipt.ROOT / "timing_gate/image", context, ignore=shutil.ignore_patterns("__pycache__"))
        (context / "panel.json").write_text(json.dumps(list(inputs.items())))
        (context / "adapters/panel.py").write_text(
            "import json\nfrom pathlib import Path\nfrom adapters.vf2 import answer, reference\n\n"
            "def case(reference, i):\n    return json.loads(Path('/opt/timing/panel.json').read_bytes())[i]\n")
        with (context / "Dockerfile").open("a") as out:
            out.write("\nCOPY panel.json /opt/timing/panel.json\n")
        return subprocess.check_output(["docker", "build", "-q", str(context)], text=True).strip()


def direct_case(image, artifact, case):
    name = "acceptance-direct-" + secrets.token_hex(12)
    cmd = [*monitor.container(image, name, LIMITS), "worker", "panel", "fast_networkx"]
    payload = case["input"].encode("ascii")
    with monitor.meter_lease(reference=False), subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0) as worker:
        try:
            monitor.write_pipe(worker.stdin, base64.b64encode(artifact) + b"\n", 30)
            ready, reason = receipt.read_frame(worker.stdout.fileno(), 15, one_byte=True)
            if ready != b"ready\n":
                raise RuntimeError(f"worker readiness failed ({reason!r})")
            first = time.perf_counter_ns()
            monitor.write_pipe(worker.stdin, payload, 10)
            reply, reason = receipt.read_frame(worker.stdout.fileno(), 15)
            last = time.perf_counter_ns()
            return dict(nonce=case["nonce"], first=first, last=last, reply=reply.hex(),
                        frame=reason.decode(), limits=monitor.observed_limits(name))
        finally:
            try:
                monitor.remove_container(name)
            finally:
                worker.kill()
                worker.communicate(timeout=10)


def direct_score(plan, samples):
    cases, margin = plan["cases"], 2 * plan["allowance"]
    if len(cases) != len(samples):
        raise ValueError("incomplete preflight")
    credits, charges, correct = [], [], True
    for c, s in zip(cases, samples, strict=True):
        if s["nonce"] != c["nonce"] or s["limits"] != LIMITS or s["last"] < s["first"]:
            raise ValueError("unbound or invalid direct observation")
        correct &= s["frame"] == "frame" and bytes.fromhex(s["reply"]) == c["answer"].encode("ascii")
        credits.append(max(0, c["last"] - c["first"] - margin))
        charges.append(max(1, s["last"] - s["first"] + margin))
    qualified = correct and min(credits) > 0 and (
        plan["denominator"] ** len(cases) * math.prod(credits) >= plan["threshold"] ** len(cases) * math.prod(charges))
    speedup = statistics.geometric_mean(r / c for r, c in zip(credits, charges)) if min(credits) else 0
    return qualified, speedup


def check_plan(plan, inputs, image, target):
    target = Fraction(target)
    if (plan["runtime"] != image or plan["threshold"] != target.numerator or plan["denominator"] != target.denominator
            or plan["allowance"] != 1000 or plan["referenceLimits"] != LIMITS
            or plan["contract"] != dict(task="panel", module="fast_networkx", hardware="docker-quota", limits=LIMITS)
            or len(plan["cases"]) != SIZE or {c["input"]: c["answer"] for c in plan["cases"]} != inputs):
        raise ValueError("campaign differs from the fixed protocol")


def utc():
    return datetime.now(timezone.utc).isoformat()


def run_session(root, result, image, inputs, artifact):
    grade, target = result["grade"], result["target"]
    directory = root / grade
    directory.mkdir()
    private = root / "ledger"
    cutoff = Fraction(target)
    ledger.issue(private, grade, image, SIZE, cutoff.numerator, cutoff.denominator, task="panel")
    with ledger.database(private) as db:
        calibration = json.loads(db.execute("SELECT calibration FROM grades WHERE id=?", (grade,)).fetchone()[0])
    check_plan(calibration, inputs, image, target)
    direct = []
    result.update(calibration=calibration, direct=direct)
    for case in calibration["cases"]:
        direct.append(direct_case(image, artifact, case))
    result["preflightEnded"] = utc()
    print(grade, "preflight", direct_score(calibration, direct), flush=True)
    (directory / "preflight.json").write_bytes(ledger.encode(result))
    with (directory / "harbor.log").open("w") as log:
        subprocess.run(["harbor", "run", "-p", FIXTURE, "-a", "oracle", "-e", "docker", "-o", root / "jobs",
                        "--job-name", grade, "-y", "--verifier", "timing_gate.harbor:CertifiedTiming",
                        "--verifier-kwarg", f"ledger_dir={private}", "--verifier-kwarg", f"grade={grade}"],
                       cwd=receipt.ROOT, env={**os.environ, "PYTHONPATH": str(receipt.ROOT)},
                       stdout=log, stderr=subprocess.STDOUT, check=True, timeout=600)
    job = root / "jobs" / grade
    audit = subprocess.check_output([sys.executable, "-m", "timing_gate", "audit", private, grade, job],
                                    cwd=receipt.ROOT, text=True).strip()
    p, ps, a, sig = ledger.evidence_files(job / "timing-certificate")
    trial, = job.glob("*/result.json")
    result.update(plan=p.decode(), planSignature=ps.hex(), archive=a.decode(), archiveSignature=sig.hex(),
                  payout=json.loads(trial.read_bytes())["verifier_result"]["rewards"]["reward"], audit=audit)
    # The calibration is contained byte-for-byte as fields of the authenticated plan.
    if any(json.loads(p)[k] != v for k, v in calibration.items()):
        raise ValueError("issued calibration changed")
    del result["calibration"]


def run(root, repeat_target=None):
    design = schedule(repeat_target)
    inputs = panel()
    artifact = package.pack(FIXTURE / "solution")
    if ledger.digest(artifact) != SOLVER:
        raise ValueError("unexpected solver bytes")
    root.mkdir(parents=True, mode=0o700, exist_ok=False)
    image = build_image(inputs)
    report = dict(study="honest-acceptance/1", sourceManifest=STOCK, solver=SOLVER, image=image,
                  host=[platform.system(), platform.release(), platform.machine()], bootClock=receipt.clock_id().decode(),
                  runner=ledger.digest(Path(__file__).read_bytes()), started=utc(), records=[])
    if repeat_target is not None:
        report["repeatTarget"] = str(Fraction(repeat_target))
    report["runnerSource"] = Path(__file__).read_text()
    for i, (block, target) in enumerate(design):
        grade = grade_id(i, target)
        row = dict(block=block, grade=grade, target=target, started=utc())
        report["records"].append(row)
        print(grade, "starting", flush=True)
        try:
            run_session(root, row, image, inputs, artifact)
        except Exception as exc:
            row["error"] = f"{type(exc).__name__}: {exc}"
            print(grade, row["error"], flush=True)
        row["ended"] = utc()
        pub = root / "ledger/monitor.pub"
        report["publicKey"] = pub.read_text() if pub.exists() else None
        packed = lzma.compress(ledger.encode(report))
        staged = root / "pilot.tmp"
        staged.write_bytes(packed)
        staged.replace(root / "pilot.json.xz")
    return root / "pilot.json.xz"


def replay_report(report, inputs):
    design = schedule(report.get("repeatTarget"))
    if (report["study"] != "honest-acceptance/1" or report["solver"] != SOLVER or report["sourceManifest"] != STOCK
            or [(r["block"], r["target"]) for r in report["records"]] != design):
        raise ValueError("unexpected protocol or incomplete schedule")
    if "runnerSource" in report and ledger.digest(report["runnerSource"].encode()) != report["runner"]:
        raise ValueError("acquisition source digest mismatch")
    totals = {target: Counter() for _, target in design}
    with tempfile.TemporaryDirectory() as tmp:
        pub = Path(tmp) / "monitor.pub"
        if report["publicKey"]:
            pub.write_text(report["publicKey"])
        for i, r in enumerate(report["records"]):
            target = r["target"]
            if r["grade"] != grade_id(i, target):
                raise ValueError("wrong session identity or order")
            if "error" in r:
                label = "unknown"
                if "calibration" in r and len(r.get("direct", [])) == SIZE:
                    check_plan(r["calibration"], inputs, report["image"], target)
                    label = "qualified" if direct_score(r["calibration"], r["direct"])[0] else "unqualified"
                totals[target][f"{label}/error"] += 1
                print(r["grade"], label, r["error"])
                continue
            p, a = r["plan"].encode(), r["archive"].encode()
            plan, archive = json.loads(p), json.loads(a)
            check_plan(plan, inputs, report["image"], target)
            if plan["artifact"] != SOLVER or plan["campaign"] != r["grade"]:
                raise ValueError("signed artifact or campaign mismatch")
            digest = ledger.digest(p)
            paid = ledger.replay(p, bytes.fromhex(r["planSignature"]), a, bytes.fromhex(r["archiveSignature"]),
                                 pub, digest, "docker-quota")
            if paid != r["payout"] or r["audit"] != f"verified reward={paid} manifest_sha256={digest}":
                raise ValueError("Harbor audit mismatch")
            qualified, direct_ratio = direct_score(plan, r["direct"])
            totals[target][("qualified" if qualified else "unqualified") + ("/paid" if paid else "/unpaid")] += 1
            ratios = []
            for c, events in zip(plan["cases"], archive["trials"], strict=True):
                if len(events) != 8 or events[5] != "reply " + c["answer"].encode().hex():
                    break
                start, stop = (int(events[j].split()[2]) for j in (3, 6))
                margin = 2 * plan["allowance"]
                ratios.append(max(0, c["last"] - c["first"] - margin) / max(1, stop - start + margin))
            certified = statistics.geometric_mean(ratios) if len(ratios) == SIZE and min(ratios) > 0 else None
            print(r["grade"], f"direct={direct_ratio:.3f}x certified={certified and round(certified, 3)}x",
                  f"qualified={qualified} paid={paid}")
    for target, counts in sorted(totals.items()):
        paid = counts["qualified/paid"]
        qualified = paid + counts["qualified/unpaid"] + counts["qualified/error"]
        print(f"{target}x: {dict(counts)}; paid among qualified={paid}/{qualified}" if qualified else
              f"{target}x: {dict(counts)}; rate undefined")
    return totals


def replay(path):
    payload = json.loads(lzma.decompress(path.read_bytes()))
    inputs = panel()
    reports = payload["experiments"] if "experiments" in payload else [payload]
    return [replay_report(report, inputs) for report in reports]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    run_cli = actions.add_parser("run", help="collect fresh campaigns with Docker and Harbor")
    run_cli.add_argument("path", type=Path, help="fresh run directory")
    run_cli.add_argument("--target", type=Fraction, help="run three campaigns at one positive rational cutoff")
    actions.add_parser("replay", help="check saved evidence offline").add_argument("path", type=Path)
    args = parser.parse_args()
    replay(run(args.path.resolve(), args.target) if args.action == "run" else args.path)
