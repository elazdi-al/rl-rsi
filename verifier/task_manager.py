"""Task Manager and Isolated Worker for certified timing rewards (Paper Figure 1).

Usage inside a Harbor task's `tests/test.sh`:

    python3 -I /verifier/task_manager.py /tests/timing_spec.py <veto test command...>

Workflow:
  1. Clean reference:  imports and times `REFERENCE_MODULE` before any candidate code runs,
                       taking both clock readings strictly inside each reference call.
  2. Veto tests:       runs the task's ordinary correctness suite as a pure veto (cannot raise reward).
  3. Evaluation plan:  commits `evaluation-plan.json` (nonces, reference readings, expected answers).
  4. Isolated worker:  runs each candidate batch in a fresh unprivileged `nobody` process, driven
                       step-by-step by the Lean controller (`timing-verifier drive`), with the
                       manager's external clock enclosing disclosure through complete reply.
  5. Offline verifier: writes `run-archive.json` and calls `timing-verifier verify` to decide the
                       certified payout (0 or 1). Exits 0 iff payout == 1 (fails closed).
"""

import gc
import hashlib
import importlib
import json
import math
import os
import secrets
import select
import signal
import subprocess
import sys
import time
import types
from pathlib import Path

VERIFIER_DIR = Path(__file__).resolve().parent
LEAN_VERIFIER = VERIFIER_DIR / "timing-verifier"
LOGS_DIR = Path("/logs/verifier")
APP_DIR = Path("/app")

UNPRIVILEGED_UID = 65534  # nobody
CLOCK_ERROR_BOUND_NS = 1000  # ε: max error per clock reading (1 µs)
MAX_REPLY_BYTES = 256  # CertifiedTiming.maxReplyBytes


def read_clock_id() -> str:
    return "boottime:" + Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def read_clock_ns() -> int:
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


def load_timing_spec(source: str) -> types.ModuleType:
    spec = types.ModuleType("timing_spec")
    exec(compile(source, "timing_spec.py", "exec"), spec.__dict__)
    return spec


def encode_answer(results) -> str:
    return json.dumps(results, separators=(",", ":")) + "\n"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def timed_reference_call(run_fn, lib, state):
    """Takes both clock readings strictly inside the clean reference call (Workflow condition 2)."""
    start_ns = read_clock_ns()
    result = run_fn(lib, state)
    end_ns = read_clock_ns()
    return result, start_ns, end_ns


def measure_clean_reference(spec):
    """Step 1: Run the clean reference before any candidate code is imported or executed."""
    lib = importlib.import_module(spec.REFERENCE_MODULE)
    if hasattr(spec, "warmup"):
        spec.run(lib, spec.prepare(lib, spec.warmup()))

    cases, raw_inputs = [], []
    for index, case_data in enumerate(spec.cases()):
        state = spec.prepare(lib, case_data)
        gc.collect()
        gc.disable()
        try:
            result, start_ns, end_ns = timed_reference_call(spec.run, lib, state)
        finally:
            gc.enable()
        cases.append(
            dict(
                nonce=secrets.token_hex(16),
                input=f"{index}\n",
                expectedAnswer=encode_answer([result] * spec.BATCH_SIZE),
                referenceStartNs=start_ns,
                referenceEndNs=end_ns,
                caseDigest=sha256_hex(json.dumps(case_data).encode()),
            )
        )
        raw_inputs.append(case_data)
    return lib, cases, raw_inputs


