"""Trusted stateless Python driver invoked by the compiled native Lean `timing-verifier`.

A timing spec defines REFERENCE_MODULE, CANDIDATE_MODULE, `cases()`, `prepare(lib, case)`, `run(lib, state)`,
and exactly one rule: SPEEDUP_TARGET (geometric-mean speedup, an integer, decimal or "P/Q" string) or DEADLINE_NS
(every timed batch within that many nanoseconds). Optional: BATCH_SIZE (1), REFERENCE_REPEATS (2),
READY_TIMEOUT_MS (120000), REPLY_TIMEOUT_MS (60000, or the deadline plus one second), REVEAL_TIMEOUT_MS (60000),
MAX_REVEAL_BYTES (64 MiB), `warmup()`, and two correctness hooks:

  encode(output) -> bytes                                   default: compact JSON
  check(case, reference_bytes, candidate_bytes) -> bool     default: byte equality

`encode` runs inside the timed region on both sides. `check` runs only in the checker and must parse the
candidate bytes with a safe decoder (no pickle, no eval).

Modes:
  --reference <spec.py> <app_dir> <logs_dir> <verifier_bin> <manager_fields_json>
      Runs before any candidate code is imported. Times the reference region (payload bytes in, encoded
      output bytes out) REFERENCE_REPEATS times on each batch of distinct cases with a clock that does not
      count suspend, stores `case-<i>.json` and `reference-<i>.bin` in the root-only log directory, and emits
      `{plan, workerInit}`. `workerInit` holds no case payload. `manager_fields_json` holds the plan fields
      the manager decides (clock identities, clock model, resource envelope).

  --post <spec.py> <logs_dir> <case_count>
      Runs after the candidate trials. Times the reference region once more on each stored batch and emits
      the readings. The certified reference bound is the minimum over all runs, so these can only lower it.

  --worker <app_dir>
      Runs unprivileged and sandboxed. Imports the candidate, warms up, writes `ready\\n`, waits for the
      manager to start the clock and disclose a batch, replies with the SHA-256 commitment of its encoded
      output, then reveals the output itself (8-byte big-endian length, then the bytes).

  --check <spec.py> <logs_dir> <commitment | -> ...
      The trusted checker. Never imports reference or candidate code. For case i it accepts iff the revealed
      bytes in `reveal-<i>.bin` hash to the commitment and every item passes the spec's `check` against the
      stored reference output.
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

REFERENCE_CLOCK = getattr(time, "CLOCK_UPTIME_RAW", time.CLOCK_MONOTONIC)  # neither counts suspend


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_spec(source: str) -> types.ModuleType:
    spec = types.ModuleType("timing_spec")
    exec(compile(source, "timing_spec.py", "exec"), spec.__dict__)
    return spec


def claim_stdout() -> int:
    """Keeps the protocol channel private: returns a duplicate of fd 1 and points fd 1 at stderr."""
    channel = os.dup(1)
    os.dup2(2, 1)
    return channel


def write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def pack(items: list[bytes]) -> bytes:
    return b"".join(len(item).to_bytes(8, "big") + item for item in items)


def unpack(frame: bytes) -> list[bytes]:
    items, at = [], 0
    while at < len(frame):
        end = at + 8 + int.from_bytes(frame[at:at + 8], "big")
        if at + 8 > len(frame) or end > len(frame):
            raise ValueError("malformed output frame")
        items.append(frame[at + 8:end])
        at = end
    return items


def run_region(spec, lib, payload: bytes) -> bytes:
    """The timed region, the same code for reference and candidate: payload bytes in, output frame out."""
    encode = getattr(spec, "encode", lambda output: json.dumps(output, separators=(",", ":")).encode())
    return pack([bytes(encode(spec.run(lib, spec.prepare(lib, case)))) for case in json.loads(payload)])


def load_reference(spec):
    ref_lib = importlib.import_module(spec.REFERENCE_MODULE)
    warmup_case = spec.warmup() if hasattr(spec, "warmup") else None
    if warmup_case is not None:
        run_region(spec, ref_lib, json.dumps([warmup_case]).encode())
    return ref_lib, warmup_case


def time_reference(spec, ref_lib, payload: bytes) -> tuple[dict, bytes]:
    gc.collect()
    gc.disable()
    try:
        t0 = time.clock_gettime_ns(REFERENCE_CLOCK)
        frame = run_region(spec, ref_lib, payload)
        t1 = time.clock_gettime_ns(REFERENCE_CLOCK)
    finally:
        gc.enable()
    return dict(startReading=t0, endReading=t1), frame


def hash_candidate_artifact(app_dir: Path, module_name: str) -> str:
    h = hashlib.sha256()
    paths = sorted([*app_dir.glob(module_name + ".py"), *app_dir.joinpath(module_name).rglob("*")])
    for path in paths:
        if path.is_file():
            h.update(str(path.relative_to(app_dir)).encode() + b"\0" + path.read_bytes())
    return h.hexdigest()


def run_reference(spec_path: str, app_dir_str: str, logs_dir_str: str, verifier_bin: str, manager_fields: str) -> None:
    out = claim_stdout()
    os.umask(0o077)
    app_dir, logs_dir = Path(app_dir_str), Path(logs_dir_str)
    spec_source = Path(spec_path).read_text()
    spec = load_spec(spec_source)
    has_deadline = hasattr(spec, "DEADLINE_NS")
    if has_deadline == hasattr(spec, "SPEEDUP_TARGET"):
        raise ValueError("timing_spec must define exactly one of SPEEDUP_TARGET and DEADLINE_NS")
    # Rational target p/q: Lean's speedupRule checks p^n * prod(U) <= q^n * prod(L), i.e. geomean(L/U) >= p/q,
    # with no float rounding.
    target = Fraction(0) if has_deadline else Fraction(str(spec.SPEEDUP_TARGET))
    deadline_ns = int(spec.DEADLINE_NS) if has_deadline else 0
    artifact = hash_candidate_artifact(app_dir, spec.CANDIDATE_MODULE)

    ref_lib, warmup_case = load_reference(spec)

    raw_cases = list(spec.cases())
    batch_size = max(1, int(getattr(spec, "BATCH_SIZE", 1)))
    batches = [raw_cases[i : i + batch_size] for i in range(0, len(raw_cases), batch_size)]
    if not batches:
        raise ValueError("timing_spec.cases() returned no cases")

    cases = []
    for index, batch in enumerate(batches):
        # Enforce distinct cases within every batch to prevent intra-batch memoization.
        encoded_items = [json.dumps(c, sort_keys=True, separators=(",", ":")) for c in batch]
        if len(set(encoded_items)) != len(encoded_items):
            raise ValueError("timing_spec batch contains duplicate cases; distinct cases are required")
        payload = json.dumps(batch, separators=(",", ":")).encode()

        # Every run is recorded and the verifier takes the minimum bound, so host noise during reference
        # timing cannot inflate the speedup. The first run's output is the stored reference output.
        timed = [time_reference(spec, ref_lib, payload) for _ in range(max(1, int(getattr(spec, "REFERENCE_REPEATS", 2))))]
        (logs_dir / f"case-{index}.json").write_bytes(payload)
        (logs_dir / f"reference-{index}.bin").write_bytes(timed[0][1])
        cases.append(
            dict(
                nonce=secrets.token_hex(16),
                input=sha256_hex(payload),
                referenceDigest=sha256_hex(timed[0][1]),
                referenceRuns=[run for run, _ in timed],
            )
        )

    plan = dict(
        schema="certified-timing/2",
        runId=secrets.token_hex(16),
        consumer="harbor-verifier",
        candidateArtifact=artifact,
        referenceVersion=f"{spec.REFERENCE_MODULE} {getattr(ref_lib, '__version__', '')}".strip(),
        **json.loads(manager_fields),
        managerDigest=sha256_hex(Path(__file__).read_bytes() + spec_source.encode()),
        verifierDigest=sha256_hex(Path(verifier_bin).read_bytes()),
        rule="deadline" if has_deadline else "speedup",
        speedupNum=target.numerator,
        speedupDen=target.denominator,
        deadlineNs=deadline_ns,
        readyTimeoutMs=int(getattr(spec, "READY_TIMEOUT_MS", 120_000)),
        replyTimeoutMs=int(getattr(spec, "REPLY_TIMEOUT_MS", deadline_ns // 10**6 + 1000 if has_deadline else 60_000)),
        revealTimeoutMs=int(getattr(spec, "REVEAL_TIMEOUT_MS", 60_000)),
        maxRevealBytes=int(getattr(spec, "MAX_REVEAL_BYTES", 1 << 26)),
        cases=cases,
    )
    worker_init = json.dumps(dict(spec=spec_source, warmup=warmup_case), separators=(",", ":"))
    write_all(out, json.dumps(dict(plan=plan, workerInit=worker_init)).encode())


def run_post(spec_path: str, logs_dir_str: str, case_count: str) -> None:
    out = claim_stdout()
    spec = load_spec(Path(spec_path).read_text())
    ref_lib, _ = load_reference(spec)
    runs = [
        [time_reference(spec, ref_lib, Path(logs_dir_str, f"case-{index}.json").read_bytes())[0]]
        for index in range(int(case_count))
    ]
    write_all(out, json.dumps(runs).encode())


def run_worker(app_dir_str: str) -> None:
    reply_fd = claim_stdout()

    init = json.loads(sys.stdin.buffer.readline())
    spec = load_spec(init["spec"])
    sys.path.insert(0, app_dir_str)
    cand_lib = importlib.import_module(spec.CANDIDATE_MODULE)

    if init["warmup"] is not None:
        run_region(spec, cand_lib, json.dumps([init["warmup"]]).encode())

    gc.collect()
    gc.disable()
    os.write(reply_fd, b"ready\n")

    # Block until the manager starts the clock and discloses the batch.
    disclosed = sys.stdin.buffer.readline()
    if not disclosed:
        return
    frame = run_region(spec, cand_lib, disclosed)
    os.write(reply_fd, sha256_hex(frame).encode() + b"\n")
    write_all(reply_fd, len(frame).to_bytes(8, "big") + frame)


def run_check(spec_path: str, logs_dir_str: str, commitments: list[str]) -> None:
    out = claim_stdout()
    logs_dir = Path(logs_dir_str)
    spec = load_spec(Path(spec_path).read_text())
    check = getattr(spec, "check", lambda case, reference, candidate: reference == candidate)

    verdicts = []
    for index, commitment in enumerate(commitments):
        batch = json.loads((logs_dir / f"case-{index}.json").read_bytes())
        reference = unpack((logs_dir / f"reference-{index}.bin").read_bytes())

        def accepted(frame: bytes) -> bool:
            try:
                outputs = unpack(frame)
                return len(outputs) == len(batch) and all(
                    check(c, r, o) == True for c, r, o in zip(batch, reference, outputs)  # noqa: E712
                )
            except Exception:
                return False

        reveal = (logs_dir / f"reveal-{index}.bin").read_bytes() if commitment != "-" else b""
        verdicts.append(
            dict(
                accept=commitment != "-" and sha256_hex(reveal) == commitment and accepted(reveal),
                referenceAccept=accepted(pack(reference)),
            )
        )
    write_all(out, json.dumps(verdicts).encode())


if __name__ == "__main__":
    mode, args = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("", [])
    if mode == "--reference" and len(args) == 5:
        run_reference(*args)
    elif mode == "--post" and len(args) == 3:
        run_post(*args)
    elif mode == "--worker" and len(args) == 1:
        run_worker(*args)
    elif mode == "--check" and len(args) >= 2:
        run_check(args[0], args[1], args[2:])
    else:
        sys.exit(2)
