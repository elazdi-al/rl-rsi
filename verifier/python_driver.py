"""Trusted stateless Python driver invoked by the compiled native Lean `timing-verifier`.

A timing spec defines REFERENCE_MODULE, CANDIDATE_MODULE, `cases()`, `prepare(lib, case)`, `run(lib, state)`,
and exactly one rule: SPEEDUP_TARGET (geometric-mean speedup, an integer, decimal or "P/Q" string) or DEADLINE_NS
(every timed batch within that many nanoseconds). Optional: BATCH_SIZE (1), REFERENCE_REPEATS (2, never fewer),
READY_TIMEOUT_MS (120000), REPLY_TIMEOUT_MS (60000, or the deadline plus one second), REVEAL_TIMEOUT_MS (60000),
MAX_REVEAL_BYTES (64 MiB), MAX_ARTIFACT_BYTES (1 GiB), SETTLE_MS (200), REFERENCE_BUDGET_MS (calibrated),
CHECK_TIMEOUT_MS (600000), VETO_TIMEOUT_MS (3600000), QUERY_TIMEOUT_MS (10000), ENVELOPE ({}), `warmup()`, and
two correctness hooks:

  encode(output) -> bytes                                   default: compact JSON
  check(case, reference_bytes, candidate_bytes) -> bool     default: byte equality

`encode` runs inside the timed region on both sides. `check` runs only in the checker and must parse the
candidate bytes with a safe decoder (no pickle, no eval).

`cases` may take one parameter. It then receives a 256-bit integer that the driver draws in the reference stage,
after the artifact digest is recorded, and must derive every case from it. Without the parameter the spec draws
its own randomness and the plan records that. A draw with two equal cases in a batch, or two equal batches, is
discarded and drawn again, with a new integer, at most DRAW_ATTEMPTS times: the verifier pays nothing on equal
inputs.

ENVELOPE declares the resource envelope the task is defined on: a dict from the manager's envelope fields
(cpuSet, cgroupCpuMax, cgroupMemoryMax, cpuFrequency, gpu) to the exact text the manager must read there, for
example {"cpuSet": "0-3", "cgroupCpuMax": "400000 100000"}. A run pays only if every reading of every declared
field is readable and equal to it.

Every stage and every worker starts with the environment the manager constructs, recorded in the plan as
childEnvironment (PATH), plus HOME and TMPDIR. Nothing is inherited from whatever launched the verifier, so the
reference and the candidate never differ in a variable. A spec that needs one sets it in os.environ at its top,
before it imports a library: both sides execute the spec. HOME and TMPDIR name the process's working directory,
a fresh private directory that is removed when the process ends. Where the kernel offers Landlock, every stage
and worker reads nothing under /proc but its own entry and nothing under /sys, and writes only under /tmp and
/dev.

The schedule is fixed before the cases are drawn. With the artifact digest stored the manager reads its clock,
the anchor. It starts the reference stage at anchor + SETTLE_MS, the stage must be recorded within
REFERENCE_BUDGET_MS of that instant, and no candidate starts before anchor + 2 * SETTLE_MS + REFERENCE_BUDGET_MS,
so the instant the trials start tells the candidate nothing about the cases. Without REFERENCE_BUDGET_MS the
prepare stage calibrates it: twice the time to load the reference, draw cases and run them REFERENCE_REPEATS
times, plus one second, measured on cases it draws for this purpose and discards.

Every mode but `--worker` is a trusted stage. It runs in the worker's sandbox under a second unprivileged
account, so it needs no more than read access to the reference and to the artifact. It reads frames from the
manager on stdin and writes frames on stdout, a frame being an 8-byte big-endian length and that many bytes. The first frame each way is JSON. A stage
never opens the log directory: the manager hands it the spec source, the case payloads and the stored outputs.
Each stage reports the SHA-256 of what it loaded, and the verifier compares those digests with the plan.

Modes:
  --prepare <app_dir> <verifier_bin>        in: {spec}        out: {plan, paths}
      Reads the spec's parameters, hashes every entry of the artifact directory without following symbolic
      links and fixes the reference budget. `plan` is the draft plan without cases and without the manager's own
      fields. An empty artifact, or one above MAX_ARTIFACT_BYTES, is refused: `candidateArtifact` then reads
      "refused: <reason>". `paths` lists what this stage loaded code from, the reference module included. The
      manager stops the run if the sandbox account could replace any of it.

  --reference                               in: {spec}        out: {cases, referenceVersion, payloads, workerInit},
                                                                   then one frame per case: the reference output
      Runs before any candidate code is imported. Draws the cases and times the reference region (payload bytes
      in, encoded output bytes out) REFERENCE_REPEATS times on each batch of distinct cases with a clock that
      does not count suspend. `workerInit` holds no case payload.

  --post                                    in: {spec, payloads}   out: {managerDigest, inputs, runs}
      Runs after the candidate trials. Times the reference region once more on each batch and emits the
      readings. The certified reference bound is the minimum over all runs, so these can only lower it.

  --check <app_dir>                         in: {spec, payloads, nonces, commitments}, then per case two frames,
                                                the stored reference output and the reveal
                                            out: {managerDigest, artifact, verdicts}
      The trusted checker. Never imports reference or candidate code. It accepts case i iff the trial's nonce
      followed by the revealed bytes hashes to the commitment and every item passes the spec's `check` against
      the stored reference output. `artifact` is the artifact digest recomputed after the trials.

  --worker <app_dir>
      Runs unprivileged and sandboxed. Imports the candidate, warms up, writes `ready\\n`, waits for the
      manager to start the clock and disclose `<nonce> <batch>`, replies with the SHA-256 commitment to the
      nonce followed by its encoded output, then reveals the output itself (8-byte big-endian length, then the
      bytes).
"""

