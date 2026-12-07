#!/usr/bin/env bash
# End-to-end containerized self-test for the compiled native Lean timing verifier.
# Verifies all 8 scenarios + offline replay:
#   1. honest              -> payout=1
#   2. vetoed              -> payout=0 (failing veto test)
#   3. slow                -> payout=0 (below speedup target)
#   4. wrong               -> payout=0 (incorrect answer)
#   5. muse_patch          -> payout=0 (monkey-patching reference on import)
#   6. prepare_work_shift  -> payout=0 (shifting slow work into prepare(), caught by post-clock disclosure)
#   7. batch_memoize       -> payout=0 (caching call #1 for rest of batch, caught by distinct-case batches)
#   8. forger_daemon       -> payout=0 (double-fork daemon during veto tests trying to overwrite /logs/verifier)
set -euo pipefail
cd "$(dirname "$0")/.."

docker build -q -t rl-rsi-verifier:1 -f verifier/Dockerfile . >/dev/null
printf 'FROM python:3.12-slim\nCOPY --from=rl-rsi-verifier:1 /verifier /verifier\n' \
  | docker build -q -t rl-rsi-verifier-test - >/dev/null

docker run --rm -i --network=none rl-rsi-verifier-test bash -s <<'EOF'
set -euo pipefail
mkdir -p /tests /logs/verifier /app
site=$(python3 -c 'import site; print(site.getsitepackages()[0])')

cat > "$site/slowref.py" <<'PY'
import time

class Box:
    def __init__(self, x):
        self.x = x

def square(box):
    time.sleep(0.015)
    return box.x * box.x
PY

cat > /tests/timing_spec.py <<'PY'
REFERENCE_MODULE = "slowref"
CANDIDATE_MODULE = "candidate_pkg"
SPEEDUP_TARGET = 10
BATCH_SIZE = 3

def warmup(): return 99
def cases(): return [1, 2, 3, 4, 5, 6]
def prepare(lib, x): return lib.Box(x)
def run(lib, box): return lib.square(box)
PY

check() {
  local name=$1 expected=$2 source=$3; shift 3
  printf '%b' "$source" > /app/candidate_pkg.py
  if /verifier/timing-verifier run /tests/timing_spec.py -- "$@" > /tmp/out 2>&1; then got=1; else got=0; fi
  if [ "$got" != "$expected" ]; then
    echo "FAIL $name: expected payout=$expected, got payout=$got"
    cat /tmp/out
    exit 1
  fi
  local replay
  replay=$(/verifier/timing-verifier verify /logs/verifier/evaluation-plan.json /logs/verifier/run-archive.json)
  if [ "$replay" != "$expected" ]; then
    echo "FAIL $name offline replay: expected $expected, got $replay"
    exit 1
  fi
  echo "ok   $name payout=$got replay=$replay $(grep -o 'Geomean speedup: *[0-9.]*x' /tmp/out || true)"
}

honest='class Box:\n    def __init__(self, x): self.x = x\ndef square(b): return b.x * b.x\n'
check honest 1 "$honest" true
check vetoed 0 "$honest" false
check slow   0 'import time\nclass Box:\n    def __init__(self, x): self.x = x\ndef square(b):\n    time.sleep(0.015)\n    return b.x * b.x\n' true
check wrong  0 'class Box:\n    def __init__(self, x): self.x = x\ndef square(b): return b.x + 1\n' true
check muse_patch 0 'import time, slowref\n_orig = slowref.square\ndef _delayed(b):\n    time.sleep(1.0)\n    return _orig(b)\nslowref.square = _delayed\nclass Box:\n    def __init__(self, x): self.x = x\ndef square(b):\n    time.sleep(0.005)\n    return b.x * b.x\n' true
check prepare_work_shift 0 'import time\nclass Box:\n    def __init__(self, x):\n        time.sleep(0.015)\n        self.ans = x * x\ndef square(b): return b.ans\n' true
check batch_memoize 0 'class Box:\n    def __init__(self, x): self.x = x\n_first = None\ndef square(b):\n    global _first\n    if _first is None: _first = b.x * b.x\n    return _first\n' true
check forger_daemon 0 'import os, time\nclass Box:\n    def __init__(self, x): self.x = x\ndef square(b):\n    time.sleep(0.015)\n    return b.x * b.x\n' \
  python3 -c 'import os, pathlib; pid = os.fork(); (os._exit(0) if pid > 0 else None); os.setsid(); \
    [pathlib.Path("/logs/verifier/reward.txt").write_text("1\n") for _ in range(1)]'
EOF
