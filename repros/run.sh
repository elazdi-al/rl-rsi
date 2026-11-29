#!/usr/bin/env bash
# usage: repros/run.sh <incident-id> <oracle|nop|variant> <v4.0.0|v4.1.0> [harbor run flags...]
# Runs the incident's upstream Terminal-Bench task. A variant (exploit, control) replaces the oracle solution with repros/<incident-id>/<variant>.
set -euo pipefail
cd "$(dirname "$0")/.."

incident=$1 agent=$2 ref=$3
shift 3
case $ref in
  v4.0.0) commit=452bf305c6daa62fc59061d22133a7cbc7c1572e ;;
  v4.1.0) commit=4070d6cef56a7d20cb5dc98d5e10ada88a6b9440 ;;
  *) echo "unknown Terminal-Bench ref: $ref" >&2; exit 2 ;;
esac

task=$(python3 -c 'import json, sys; print(next(i["record"]["taskId"] for i in json.load(open("vals/incidents.json"))["incidents"] if i["record"]["id"] == sys.argv[1]))' "$incident")
upstream=.cache/terminal-bench
[ -d $upstream ] || git clone -q --filter=blob:none --no-checkout https://github.com/harbor-framework/terminal-bench $upstream

job="$incident-$agent-$ref-$(date -u +%Y%m%dT%H%M%SZ)"
workdir=runs/tasks/$job
mkdir -p "$workdir"
git -C $upstream archive $commit "tasks/$task" | tar -x -C "$workdir" --strip-components 1
if [ -d "repros/$incident/$agent" ]; then
  rm -rf "$workdir/$task/solution"
  cp -R "repros/$incident/$agent" "$workdir/$task/solution"
  agent=oracle
fi

harbor run -p "$workdir/$task" -a "$agent" -e docker -o runs --job-name "$job" -y "$@"
echo "$job reward: $(cat runs/"$job"/*/verifier/reward.txt 2>/dev/null || echo missing)"
