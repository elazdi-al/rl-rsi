import argparse
from pathlib import Path

from . import ledger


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
    args = parser.parse_args()
    if args.command == "issue":
        ledger.issue(args.ledger, args.grade, args.image, args.cases, args.threshold, args.denominator)
    elif args.command == "export":
        print(ledger.export(args.ledger, args.grade, args.destination))
    else:
        evidence = [(args.directory / name).read_bytes() for name in ("plan", "plan.sig", "archive", "archive.sig")]
        print(ledger.replay(*evidence, args.public_key, args.expected_sha256))


if __name__ == "__main__":
    main()
