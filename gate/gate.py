"""Certified timing for a Harbor verifier.

Prefix the task's test command in tests/test.sh:

    python3 -I /gate/gate.py /tests/timing.py <test command...>

The gate times the reference before any submitted code runs, runs the test command as a veto,
then times each batch of submitted calls from a separate unprivileged process. The Lean checker
decides the payout from the recorded clock readings and replies. The gate exits 0 only when the
checker pays 1, and leaves the plan and archive in /logs/verifier for offline replay.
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

GATE = Path(__file__).resolve().parent
CHECKER = GATE / "receipt"
LOGS = Path("/logs/verifier")
APP = Path("/app")
NOBODY = 65534
ALLOWANCE = 1000  # ns of error allowed per clock reading
MAX_FRAME = 256  # Receipt.maxFrame
CLOCK_ID = "boottime:" + Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def clock():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


def load(source):
    spec = types.ModuleType("timing")
    exec(compile(source, "timing.py", "exec"), spec.__dict__)
    return spec


def answer(results):
    return json.dumps(results, separators=(",", ":")) + "\n"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def timed_reference(run, lib, state):
    """The paid reference operation. Both clock readings lie inside it."""
    first = clock()
    result = run(lib, state)
    last = clock()
    return result, first, last


def reference(spec):
    lib = importlib.import_module(spec.REFERENCE)
    if hasattr(spec, "warmup"):
        spec.run(lib, spec.prepare(lib, spec.warmup()))
    cases, inputs = [], []
    for i, data in enumerate(spec.cases()):
        state = spec.prepare(lib, data)
        gc.collect()
        gc.disable()
        try:
            result, first, last = timed_reference(spec.run, lib, state)
        finally:
            gc.enable()
        cases.append(dict(nonce=secrets.token_hex(16), input=f"{i}\n", answer=answer([result] * spec.BATCH),
                          first=first, last=last, data=digest(json.dumps(data).encode())))
        inputs.append(data)
    return lib, cases, inputs


def artifact(module):
    h = hashlib.sha256()
    for path in sorted([*APP.glob(module + ".py"), *APP.joinpath(module).rglob("*")]):
        if path.is_file():
            h.update(str(path.relative_to(APP)).encode() + b"\0" + path.read_bytes())
    return h.hexdigest()


def reap():
    """Kill every process owned by the unprivileged submission user."""
    pid = os.fork()
    if pid == 0:
        try:
            os.setgid(NOBODY)
            os.setuid(NOBODY)
            os.kill(-1, signal.SIGKILL)
        finally:
            os._exit(0)
    os.waitpid(pid, 0)


def unprivileged():
    os.setsid()
    os.setgroups([])
    os.setgid(NOBODY)
    os.setuid(NOBODY)


def send(stream, data, seconds):
    fd = stream.fileno()
    os.set_blocking(fd, False)
    deadline, view = time.monotonic() + seconds, memoryview(data)
    while view:
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([], [fd], [], left)[1]:
            raise TimeoutError
        try:
            view = view[os.write(fd, view):]
        except BlockingIOError:
            continue


def read_frame(fd, seconds, one_byte=False):
    """The bytes through the first newline, and why reading ended: frame, eof, limit or timeout."""
    deadline, buf = time.monotonic() + seconds, b""
    while b"\n" not in buf:
        if len(buf) >= MAX_FRAME:
            return buf, b"limit"
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([fd], [], [], left)[0]:
            return buf, b"timeout"
        chunk = os.read(fd, 1 if one_byte else MAX_FRAME - len(buf))
        if not chunk:
            return buf, b"eof"
        buf += chunk
    return buf[:buf.index(b"\n") + 1], b"frame"


def trial(plan_path, plan, case, setup):
    """One case, in the order the Lean controller requests. Returns the recorded results."""
    results, worker = [], None
    controller = subprocess.Popen([CHECKER, "campaign-drive", plan_path], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE)
    try:
        for line in controller.stdout:
            effect, *args = line.split()
            if effect == b"issue":
                value = b"value " + case["nonce"].encode().hex().encode()
            elif effect == b"bind":
                worker = subprocess.Popen([sys.executable, "-I", str(GATE / "gate.py"), "--worker"],
                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                          cwd="/tmp", env={"PATH": os.environ["PATH"], "HOME": "/tmp"},
                                          preexec_fn=unprivileged, bufsize=0)
                try:
                    send(worker.stdin, setup, 30)
                except (BrokenPipeError, TimeoutError):
                    pass  # readiness fails
                value = b"value " + plan["artifact"].encode().hex().encode()
            elif effect == b"ready":
                frame, why = read_frame(worker.stdout.fileno(), 120, one_byte=True)
                value = b"done" if frame == b"ready\n" else b"failed ready-" + why
            elif effect in (b"start", b"stop"):
                value = b"reading %s %d" % (CLOCK_ID.encode(), clock())
            elif effect == b"disclose":
                if bytes.fromhex(args[0].decode()) != case["input"].encode():
                    raise ValueError("controller disclosed another input")
                try:
                    send(worker.stdin, case["input"].encode(), 10)
                    value = b"done"
                except (BrokenPipeError, TimeoutError):
                    value = b"failed input"
            elif effect == b"receive":
                frame, why = read_frame(worker.stdout.fileno(), 60)
                value = b"reply " + frame.hex().encode() if why == b"frame" else b"failed reply-" + why
            elif effect == b"seal":
                value = b"done"
            else:
                raise ValueError(f"unknown controller effect {effect!r}")
            results.append(value.decode())
            controller.stdin.write(value + b"\n")
            controller.stdin.flush()
        if controller.wait(timeout=10):
            raise RuntimeError("Lean controller failed")
    finally:
        controller.kill()
        if worker is not None:
            worker.kill()
            worker.wait()
        reap()
    return results


def report(plan, trials, payout):
    speedups = []
    print("\n=== Certified Speed Benchmark ===")
    for case, results in zip(plan["cases"], trials):
        readings = [int(r.split()[2]) for r in results if r.startswith("reading ")]
        credit = max(0, case["last"] - case["first"] - 2 * ALLOWANCE)
        if len(readings) != 2 or not results[-1] == "done" or not credit:
            print(f"  Case {case['input'].strip()}: no certified measurement ({results[-1]})")
            continue
        charge = readings[1] - readings[0] + 2 * ALLOWANCE
        speedups.append(credit * plan["denominator"] / charge)
        print(f"  Case {case['input'].strip()}: reference={credit / 1e9:.4f}s, "
              f"candidate={charge / plan['denominator'] / 1e9:.7f}s per call, speedup={speedups[-1]:.1f}x")
    if len(speedups) == len(trials):
        print(f"  Geomean speedup:      {math.exp(sum(map(math.log, speedups)) / len(speedups)):.1f}x")
    print(f"  Threshold:            {plan['threshold']}x")
    print(f"  Result:               {'PASS' if payout == 1 else 'FAIL'} (Lean payout {payout})")


def main(spec_path, command):
    source = Path(spec_path).read_text()
    spec = load(source)
    lib, cases, inputs = reference(spec)  # before any submitted code runs
    other_tests = subprocess.run(command, stdin=subprocess.DEVNULL).returncode == 0 if command else True
    reap()
    plan = dict(schema="vf2-wire/1",  # task id of the Lean exact-reply grader
                campaign=secrets.token_hex(16), consumer="harbor-verifier",
                artifact=artifact(spec.CANDIDATE), runtime=f"{spec.REFERENCE} {getattr(lib, '__version__', '')}",
                clock=CLOCK_ID, referenceClock=CLOCK_ID, checkerSource=digest(Path(__file__).read_bytes() + source.encode()),
                checkerBuild=digest(CHECKER.read_bytes()), allowance=ALLOWANCE, threshold=spec.THRESHOLD,
                denominator=spec.BATCH, cases=cases)
    plan_path = LOGS / "timing-plan.json"
    plan_path.write_text(json.dumps(plan))
    warmup = spec.warmup() if hasattr(spec, "warmup") else None
    trials = [trial(plan_path, plan, case, (json.dumps(dict(spec=source, case=data, warmup=warmup)) + "\n").encode())
              for case, data in zip(cases, inputs)]
    archive_path = LOGS / "timing-archive.json"
    archive_path.write_text(json.dumps(dict(plan=plan, trials=trials, otherTests=other_tests)))
    payout = int(subprocess.check_output([CHECKER, "campaign-grade", plan_path, archive_path]).decode())
    report(plan, trials, payout)
    return payout


def worker():
    reply = os.dup(1)
    os.dup2(2, 1)  # submitted code prints elsewhere
    setup = json.loads(sys.stdin.buffer.readline())
    spec = load(setup["spec"])
    sys.path.insert(0, str(APP))
    lib = importlib.import_module(spec.CANDIDATE)
    if setup["warmup"] is not None:
        spec.run(lib, spec.prepare(lib, setup["warmup"]))
    states = [spec.prepare(lib, setup["case"]) for _ in range(spec.BATCH)]
    gc.collect()
    gc.disable()
    os.write(reply, b"ready\n")
    sys.stdin.buffer.readline()
    os.write(reply, answer([spec.run(lib, state) for state in states]).encode())


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        worker()
    else:
        try:
            sys.exit(0 if main(sys.argv[1], sys.argv[2:]) == 1 else 1)
        except Exception as error:
            print(f"timing gate failed closed: {error!r}")
            sys.exit(1)
