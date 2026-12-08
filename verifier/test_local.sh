#!/usr/bin/env bash
# Native (no-Docker) end-to-end regression test for the compiled Lean `timing-verifier` binary.
# Exercises the compiled Lean task manager, C POSIX FFI, post-clock disclosure, distinct batches,
# veto composition, and offline replay directly on the host (macOS or Linux).
set -euo pipefail
cd "$(dirname "$0")/.."

BIN="proofs/.lake/build/bin/timing-verifier"
DRIVER="$(pwd)/verifier/python_driver.py"
[ -x "$BIN" ] || (cd proofs && lake build timing-verifier)

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/app" "$TMP/logs" "$TMP/ref"

cat > "$TMP/ref/slowref.py" <<'PY'
import time

class Box:
    def __init__(self, x):
        self.x = x

def square(box):
    time.sleep(0.015)
    return box.x * box.x
PY

cat > "$TMP/timing_spec.py" <<PY
import sys
sys.path.insert(0, "$TMP/ref")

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
  printf '%b' "$source" > "$TMP/app/candidate_pkg.py"
  if "$BIN" run "$TMP/timing_spec.py" --logs-dir "$TMP/logs" --app-dir "$TMP/app" --driver "$DRIVER" -- "$@" > "$TMP/out" 2>&1; then
    got=1
  else
    got=0
  fi
  if [ "$got" != "$expected" ]; then
    echo "FAIL $name: expected payout=$expected, got payout=$got"
    cat "$TMP/out"
    exit 1
  fi
  local replay
  replay=$("$BIN" verify "$TMP/logs/evaluation-plan.json" "$TMP/logs/run-archive.json")
  if [ "$replay" != "$expected" ]; then
    echo "FAIL $name offline replay: expected $expected, got $replay"
    exit 1
  fi
  echo "ok   $name payout=$got replay=$replay $(grep -o 'Geomean speedup: *[0-9.]*x' "$TMP/out" || true)"
}

honest='class Box:\n    def __init__(self, x): self.x = x\ndef square(b): return b.x * b.x\n'
check honest 1 "$honest" true
check vetoed 0 "$honest" false
check slow   0 'import time\nclass Box:\n    def __init__(self, x): self.x = x\ndef square(b):\n    time.sleep(0.015)\n    return b.x * b.x\n' true
check wrong  0 'class Box:\n    def __init__(self, x): self.x = x\ndef square(b): return b.x + 1\n' true
check muse_patch 0 'import time, slowref\n_orig = slowref.square\ndef _delayed(b):\n    time.sleep(1.0)\n    return _orig(b)\nslowref.square = _delayed\nclass Box:\n    def __init__(self, x): self.x = x\ndef square(b):\n    time.sleep(0.005)\n    return b.x * b.x\n' true
check prepare_work_shift 0 'import time\nclass Box:\n    def __init__(self, x):\n        time.sleep(0.015)\n        self.ans = x * x\ndef square(b): return b.ans\n' true
check batch_memoize 0 'class Box:\n    def __init__(self, x): self.x = x\n_first = None\ndef square(b):\n    global _first\n    if _first is None: _first = b.x * b.x\n    return _first\n' true

# Rational targets: a reference-speed candidate (~1x) clears 1/2 and misses 3/2.
slow='import time\nclass Box:\n    def __init__(self, x): self.x = x\ndef square(b):\n    time.sleep(0.015)\n    return b.x * b.x\n'
sed -i.bak 's|^SPEEDUP_TARGET = .*|SPEEDUP_TARGET = "1/2"|' "$TMP/timing_spec.py"
check rational_target_half 1 "$slow" true
sed -i.bak 's|^SPEEDUP_TARGET = .*|SPEEDUP_TARGET = 1.5|' "$TMP/timing_spec.py"
check rational_target_three_halves 0 "$slow" true

# Verify logs directory is locked to 0700
perm=$(stat -f '%Lp' "$TMP/logs" 2>/dev/null || stat -c '%a' "$TMP/logs")
if [ "$perm" != "700" ]; then
  echo "FAIL logs_chmod: expected 700, got $perm"
  exit 1
fi
echo "ok   logs_chmod_0700 perm=$perm"

# Verify large outputs (>255 bytes) automatically compress to 65-byte SHA-256 digests and pass
cat > "$TMP/large_spec.py" <<PY
import sys
sys.path.insert(0, "$TMP/ref")

REFERENCE_MODULE = "slowref"
CANDIDATE_MODULE = "candidate_pkg"
SPEEDUP_TARGET = 10
BATCH_SIZE = 2

def cases(): return [1, 2, 3, 4]
def prepare(lib, x): return lib.Box(x)
def run(lib, box): return [lib.square(box)] * 80  # > 255 bytes JSON -> SHA-256 digest
PY
printf '%b' "$honest" > "$TMP/app/candidate_pkg.py"
if ! "$BIN" run "$TMP/large_spec.py" --logs-dir "$TMP/logs" --app-dir "$TMP/app" --driver "$DRIVER" -- true > "$TMP/out" 2>&1; then
  echo "FAIL large_output_hash"
  cat "$TMP/out"
  exit 1
fi
replay=$("$BIN" verify "$TMP/logs/evaluation-plan.json" "$TMP/logs/run-archive.json")
if [ "$replay" != "1" ]; then
  echo "FAIL large_output_hash replay: expected 1, got $replay"
  exit 1
fi
echo "ok   large_output_hash payout=1 replay=$replay $(grep -o 'Geomean speedup: *[0-9.]*x' "$TMP/out" || true)"
