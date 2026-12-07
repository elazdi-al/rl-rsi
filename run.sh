#!/usr/bin/env bash
# usage: ./run.sh <task> <oracle|nop|solution> <v4.0.0|v4.1.0> [harbor run flags...]
# Runs a Terminal-Bench task with Harbor. A solution in tasks/<task>/<solution>/ replaces the upstream one and runs as the oracle.
set -euo pipefail
cd "$(dirname "$0")"

certified=false
if [[ ${1:-} == --certified-timing ]]; then
  shift
  if [[ $# -lt 4 || $1 != vf2-speedup-networkx || $3 != v4.1.0 ]]; then
    echo 'usage: ./run.sh --certified-timing vf2-speedup-networkx AGENT v4.1.0 GRADE_ID [issue options]' >&2
    exit 2
  fi
  certified=true
  grade=$4
fi
task=$1 agent=$2 release=$3
shift 3
case $release in
  v4.0.0) commit=452bf305c6daa62fc59061d22133a7cbc7c1572e ;;
  v4.1.0) commit=4070d6cef56a7d20cb5dc98d5e10ada88a6b9440 ;;
  *) echo "unknown Terminal-Bench release: $release" >&2; exit 2 ;;
esac

upstream=.cache/terminal-bench
[ -d $upstream ] || git clone -q --filter=blob:none --no-checkout https://github.com/harbor-framework/terminal-bench $upstream

job="$task-$agent-$release-$(date -u +%Y%m%dT%H%M%SZ)"
if $certified; then
  mkdir -p runs/tasks
  dir=$(mktemp -d "runs/tasks/$job-XXXXXXXX")
  job=${dir##*/}
else
  dir=runs/tasks/$job
  mkdir -p "$dir"
fi
git -C $upstream archive $commit "tasks/$task" | tar -x -C "$dir" --strip-components 1
if [ -d "tasks/$task/$agent" ]; then
  rm -rf "$dir/$task/solution"
  cp -R "tasks/$task/$agent" "$dir/$task/solution"
  agent=oracle
fi

if $certified; then
  ledger=${RL_RSI_LEDGER:-"$HOME/.local/state/rl-rsi/timing"}
  shift  # grade ID, followed by issuance options
  (cd lean && lake build receipt)
  docker build -q -t rl-rsi-timing:2 timing_gate/image
  python3 -m timing_gate issue "$ledger" "$grade" "$@"
  # Harbor parses verifier kwargs as JSON. Preserve IDs such as "101" exactly.
  grade_arg=$(python3 -c 'import json, sys; print(json.dumps(sys.argv[1]))' "$grade")
  PYTHONPATH="$PWD" harbor run -p "$dir/$task" -a "$agent" -e docker -o runs --job-name "$job" -y \
    --verifier timing_gate.harbor:CertifiedTiming --verifier-kwarg "ledger_dir=$ledger" --verifier-kwarg "grade=$grade_arg"
  python3 -m timing_gate audit "$ledger" "$grade" "runs/$job"
else
  harbor run -p "$dir/$task" -a "$agent" -e docker -o runs --job-name "$job" -y "$@"
fi
echo "$job reward: $(cat runs/"$job"/*/verifier/reward.txt 2>/dev/null || echo missing)"
