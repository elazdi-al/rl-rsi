"""Host-side monitor for one sealed VF2 package. No submitted module runs on this host."""
import base64
import json
import os
import re
import secrets
import select
import subprocess
import time
from pathlib import Path

import receipt


def container(image, name):
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise ValueError("the runtime must be a local immutable image ID")
    return ["docker", "run", "--pull=never", "--rm", "--name", name, "--interactive",
            "--network=none", "--read-only", "--user=65534:65534", "--cap-drop=ALL",
            "--security-opt=no-new-privileges", "--pids-limit=48", "--memory=512m", "--cpus=2",
            "--tmpfs=/tmp:rw,exec,nosuid,nodev,size=64m", "--log-driver=none", image]


def remove_container(name):
    result = subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=30)
    if result.returncode and b"No such container" not in result.stderr:
        raise RuntimeError("could not confirm timing container cleanup")


def calibration(image_tag, count):
    image = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", image_tag],
                                    text=True, timeout=30).strip()
    name = "timing-ref-" + secrets.token_hex(12)
    try:
        data = subprocess.check_output([*container(image, name), "reference", str(count)], timeout=600)
        return image, json.loads(data)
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
    args = [*container(plan["runtime"], name), "worker"]
    results = []
    with subprocess.Popen([receipt.EXE, "campaign-drive", path], stdin=subprocess.PIPE,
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
        finally:
            controller.kill()
            if worker is not None:
                try:
                    remove_container(name)
                finally:
                    worker.kill()
                    worker.communicate(timeout=10)
    return results