def hash_candidate_artifact(module_name: str) -> str:
    """Computes a deterministic SHA-256 digest of the candidate package files under /app."""
    digest = hashlib.sha256()
    paths = sorted([*APP_DIR.glob(module_name + ".py"), *APP_DIR.joinpath(module_name).rglob("*")])
    for path in paths:
        if path.is_file():
            digest.update(str(path.relative_to(APP_DIR)).encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()


def kill_unprivileged_processes() -> None:
    """Terminates any leftover processes owned by the unprivileged worker user."""
    pid = os.fork()
    if pid == 0:
        try:
            os.setgid(UNPRIVILEGED_UID)
            os.setuid(UNPRIVILEGED_UID)
            os.kill(-1, signal.SIGKILL)
        finally:
            os._exit(0)
    os.waitpid(pid, 0)


def drop_privileges() -> None:
    """Pre-exec hook for isolated worker processes."""
    os.setsid()
    os.setgroups([])
    os.setgid(UNPRIVILEGED_UID)
    os.setuid(UNPRIVILEGED_UID)


def write_with_timeout(stream, data: bytes, timeout_s: float) -> None:
    fd = stream.fileno()
    os.set_blocking(fd, False)
    deadline, view = time.monotonic() + timeout_s, memoryview(data)
    while view:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([], [fd], [], remaining)[1]:
            raise TimeoutError
        try:
            view = view[os.write(fd, view):]
        except BlockingIOError:
            continue


def read_reply_frame(fd: int, timeout_s: float, one_byte: bool = False):
    """Reads bytes through the first newline. Returns `(buf, reason)` with reason in
    `{b'frame', b'eof', b'limit', b'timeout'}`."""
    deadline, buf = time.monotonic() + timeout_s, b""
    while b"\n" not in buf:
        if len(buf) >= MAX_REPLY_BYTES:
            return buf, b"limit"
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
            return buf, b"timeout"
        chunk = os.read(fd, 1 if one_byte else MAX_REPLY_BYTES - len(buf))
        if not chunk:
            return buf, b"eof"
        buf += chunk
    return buf[: buf.index(b"\n") + 1], b"frame"


def run_isolated_trial(plan_path: Path, plan: dict, case: dict, worker_setup: bytes, clock_id: str):
    """Step 4: Executes one case under the formally verified Lean controller (`timing-verifier drive`)."""
    transcript, worker_proc = [], None
    controller = subprocess.Popen(
        [LEAN_VERIFIER, "drive", plan_path],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    try:
        for line in controller.stdout:
            command, *args = line.split()
            if command == b"issue":
                response = b"value " + case["nonce"].encode().hex().encode()
            elif command == b"bind":
                worker_proc = subprocess.Popen(
                    [sys.executable, "-I", str(VERIFIER_DIR / "task_manager.py"), "--worker"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    cwd="/tmp",
                    env={"PATH": os.environ["PATH"], "HOME": "/tmp"},
                    preexec_fn=drop_privileges,
                    bufsize=0,
                )
                try:
                    write_with_timeout(worker_proc.stdin, worker_setup, 30)
                except (BrokenPipeError, TimeoutError):
                    pass  # readiness check below will record worker failure
                response = b"value " + plan["candidateArtifact"].encode().hex().encode()
            elif command == b"ready":
                frame, reason = read_reply_frame(worker_proc.stdout.fileno(), 120, one_byte=True)
                response = b"done" if frame == b"ready\n" else b"failed ready-" + reason
            elif command in (b"start", b"stop"):
                response = b"reading %s %d" % (clock_id.encode(), read_clock_ns())
            elif command == b"disclose":
                if bytes.fromhex(args[0].decode()) != case["input"].encode():
                    raise ValueError("controller disclosed an unexpected case input")
                try:
                    write_with_timeout(worker_proc.stdin, case["input"].encode(), 10)
                    response = b"done"
                except (BrokenPipeError, TimeoutError):
                    response = b"failed input"
            elif command == b"receive":
                frame, reason = read_reply_frame(worker_proc.stdout.fileno(), 60)
                response = b"reply " + frame.hex().encode() if reason == b"frame" else b"failed reply-" + reason
            elif command == b"seal":
                response = b"done"
            else:
                raise ValueError(f"unknown controller command {command!r}")

            transcript.append(response.decode())
            controller.stdin.write(response + b"\n")
            controller.stdin.flush()

        if controller.wait(timeout=10):
            raise RuntimeError("Lean timing controller exited with error")
    finally:
        controller.kill()
        if worker_proc is not None:
            worker_proc.kill()
            worker_proc.wait()
        kill_unprivileged_processes()
    return transcript


def print_report(plan: dict, trial_events: list, payout: int) -> None:
    speedups = []
    print("\n=== Certified Timing Report ===")
    for case, events in zip(plan["cases"], trial_events):
        readings = [int(e.split()[2]) for e in events if e.startswith("reading ")]
        ref_lower_ns = max(0, case["referenceEndNs"] - case["referenceStartNs"] - 2 * CLOCK_ERROR_BOUND_NS)
        if len(readings) != 2 or events[-1] != "done" or not ref_lower_ns:
            print(f"  Case {case['input'].strip()}: no certified measurement ({events[-1]})")
            continue
        cand_upper_ns = readings[1] - readings[0] + 2 * CLOCK_ERROR_BOUND_NS
        case_speedup = ref_lower_ns * plan["batchSize"] / cand_upper_ns
        speedups.append(case_speedup)
        print(
            f"  Case {case['input'].strip()}: reference_lower={ref_lower_ns / 1e9:.4f}s, "
            f"candidate_upper={cand_upper_ns / plan['batchSize'] / 1e9:.7f}s/call, "
            f"speedup={case_speedup:.1f}x"
        )
    if len(speedups) == len(trial_events):
        geomean = math.exp(sum(map(math.log, speedups)) / len(speedups))
        print(f"  Geomean speedup:      {geomean:.1f}x")
    print(f"  Threshold:            {plan['speedupTarget']}x")
    print(f"  Result:               {'PASS' if payout == 1 else 'FAIL'} (Lean payout {payout})")


def run_task_manager(spec_path: str, veto_command: list[str]) -> int:
    clock_id = read_clock_id()
    spec_source = Path(spec_path).read_text()
    spec = load_timing_spec(spec_source)

    # Step 1: Clean reference (before any submitted code is imported or executed)
    ref_lib, cases, raw_inputs = measure_clean_reference(spec)

    # Step 2: Run ordinary correctness tests as a pure veto
    veto_tests_passed = (
        subprocess.run(veto_command, stdin=subprocess.DEVNULL).returncode == 0
        if veto_command
        else True
    )
    kill_unprivileged_processes()

    # Step 3: Commit evaluation plan
    plan = dict(
        schema="certified-timing/1",
        runId=secrets.token_hex(16),
        consumer="harbor-verifier",
        candidateArtifact=hash_candidate_artifact(spec.CANDIDATE_MODULE),
        referenceVersion=f"{spec.REFERENCE_MODULE} {getattr(ref_lib, '__version__', '')}".strip(),
        candidateClock=clock_id,
        referenceClock=clock_id,
        managerDigest=sha256_hex(Path(__file__).read_bytes() + spec_source.encode()),
        verifierDigest=sha256_hex(LEAN_VERIFIER.read_bytes()),
        clockErrorBound=CLOCK_ERROR_BOUND_NS,
        speedupTarget=spec.SPEEDUP_TARGET,
        batchSize=spec.BATCH_SIZE,
        cases=cases,
    )
    plan_path = LOGS_DIR / "evaluation-plan.json"
    plan_path.write_text(json.dumps(plan))

    # Step 4: Time each case in an isolated unprivileged worker
    warmup_case = spec.warmup() if hasattr(spec, "warmup") else None
    trial_events = [
        run_isolated_trial(
            plan_path,
            plan,
            case,
            (json.dumps(dict(spec=spec_source, case=case_data, warmup=warmup_case)) + "\n").encode(),
            clock_id,
        )
        for case, case_data in zip(cases, raw_inputs)
    ]

    # Step 5: Write archive and invoke offline Lean verifier
    archive_path = LOGS_DIR / "run-archive.json"
    archive_path.write_text(
        json.dumps(dict(plan=plan, trialEvents=trial_events, vetoTestsPassed=veto_tests_passed))
    )
    payout = int(subprocess.check_output([LEAN_VERIFIER, "verify", plan_path, archive_path]).decode())
    print_report(plan, trial_events, payout)
    return payout


def run_isolated_worker() -> None:
    """Entry point for the unprivileged isolated worker process (`--worker`)."""
    reply_fd = os.dup(1)
    os.dup2(2, 1)  # redirect candidate stdout to stderr so protocol channel stays clean

    setup = json.loads(sys.stdin.buffer.readline())
    spec = load_timing_spec(setup["spec"])
    sys.path.insert(0, str(APP_DIR))
    candidate_lib = importlib.import_module(spec.CANDIDATE_MODULE)

    if setup["warmup"] is not None:
        spec.run(candidate_lib, spec.prepare(candidate_lib, setup["warmup"]))
    prepared_states = [spec.prepare(candidate_lib, setup["case"]) for _ in range(spec.BATCH_SIZE)]

    gc.collect()
    gc.disable()
    os.write(reply_fd, b"ready\n")
    sys.stdin.buffer.readline()  # wait for task manager to start clock and disclose case
    answers = [spec.run(candidate_lib, state) for state in prepared_states]
    os.write(reply_fd, encode_answer(answers).encode())


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        run_isolated_worker()
    else:
        try:
            sys.exit(0 if run_task_manager(sys.argv[1], sys.argv[2:]) == 1 else 1)
        except Exception as error:
            print(f"certified timing verifier failed closed: {error!r}")
            sys.exit(1)
