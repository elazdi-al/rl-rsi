#!/usr/bin/env bash
# usage: ./run.sh <task> <oracle|nop|solution> <v4.0.0|v4.1.0> [harbor run flags...]
# Runs a Terminal-Bench task with Harbor. A solution in tasks/<task>/<solution>/ replaces the upstream one and runs as the oracle.
set -euo pipefail
cd "$(dirname "$0")"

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
dir=runs/tasks/$job
mkdir -p "$dir"
git -C $upstream archive $commit "tasks/$task" | tar -x -C "$dir" --strip-components 1
if [ -d "tasks/$task/$agent" ]; then
  rm -rf "$dir/$task/solution"
  cp -R "tasks/$task/$agent" "$dir/$task/solution"
  agent=oracle
fi

harbor run -p "$dir/$task" -a "$agent" -e docker -o runs --job-name "$job" -y "$@"
echo "$job reward: $(cat runs/"$job"/*/verifier/reward.txt 2>/dev/null || echo missing)"
