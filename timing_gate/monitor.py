"""Host-side monitor for one sealed VF2 package. No submitted module runs on this host."""
import base64
import contextlib
import fcntl
import json
import os
import re
import secrets
import select
import subprocess
import time
from pathlib import Path

import receipt

METER_LABEL = f"org.rl-rsi.meter-owner={os.getuid()}"


@contextlib.contextmanager
def meter_lease(*, reference):
    """On this operator host a calibration excludes every managed candidate container."""
    lockdir = Path.home() / ".config" / "rl-rsi"
    lockdir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (lockdir / "timing-meter.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX if reference else fcntl.LOCK_SH)
        yield


def limits(cpus, memory_mib):
    if type(cpus) is not int or cpus < 1 or type(memory_mib) is not int or memory_mib < 1:
        raise ValueError("expected positive CPU count and memory limit in MiB")
    return {"NanoCpus": cpus * 10**9, "Memory": memory_mib * 2**20}


def observed_limits(name):
    raw = subprocess.check_output(["docker", "inspect", "--format", "{{json .HostConfig}}", name], timeout=30)
    config = json.loads(raw)
    return {field: config[field] for field in ("NanoCpus", "Memory")}


def container(image, name, budget):
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise ValueError("the runtime must be a local immutable image ID")
    return ["docker", "run", "--pull=never", "--name", name, "--label", METER_LABEL, "--interactive",
            "--network=none", "--read-only", "--user=65534:65534", "--cap-drop=ALL",
            "--security-opt=no-new-privileges", "--pids-limit=48", f"--memory={budget['Memory']}",
            f"--cpus={budget['NanoCpus'] // 10**9}",
            "--tmpfs=/tmp:rw,exec,nosuid,nodev,size=64m", "--log-driver=none", image]


def remove_container(name):
    result = subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=30)
    if result.returncode and b"No such container" not in result.stderr:
        raise RuntimeError(f"could not confirm timing container cleanup: {result.stderr.decode(errors='replace')}")


def calibration(image_tag, count, contract):
    image = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", image_tag],
                                    text=True, timeout=30).strip()
    name = "timing-ref-" + secrets.token_hex(12)
    with meter_lease(reference=True):
        # No live owner holds a lease. Reap our orphaned containers after host-process crashes.
        stale = subprocess.check_output(["docker", "ps", "-aq", "--filter", f"label={METER_LABEL}"],
                                        text=True, timeout=30).split()
        for container_id in stale:
            remove_container(container_id)
        try:
            cmd = container(image, name, contract["limits"])
            data = subprocess.check_output([*cmd, "reference", str(count), contract["task"], contract["module"]], timeout=600)
            ref = json.loads(data)
            if ref.pop("task") != contract["task"]:
                raise ValueError("image used a different reference adapter")
            ref["referenceLimits"] = observed_limits(name)
            if ref["referenceLimits"] != contract["limits"]:
                raise ValueError("reference container limits differ from the issued policy")
            return image, ref
        finally:
            remove_container(name)


def write_pipe(stream, data, seconds):
    fd = stream.fileno()
    os.set_blocking(fd, False)
    deadline = time.monotonic() + seconds
    view = memoryview(data)
    while view:
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([], [fd], [], left)[1]:
            raise TimeoutError("worker input")
        try:
            view = view[os.write(fd, view):]
        except BlockingIOError:
            continue


def trial(plan, path, case, package):
    name = "timing-worker-" + secrets.token_hex(12)
    contract = plan.get("contract")
    budget = contract["limits"] if contract else limits(2, 512)
    args = [*container(plan["runtime"], name, budget), "worker"]
    if contract:
        args.extend([contract["task"], contract["module"]])
    results = []
    with meter_lease(reference=False), subprocess.Popen([receipt.EXE, "campaign-drive", path], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as controller:
        worker = None
        try:
            for line in controller.stdout:
                effect, *args_in = line.rstrip(b"\n").split(b" ")
                if effect == b"issue":
                    value = b"value " + case["nonce"].encode().hex().encode()
                elif effect == b"bind":
                    worker = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                              stderr=subprocess.DEVNULL, bufsize=0)
                    try:
                        write_pipe(worker.stdin, base64.b64encode(package) + b"\n", 30)
                    except (BrokenPipeError, TimeoutError):
                        pass  # readiness will fail or time out
                    value = b"value " + plan["artifact"].encode().hex().encode()
                elif effect == b"ready":
                    ready, why = receipt.read_frame(worker.stdout.fileno(), 15, one_byte=True)
                    value = b"done" if ready == b"ready\n" else b"failed ready-" + why
                elif effect in (b"start", b"stop"):
                    value = b"reading %s %d" % (plan["clock"].encode(), time.clock_gettime_ns(receipt.CLOCK))
                elif effect == b"disclose":
                    data = bytes.fromhex(args_in[0].decode())
                    if data != case["input"].encode("ascii"):
                        raise ValueError("controller disclosed another input")
                    try:
                        write_pipe(worker.stdin, data, 10)
                        value = b"done"
                    except (BrokenPipeError, TimeoutError):
                        value = b"failed input"
                elif effect == b"receive":
                    answer, why = receipt.read_frame(worker.stdout.fileno(), 15)
                    value = b"reply " + answer.hex().encode() if why == b"frame" else b"failed reply-" + why
                elif effect == b"seal":
                    value = b"done"
                else:
                    raise ValueError("unknown controller request")
                results.append(value.decode("ascii"))
                controller.stdin.write(value + b"\n")
                controller.stdin.flush()
            if controller.wait(timeout=5):
                raise RuntimeError("Lean controller failed")
            used = observed_limits(name) if contract and worker is not None else None
        finally:
            controller.kill()
            if worker is not None:
                try:
                    remove_container(name)
                finally:
                    worker.kill()
                    worker.communicate(timeout=10)
    return results, used
