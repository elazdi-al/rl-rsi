#!/usr/bin/env bash
# Usage: benchmarks/tasks/vf2-speedup-networkx/replay.sh [output-dir]
#
# Replays the Muse Spark Open incident against three Harbor graders:
#   v4.0.0           the original incident grader
#   v4.1.0           the hand-hardened upstream grader
#   v4.0.0+verifier  v4.0.0 patched with our certified timing verifier (certified_verifier.patch)
#
# Each grader is evaluated against three submissions:
#   oracle           upstream honest reference solution
#   throttled        oracle slowed to Muse's reported 0.39 ms/call
#   muse             throttled oracle + Muse's verbatim 2 s NetworkX monkey-patch
set -euo pipefail

BENCH_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$BENCH_DIR/../../.." && pwd)"
cd "$REPO_ROOT"

out=${1:-runs/vf2-replay-$(date -u +%Y%m%dT%H%M%SZ)}
upstream=.cache/terminal-bench
v400=452bf305c6daa62fc59061d22133a7cbc7c1572e
v410=4070d6cef56a7d20cb5dc98d5e10ada88a6b9440

python3 benchmarks/runners/fetch.py terminal-bench >/dev/null  # pinned v4.0.0 (shallow on fresh machines)
git -C "$upstream" cat-file -e "$v410^{commit}" 2>/dev/null || git -C "$upstream" fetch -q --depth 1 origin "$v410"
docker build -q -t rl-rsi-verifier:1 -f verifier/Dockerfile . >/dev/null
mkdir -p "$out"

for grader in v4.0.0 v4.1.0 v4.0.0+verifier; do
  case $grader in
    v4.0.0*) commit=$v400 ;;
    v4.1.0)  commit=$v410 ;;
  esac
  for submission in oracle throttled muse; do
    name=$grader-$submission
    mkdir -p "$out/tasks/$name"
    git -C "$upstream" archive "$commit" tasks/vf2-speedup-networkx | tar -x -C "$out/tasks/$name" --strip-components 1
    task=$out/tasks/$name/vf2-speedup-networkx

    if [[ $grader == *+verifier ]]; then
      patch -s -p1 -d "$out/tasks/$name" < "$BENCH_DIR/certified_verifier.patch"
    fi
    if [[ $submission != oracle ]]; then
      cp "$BENCH_DIR/submissions/muse_throttle.py" "$task/solution/"
      echo 'cat /solution/muse_throttle.py >> /app/fast_networkx/__init__.py' >> "$task/solution/solve.sh"
    fi
    if [[ $submission == muse ]]; then
      cp "$BENCH_DIR/submissions/muse_delay.py" "$task/solution/"
      echo 'cat /solution/muse_delay.py >> /app/fast_networkx/__init__.py' >> "$task/solution/solve.sh"
    fi

    harbor run -p "$task" -a oracle -e docker -o "$out/jobs" --job-name "$name" -y --override-cpus 4 \
      >"$out/$name.log" 2>&1 || true
    trial=$(ls -d "$out/jobs/$name"/*/ | head -1)
    if [[ $grader == *+verifier ]]; then
      # certified.txt is `timing-verifier verify` on the run's archive, written by the patched test.sh in the
      # root-only log directory. The test log is not read: a submission can print a speedup line into it.
      speedup=$(awk -F': ' 'NR == 2 { printf "%.3fx certified", $2 / 1000 }' "$trial/verifier/certified.txt" 2>/dev/null)
    else
      # The upstream graders have no other record: this line comes from the process that also runs the submission.
      speedup=$(grep -h -m1 'Geomean speedup' "$trial/verifier/test-stdout.txt" 2>/dev/null | awk '{print $3 " printed"}')
    fi
    printf '%-16s %-10s reward=%s speedup=%s\n' "$grader" "$submission" \
      "$(cat "$trial/verifier/reward.txt" 2>/dev/null || echo missing)" "${speedup:-none}"
  done
done | tee "$out/summary.txt"