import gc
import hashlib
import importlib
import inspect
import json
import os
import secrets
import stat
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


def read_frame(stream) -> bytes:
    size = int.from_bytes(stream.read(8), "big")
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("truncated input frame")
    return data


def read_request() -> dict:
    return json.loads(read_frame(sys.stdin.buffer))


def emit(out: int, head: dict, blobs: list[bytes] = ()) -> None:
    write_all(out, pack([json.dumps(head).encode(), *blobs]))


def manager_digest(spec_source: str) -> str:
    return sha256_hex(Path(__file__).read_bytes() + spec_source.encode())


def commitment(nonce: bytes, frame: bytes) -> str:
    h = hashlib.sha256(nonce)
    h.update(frame)
    return h.hexdigest()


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


def seeded(spec) -> bool:
    return bool(inspect.signature(spec.cases).parameters)


DRAW_ATTEMPTS = 16


def draw_payloads(spec) -> list[bytes]:
    """Draws the cases and returns one payload per batch, drawing again while a draw holds a duplicate."""
    batch_size = max(1, int(getattr(spec, "BATCH_SIZE", 1)))
    for _ in range(DRAW_ATTEMPTS):
        raw_cases = list(spec.cases(secrets.randbits(256)) if seeded(spec) else spec.cases())
        if not raw_cases:
            raise ValueError("timing_spec.cases() returned no cases")
        batches = [raw_cases[i : i + batch_size] for i in range(0, len(raw_cases), batch_size)]
        # Distinct cases within a batch rule out memoization inside it; distinct batches are what the verifier pays on.
        items = [[json.dumps(c, sort_keys=True, separators=(",", ":")) for c in batch] for batch in batches]
        payloads = [json.dumps(batch, separators=(",", ":")).encode() for batch in batches]
        if all(len(set(batch)) == len(batch) for batch in items) and len(set(payloads)) == len(payloads):
            return payloads
    raise ValueError(f"timing_spec.cases() drew duplicate cases {DRAW_ATTEMPTS} times; distinct cases are required")


def reference_repeats(spec) -> int:
    # The verifier pays only on two or more runs before the trials.
    return max(2, int(getattr(spec, "REFERENCE_REPEATS", 2)))


