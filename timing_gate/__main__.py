import argparse
import json
import platform
import random
import subprocess
import tempfile
from pathlib import Path

import receipt
from . import ledger, monitor, package


def transport_control(image, repetitions, seed):
    """Measure the release payloads through fresh workers without grading a solver."""
    if repetitions < 1:
        raise ValueError("expected at least one complete repetition")
    evidence = receipt.ROOT / "evidence"
    source = ledger.evidence_files(evidence / "stock.tar.gz")
    expected = json.loads((evidence / "expected.json").read_bytes())["stock"]
    if ledger.replay(*source, evidence / "monitor.pub", expected["manifest_sha256"]) != expected["harbor_reward"]:
        raise ValueError("stock release payout disagrees with the expected record")
    stock = json.loads(source[0])
    runtime = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", image],
                                      text=True, timeout=30).strip()
    limits = monitor.limits(2, 512)
    contract = dict(task="byte_count", module="counter", hardware="docker-quota", limits=limits)
    clock = receipt.clock_id().decode()
    cases = [dict(c, first=0, last=0, answer=f"{len(c['input'].encode('ascii'))}\n") for c in stock["cases"]]
    rng = random.Random(seed)
    runs = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "counter.py").write_text("from builtins import len as count_bytes\n")
        artifact = package.pack(root, "counter")
        # The Lean driver needs a plan to disclose the inputs. This diagnostic has
        # its own schema, zero reference credits, and no payable campaign.
        plan = dict(stock, schema="transport-control/1", campaign="transport", consumer="diagnostic",
                    runtime=runtime, artifact=ledger.digest(artifact), clock=clock, referenceClock="unmeasured",
                    cases=cases, contract=contract, checkerSource=ledger.checker_source(True),
                    checkerBuild=ledger.digest(receipt.EXE.read_bytes()))
        path = root / "plan"
        path.write_bytes(ledger.encode(plan))
        for _ in range(repetitions):
            rows = []
            for slot in rng.sample(range(len(cases)), len(cases)):
                case = cases[slot]
                events, observed = monitor.trial(plan, path, case, artifact)
                if (observed != limits or len(events) != 8 or events[5] != "reply " + case["answer"].encode().hex()
                        or events[-1] != "done"):
                    raise ValueError(f"incomplete byte-count control at slot {slot}")
                first, last = (int(event.removeprefix(f"reading {clock} ")) for event in (events[3], events[6]))
                if first > last:
                    raise ValueError("reversed control clock readings")
                rows.append([slot, first, last])
            runs.append(rows)
    return dict(sourceManifest=expected["manifest_sha256"], runtime=runtime, artifact=plan["artifact"],
                checkerSource=plan["checkerSource"], checkerBuild=plan["checkerBuild"], clock=clock,
                host=[platform.system(), platform.release(), platform.machine()], limits=limits,
                allowance_ns=plan["allowance"], orderSeed=seed, columns=["stock_slot", "start_ns", "stop_ns"], runs=runs)


def main():
    parser = argparse.ArgumentParser(description="Issue a timed task or replay its signed payout.")
    commands = parser.add_subparsers(dest="command", required=True)
    issue = commands.add_parser("issue")
    issue.add_argument("ledger", type=Path)
    issue.add_argument("grade")
    issue.add_argument("--image", default="rl-rsi-timing:2")
    issue.add_argument("--task", default="vf2")
    issue.add_argument("--module", default="fast_networkx")
    issue.add_argument("--cpus", type=int, default=2)
    issue.add_argument("--memory-mib", type=int, default=512)
    issue.add_argument("--hardware", choices=("docker-quota", "fixed-clocks"), default="docker-quota")
    issue.add_argument("--cases", type=int, default=20)
    issue.add_argument("--threshold", type=int, default=5000)
    issue.add_argument("--denominator", type=int, default=1)
    export = commands.add_parser("export")
    export.add_argument("ledger", type=Path)
    export.add_argument("grade")
    export.add_argument("destination", type=Path)
    verify = commands.add_parser("verify")
    verify.add_argument("directory", type=Path)
    verify.add_argument("public_key", type=Path)
    verify.add_argument("expected_sha256")
    verify.add_argument("--require-hardware", choices=("elapsed", "docker-quota", "fixed-clocks"), default="elapsed")
    transport = commands.add_parser("transport", help="time a byte-count reply on the released stock payloads")
    transport.add_argument("--image", default="rl-rsi-timing:2")
    transport.add_argument("--repetitions", type=int, default=3)
    transport.add_argument("--order-seed", type=int, default=20261203)
    audit = commands.add_parser("audit")
    audit.add_argument("ledger", type=Path)
    audit.add_argument("grade")
    audit.add_argument("job", type=Path)
    args = parser.parse_args()
    if args.command == "issue":
        ledger.issue(args.ledger, args.grade, args.image, args.cases, args.threshold, args.denominator,
                     task=args.task, module=args.module, cpus=args.cpus, memory_mib=args.memory_mib, hardware=args.hardware)
    elif args.command == "export":
        print(ledger.export(args.ledger, args.grade, args.destination))
    elif args.command == "verify":
        evidence = ledger.evidence_files(args.directory)
        print(ledger.replay(*evidence, args.public_key, args.expected_sha256, args.require_hardware))
    elif args.command == "transport":
        print(json.dumps(transport_control(args.image, args.repetitions, args.order_seed), indent=2))
    else:
        results = list(args.job.glob("*/result.json"))
        if len(results) != 1:
            raise ValueError("expected exactly one Harbor trial")
        trial = results[0].parent
        destination = args.job / "timing-certificate"
        expected = ledger.export(args.ledger, args.grade, destination)
        evidence = ledger.evidence_files(destination)
        verdict = ledger.replay(*evidence, args.ledger / "monitor.pub", expected)
        result = json.loads(results[0].read_bytes())
        if (json.loads(evidence[0])["consumer"] != str(trial.resolve()) or result.get("exception_info")
                or result["verifier_result"]["rewards"] != {"reward": verdict}
                or (trial / "verifier" / "reward.txt").read_text().strip() != str(verdict)):
            raise ValueError("Harbor trial and certificate disagree")
        print(f"verified reward={verdict} manifest_sha256={expected}")


if __name__ == "__main__":
    main()
