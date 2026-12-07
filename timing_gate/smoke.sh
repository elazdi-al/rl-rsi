#!/usr/bin/env bash
# Run the positive control under the same Harbor verifier, then assert its signed payout.
set -euo pipefail
cd "$(dirname "$0")/.."
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
chmod 700 "$work"
(cd lean && lake build receipt)
docker build -q -t rl-rsi-timing:2 timing_gate/image
TIMING_LIVE_DOCKER=1 python3 -m unittest -v timing_gate.test_ledger.LiveTask
python3 -m timing_gate issue "$work/ledger" positive --cases 2 --threshold 1 --denominator 100
PYTHONPATH="$PWD" harbor run -p fixtures/harbor-vf2 -a oracle -e docker -o "$work/jobs" -y \
    --job-name smoke --verifier timing_gate.harbor:CertifiedTiming \
    --verifier-kwarg "ledger_dir=$work/ledger" --verifier-kwarg grade=positive
audit=$(python3 -m timing_gate audit "$work/ledger" positive "$work/jobs/smoke")
echo "$audit"
[[ "$audit" == "verified reward=1 "* ]]