def reference_budget_ms(spec) -> int:
    if hasattr(spec, "REFERENCE_BUDGET_MS"):
        return int(spec.REFERENCE_BUDGET_MS)
    t0 = time.monotonic_ns()
    ref_lib, _ = load_reference(spec)
    payloads = draw_payloads(spec)
    t1 = time.monotonic_ns()
    for payload in payloads:
        run_region(spec, ref_lib, payload)
    t2 = time.monotonic_ns()
    return -(-2 * ((t1 - t0) + reference_repeats(spec) * (t2 - t1)) // 10**6) + 1000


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


def hash_artifact(app_dir: Path, limit: int) -> str:
    """SHA-256 over every entry under `app_dir`, or "refused: <reason>". A symbolic link contributes its target
    text and is never followed, so the digest covers exactly the bytes inside the directory."""
    h, total, files = hashlib.sha256(), 0, 0
    for root, dirs, names in os.walk(app_dir, followlinks=False):
        dirs.sort()
        for name in sorted(dirs + names):
            path = os.path.join(root, name)
            info = os.lstat(path)
            h.update(os.path.relpath(path, app_dir).encode() + b"\0")
            if stat.S_ISLNK(info.st_mode):
                h.update(b"link\0" + os.readlink(path).encode() + b"\0")
            elif stat.S_ISREG(info.st_mode):
                total += info.st_size
                if total > limit:
                    return f"refused: artifact exceeds {limit} bytes"
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
                with open(fd, "rb") as f:
                    data = f.read()
                h.update(b"file\0" + len(data).to_bytes(8, "big") + data)
                files += 1
            else:
                h.update(b"dir\0" if stat.S_ISDIR(info.st_mode) else b"other\0")
    return h.hexdigest() if files else "refused: empty artifact"


def loaded_paths() -> list[str]:
    """Where this process loads code from: the interpreter, the import path, and every loaded module with its
    directory and bytecode cache. Each as named and with links resolved."""
    paths = {sys.executable, *filter(None, sys.path)}
    for module in list(sys.modules.values()):
        origin = getattr(module, "__file__", None)
        if origin:
            folder = os.path.dirname(os.path.abspath(origin))
            paths.update((os.path.abspath(origin), folder, os.path.join(folder, "__pycache__")))
    return sorted(p for p in paths | set(map(os.path.realpath, paths)) if os.path.lexists(p))


ENVELOPE_FIELDS = ("cpuSet", "cgroupCpuMax", "cgroupMemoryMax", "cpuFrequency", "gpu")


def artifact_limit(spec) -> int:
    return int(getattr(spec, "MAX_ARTIFACT_BYTES", 1 << 30))


def run_prepare(app_dir_str: str, verifier_bin: str) -> None:
    out = claim_stdout()
    spec_source = read_request()["spec"]
    spec = load_spec(spec_source)
    has_deadline = hasattr(spec, "DEADLINE_NS")
    if has_deadline == hasattr(spec, "SPEEDUP_TARGET"):
        raise ValueError("timing_spec must define exactly one of SPEEDUP_TARGET and DEADLINE_NS")
    # Rational target p/q: Lean's speedupRule checks p^n * prod(U) <= q^n * prod(L), i.e. geomean(L/U) >= p/q,
    # with no float rounding.
    target = Fraction(0) if has_deadline else Fraction(str(spec.SPEEDUP_TARGET))
    deadline_ns = int(spec.DEADLINE_NS) if has_deadline else 0
    declared = dict(getattr(spec, "ENVELOPE", {}))
    if not set(declared) <= set(ENVELOPE_FIELDS):
        raise ValueError(f"ENVELOPE names unknown fields {sorted(set(declared) - set(ENVELOPE_FIELDS))}")
    plan = dict(
        schema="certified-timing/3",
        runId=secrets.token_hex(16),
        consumer="harbor-verifier",
        candidateArtifact=hash_artifact(Path(app_dir_str), artifact_limit(spec)),
        referenceVersion="",
        managerDigest=manager_digest(spec_source),
        verifierDigest=sha256_hex(Path(verifier_bin).read_bytes()),
        rule="deadline" if has_deadline else "speedup",
        speedupNum=target.numerator,
        speedupDen=target.denominator,
        deadlineNs=deadline_ns,
        readyTimeoutMs=int(getattr(spec, "READY_TIMEOUT_MS", 120_000)),
        replyTimeoutMs=int(getattr(spec, "REPLY_TIMEOUT_MS", deadline_ns // 10**6 + 1000 if has_deadline else 60_000)),
        revealTimeoutMs=int(getattr(spec, "REVEAL_TIMEOUT_MS", 60_000)),
        maxRevealBytes=int(getattr(spec, "MAX_REVEAL_BYTES", 1 << 26)),
        maxArtifactBytes=artifact_limit(spec),
        settleMs=int(getattr(spec, "SETTLE_MS", 200)),
        referenceBudgetMs=0,
        caseRandomness="manager" if seeded(spec) else "spec",
        checkTimeoutMs=int(getattr(spec, "CHECK_TIMEOUT_MS", 600_000)),
        vetoTimeoutMs=int(getattr(spec, "VETO_TIMEOUT_MS", 3_600_000)),
        queryTimeoutMs=int(getattr(spec, "QUERY_TIMEOUT_MS", 10_000)),
        declared={field: str(declared.get(field, "")) for field in ENVELOPE_FIELDS},
        cases=[],
    )
    # A refused artifact stops the run, so nothing is calibrated for it.
    if not plan["candidateArtifact"].startswith("refused"):
        plan["referenceBudgetMs"] = reference_budget_ms(spec)
        importlib.import_module(spec.REFERENCE_MODULE)
    emit(out, dict(plan=plan, paths=loaded_paths()))


def run_reference() -> None:
    out = claim_stdout()
    spec_source = read_request()["spec"]
    spec = load_spec(spec_source)
    ref_lib, warmup_case = load_reference(spec)

    # ponytail: every reference output stays in memory until the head is written; stream them if outputs grow
    cases, payloads, outputs = [], [], []
    for payload in draw_payloads(spec):
        # Every run is recorded and the verifier takes the minimum bound, so host noise during reference
        # timing cannot inflate the speedup. The first run's output is the stored reference output.
        timed = [time_reference(spec, ref_lib, payload) for _ in range(reference_repeats(spec))]
        payloads.append(payload.decode())
        outputs.append(timed[0][1])
        cases.append(
            dict(input=sha256_hex(payload), referenceDigest=sha256_hex(timed[0][1]), referenceRuns=[run for run, _ in timed])
        )

    head = dict(
        cases=cases,
        referenceVersion=f"{spec.REFERENCE_MODULE} {getattr(ref_lib, '__version__', '')}".strip(),
        payloads=payloads,
        workerInit=json.dumps(dict(spec=spec_source, warmup=warmup_case), separators=(",", ":")),
    )
    emit(out, head, outputs)


def run_post() -> None:
    out = claim_stdout()
    request = read_request()
    spec = load_spec(request["spec"])
    ref_lib, _ = load_reference(spec)
    payloads = [payload.encode() for payload in request["payloads"]]
    head = dict(
        managerDigest=manager_digest(request["spec"]),
        inputs=[sha256_hex(payload) for payload in payloads],
        runs=[[time_reference(spec, ref_lib, payload)[0]] for payload in payloads],
    )
    emit(out, head)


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

    # Block until the manager starts the clock and discloses the trial's nonce and batch.
    disclosed = sys.stdin.buffer.readline()
    if not disclosed:
        return
    nonce_hex, _, payload = disclosed.partition(b" ")
    nonce = bytes.fromhex(nonce_hex.decode())
    frame = run_region(spec, cand_lib, payload)
    os.write(reply_fd, commitment(nonce, frame).encode() + b"\n")
    # The write wakes the manager on this CPU, and it takes the stop reading only when this process lets go of
    # it. Without the yield the reading waits for the rest of this process's time slice.
    os.sched_yield()
    write_all(reply_fd, len(frame).to_bytes(8, "big") + frame)


def run_check(app_dir_str: str) -> None:
    out = claim_stdout()
    request = read_request()
    spec = load_spec(request["spec"])
    check = getattr(spec, "check", lambda case, reference, candidate: reference == candidate)

    verdicts = []
    for payload, nonce, committed in zip(request["payloads"], request["nonces"], request["commitments"]):
        batch = json.loads(payload)
        reference_frame, reveal = read_frame(sys.stdin.buffer), read_frame(sys.stdin.buffer)

        def accepted(frame: bytes) -> bool:
            try:
                reference, outputs = unpack(reference_frame), unpack(frame)
                return len(outputs) == len(batch) and all(
                    check(c, r, o) == True for c, r, o in zip(batch, reference, outputs)  # noqa: E712
                )
            except Exception:
                return False

        verdicts.append(
            dict(
                accept=committed != "-" and commitment(bytes.fromhex(nonce), reveal) == committed and accepted(reveal),
                referenceAccept=accepted(reference_frame),
                input=sha256_hex(payload.encode()),
                reference=sha256_hex(reference_frame),
            )
        )
    head = dict(
        managerDigest=manager_digest(request["spec"]),
        artifact=hash_artifact(Path(app_dir_str), artifact_limit(spec)),
        verdicts=verdicts,
    )
    emit(out, head)


if __name__ == "__main__":
    mode, args = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("", [])
    if mode == "--prepare" and len(args) == 2:
        run_prepare(*args)
    elif mode == "--reference" and not args:
        run_reference()
    elif mode == "--post" and not args:
        run_post()
    elif mode == "--worker" and len(args) == 1:
        run_worker(*args)
    elif mode == "--check" and len(args) == 1:
        run_check(*args)
    else:
        sys.exit(2)
