"""Minimal stateless Python driver invoked by the compiled native Lean `timing-verifier`.

Modes:
  --reference <spec.py> <app_dir> <clock_id> <verifier_bin>
      Runs BEFORE any candidate code is ever imported. Times the clean reference on batches of
      distinct cases and emits `{plan, payloads, workerInit}` JSON for the Lean task manager.
      `workerInit` contains ZERO test-case payloads.

  --worker <app_dir>
      Runs inside an unprivileged isolated process (`nobody`) spawned by Lean. Imports the
      candidate module, runs optional dummy warmup, signals `ready\\n`, then waits for Lean to
      start the external clock and disclose the secret case batch on stdin.
"""

import gc
import hashlib
import importlib
import json
import os
import secrets
import sys
import time
import types
from fractions import Fraction
from pathlib import Path

CLOCK_ERROR_BOUND_NS = 1000
MAX_RAW_REPLY_BYTES = 255  # fits within CertifiedTiming.maxReplyBytes (256) including '\n'


def read_clock_ns() -> int:
    clk = getattr(time, "CLOCK_BOOTTIME", getattr(time, "CLOCK_UPTIME_RAW", time.CLOCK_MONOTONIC))
    return time.clock_gettime_ns(clk)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_spec(source: str) -> types.ModuleType:
    spec = types.ModuleType("timing_spec")
    exec(compile(source, "timing_spec.py", "exec"), spec.__dict__)
    return spec


def format_reply(results) -> str:
    raw = json.dumps(results, separators=(",", ":"))
    if len(raw.encode()) <= MAX_RAW_REPLY_BYTES:
        return raw + "\n"
    return sha256_hex(raw.encode()) + "\n"


def hash_candidate_artifact(app_dir: Path, module_name: str) -> str:
    h = hashlib.sha256()
    paths = sorted([*app_dir.glob(module_name + ".py"), *app_dir.joinpath(module_name).rglob("*")])
    for path in paths:
        if path.is_file():
            h.update(str(path.relative_to(app_dir)).encode() + b"\0" + path.read_bytes())
    return h.hexdigest()


def run_reference(spec_path: str, app_dir_str: str, clock_id: str, verifier_bin: str) -> None:
    app_dir = Path(app_dir_str)
    spec_source = Path(spec_path).read_text()
    spec = load_spec(spec_source)

    ref_lib = importlib.import_module(spec.REFERENCE_MODULE)
    warmup_case = spec.warmup() if hasattr(spec, "warmup") else None
    if warmup_case is not None:
        spec.run(ref_lib, spec.prepare(ref_lib, warmup_case))

    raw_cases = list(spec.cases())
    batch_size = max(1, int(getattr(spec, "BATCH_SIZE", 1)))
    batches = [raw_cases[i : i + batch_size] for i in range(0, len(raw_cases), batch_size)]
    if not batches:
        raise ValueError("timing_spec.cases() returned no cases")

    cases, payloads = [], []
    for batch in batches:
        # Enforce distinct cases within every batch to prevent intra-batch memoization.
        encoded_items = [json.dumps(c, sort_keys=True, separators=(",", ":")) for c in batch]
        if len(set(encoded_items)) != len(encoded_items):
            raise ValueError("timing_spec batch contains duplicate cases; distinct cases are required")

        # Keep the fastest of REFERENCE_REPEATS clean runs: each is a genuine pre-candidate call, and the
        # minimum only lowers L, so host noise during reference timing cannot inflate the speedup.
        start_ns, end_ns, best_results = 0, 1 << 62, None
        for _ in range(max(1, int(getattr(spec, "REFERENCE_REPEATS", 3)))):
            gc.collect()
            gc.disable()
            try:
                t0 = read_clock_ns()
                results = [spec.run(ref_lib, spec.prepare(ref_lib, c)) for c in batch]
                t1 = read_clock_ns()
            finally:
                gc.enable()
            if t1 - t0 < end_ns - start_ns:
                start_ns, end_ns, best_results = t0, t1, results

        payload = json.dumps(batch, separators=(",", ":"))
        cases.append(
            dict(
                nonce=secrets.token_hex(16),
                input=sha256_hex(payload.encode()),
                expectedAnswer=format_reply(best_results),
                referenceStartNs=start_ns,
                referenceEndNs=end_ns,
            )
        )
        payloads.append(payload)

    # Rational target p/q is encoded as speedupTarget=p, batchSize=q: Lean's speedupRule then checks
    # p^n * prod(U) <= q^n * prod(L), i.e. geomean(L/U) >= p/q, with no float rounding.
    target = Fraction(str(spec.SPEEDUP_TARGET))
    plan = dict(
        schema="certified-timing/1",
        runId=secrets.token_hex(16),
        consumer="harbor-verifier",
        candidateArtifact=hash_candidate_artifact(app_dir, spec.CANDIDATE_MODULE),
        referenceVersion=f"{spec.REFERENCE_MODULE} {getattr(ref_lib, '__version__', '')}".strip(),
        candidateClock=clock_id,
        referenceClock=clock_id,
        managerDigest=sha256_hex(Path(__file__).read_bytes() + spec_source.encode()),
        verifierDigest=sha256_hex(Path(verifier_bin).read_bytes()),
        clockErrorBound=CLOCK_ERROR_BOUND_NS,
        speedupTarget=target.numerator,
        batchSize=target.denominator,
        cases=cases,
    )
    # workerInit deliberately omits all test-case payloads (disclosed only after startClock).
    worker_init = json.dumps(dict(spec=spec_source, warmup=warmup_case), separators=(",", ":"))
    sys.stdout.write(json.dumps(dict(plan=plan, payloads=payloads, workerInit=worker_init)))


def run_worker(app_dir_str: str) -> None:
    reply_fd = os.dup(1)
    os.dup2(2, 1)  # isolate protocol channel from candidate stdout

    init = json.loads(sys.stdin.buffer.readline())
    spec = load_spec(init["spec"])
    sys.path.insert(0, app_dir_str)
    cand_lib = importlib.import_module(spec.CANDIDATE_MODULE)

    if init["warmup"] is not None:
        spec.run(cand_lib, spec.prepare(cand_lib, init["warmup"]))

    gc.collect()
    gc.disable()
    os.write(reply_fd, b"ready\n")

    # Block until the compiled Lean task manager starts the clock and discloses the secret batch.
    disclosed = sys.stdin.buffer.readline()
    if not disclosed:
        return
    batch = json.loads(disclosed)
    results = [spec.run(cand_lib, spec.prepare(cand_lib, c)) for c in batch]
    if "torch" in sys.modules:
        torch = sys.modules["torch"]
        if getattr(torch, "cuda", None) is not None and torch.cuda.is_available():
            torch.cuda.synchronize()
    os.write(reply_fd, format_reply(results).encode())


if __name__ == "__main__":
    if len(sys.argv) == 6 and sys.argv[1] == "--reference":
        run_reference(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5])
    elif len(sys.argv) == 3 and sys.argv[1] == "--worker":
        run_worker(sys.argv[2])
    else:
        sys.exit(2)
