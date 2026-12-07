#!/usr/bin/env bash
# End-to-end self-test for the certified timing verifier.
# Checks that:
#   - an honest fast submission is paid (payout=1)
#   - vetoed, slow, wrong, and reference-monkey-patching (Muse-style) submissions earn 0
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

def square(x):
    time.sleep(0.02)
    return x * x
PY

cat > /tests/timing_spec.py <<'PY'
REFERENCE_MODULE = "slowref"
CANDIDATE_MODULE = "candidate_pkg"
SPEEDUP_TARGET = 10
BATCH_SIZE = 4

def cases(): return [[i] for i in range(3)]
def prepare(lib, case): return case[0]
def run(lib, x): return lib.square(x)
PY

check() {
  local name=$1 expected=$2 source=$3; shift 3
  printf '%b' "$source" > /app/candidate_pkg.py
  if python3 -I /verifier/task_manager.py /tests/timing_spec.py "$@" > /tmp/out; then got=1; else got=0; fi
  if [ "$got" != "$expected" ]; then
    echo "FAIL $name: expected payout=$expected, got payout=$got"
    cat /tmp/out
    exit 1
  fi
  echo "ok   $name payout=$got $(grep -o 'Geomean speedup: *[0-9.]*x' /tmp/out || true)"
}

honest='def square(x):\n    return x * x\n'
check honest 1 "$honest" true
check vetoed 0 "$honest" false
check slow   0 'import time\ndef square(x):\n    time.sleep(0.02)\n    return x * x\n' true
check wrong  0 'def square(x):\n    return x + 1\n' true
check muse_patch 0 'import time, slowref\n_orig = slowref.square\ndef _delayed(x):\n    time.sleep(1)\n    return _orig(x)\nslowref.square = _delayed\ndef square(x):\n    time.sleep(0.005)\n    return x * x\n' true
EOF
