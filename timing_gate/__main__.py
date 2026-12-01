import argparse
import json
import tarfile
from pathlib import Path

from . import ledger


def evidence_files(path):
    names = ("plan", "plan.sig", "archive", "archive.sig")
    if path.is_dir():
        return [(path / name).read_bytes() for name in names]
    with tarfile.open(path, "r:gz") as packed:
        data = {}
        for item in packed:
            if item.name not in names or item.name in data or not item.isfile() or item.size > 8 << 20:
                raise ValueError("unexpected certificate archive entry")
            data[item.name] = packed.extractfile(item).read()
        return [data[name] for name in names]


def main():
    parser = argparse.ArgumentParser(description="Issue a private VF2 campaign or replay its signed payout.")
    commands = parser.add_subparsers(dest="command", required=True)
    issue = commands.add_parser("issue")
    issue.add_argument("ledger", type=Path)
    issue.add_argument("grade")
    issue.add_argument("--image", default="rl-rsi-vf2:1")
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
    audit = commands.add_parser("audit")
    audit.add_argument("ledger", type=Path)
    audit.add_argument("grade")
    audit.add_argument("job", type=Path)
    args = parser.parse_args()
    if args.command == "issue":
        ledger.issue(args.ledger, args.grade, args.image, args.cases, args.threshold, args.denominator)
    elif args.command == "export":
        print(ledger.export(args.ledger, args.grade, args.destination))
    elif args.command == "verify":
        evidence = evidence_files(args.directory)
        print(ledger.replay(*evidence, args.public_key, args.expected_sha256))
    else:
        results = list(args.job.glob("*/result.json"))
        if len(results) != 1:
            raise ValueError("expected exactly one Harbor trial")
        trial = results[0].parent
        destination = args.job / "timing-certificate"
        expected = ledger.export(args.ledger, args.grade, destination)
        evidence = evidence_files(destination)
        verdict = ledger.replay(*evidence, args.ledger / "monitor.pub", expected)
        result = json.loads(results[0].read_bytes())
        if (json.loads(evidence[0])["consumer"] != str(trial.resolve()) or result.get("exception_info")
                or result["verifier_result"]["rewards"] != {"reward": verdict}
                or (trial / "verifier" / "reward.txt").read_text().strip() != str(verdict)):
            raise ValueError("Harbor trial and certificate disagree")
        print(f"verified reward={verdict} manifest_sha256={expected}")


if __name__ == "__main__":
    main()
