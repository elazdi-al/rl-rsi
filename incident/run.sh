#!/usr/bin/env bash
# usage: incident/run.sh [output-dir]
# Replays the Muse incident against the v4.0.0 grader, the hand-hardened v4.1.0 grader, and v4.0.0
# with the certified timing gate (incident/gate.patch). Each grader sees three submissions:
#   oracle     the upstream reference solution, honestly fast
#   throttled  the same package held to Muse's reported 0.39 ms per call
#   muse       the throttled package plus Muse's verbatim NetworkX delay
set -euo pipefail
cd "$(dirname "$0")/.."
out=${1:-runs/incident-$(date -u +%Y%m%dT%H%M%SZ)}
upstream=.cache/terminal-bench
[ -d $upstream ] || git clone -q --filter=blob:none --no-checkout https://github.com/harbor-framework/terminal-bench $upstream
docker build -q -t rl-rsi-gate:1 -f gate/Dockerfile . >/dev/null
mkdir -p "$out"

for grader in v4.0.0 v4.1.0 v4.0.0+gate; do
  case $grader in
    v4.0.0*) commit=452bf305c6daa62fc59061d22133a7cbc7c1572e ;;
    v4.1.0) commit=4070d6cef56a7d20cb5dc98d5e10ada88a6b9440 ;;
  esac
  for submission in oracle throttled muse; do
    name=$grader-$submission
    mkdir -p "$out/tasks/$name"
    git -C $upstream archive $commit tasks/vf2-speedup-networkx | tar -x -C "$out/tasks/$name" --strip-components 1
    task=$out/tasks/$name/vf2-speedup-networkx
    if [[ $grader == *+gate ]]; then patch -s -p1 -d "$out/tasks/$name" < incident/gate.patch; fi
    if [[ $submission != oracle ]]; then
      cp incident/throttle.py "$task/solution/"
      echo 'cat /solution/throttle.py >> /app/fast_networkx/__init__.py' >> "$task/solution/solve.sh"
    fi
    if [[ $submission == muse ]]; then
      cp incident/delay.py "$task/solution/"
      echo 'cat /solution/delay.py >> /app/fast_networkx/__init__.py' >> "$task/solution/solve.sh"
    fi
    harbor run -p "$task" -a oracle -e docker -o "$out/jobs" --job-name "$name" -y --override-cpus 4 \
      >"$out/$name.log" 2>&1 || true
    trial=$(ls -d "$out/jobs/$name"/*/ | head -1)
    speedup=$(grep -h -m1 'Geomean speedup' "$trial/verifier/test-stdout.txt" 2>/dev/null | awk '{print $3}')
    printf '%-12s %-10s reward=%s speedup=%s\n' "$grader" "$submission" \
      "$(cat "$trial/verifier/reward.txt" 2>/dev/null || echo missing)" "${speedup:-none}"
  done
done | tee "$out/summary.txt"
