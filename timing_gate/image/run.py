"""Entrypoints of the pinned image. Reference containers never receive candidate bytes."""
import base64
import importlib
import io
import json
import os
import secrets
import sys
import tarfile
import time
from pathlib import Path


def solve(adapter, module, payload, samples=None):
    # The paid reference call includes decoding and constructing the answer.
    if samples is not None:
        samples.append(time.clock_gettime_ns(time.CLOCK_BOOTTIME))
    answer = adapter.answer(module, payload)
    if samples is not None:
        samples.append(time.clock_gettime_ns(time.CLOCK_BOOTTIME))
    return answer


def calibrate(count, adapter):
    reference = adapter.reference()
    cases = []
    for i in range(count):
        payload, expected = adapter.case(reference, i)
        if not payload.isascii() or payload.count("\n") != 1 or not payload.endswith("\n") or len(payload) > 65536:
            raise ValueError("expected a bounded ASCII input line")
        samples = []
        answer = solve(adapter, reference, payload, samples)
        first, last = samples
        if (answer != expected or not answer.isascii() or not answer.endswith("\n")
                or answer.count("\n") != 1 or len(answer) > 256):
            raise ValueError("reference disagrees with expected answer")
        cases.append(dict(nonce=secrets.token_hex(16), input=payload, answer=answer, first=first, last=last))
    secrets.SystemRandom().shuffle(cases)
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    print(json.dumps({"task": adapter.__name__.split(".")[-1], "referenceClock": "boottime-ns:" + boot, "cases": cases}))


def worker(adapter, module_name):
    packed = base64.b64decode(sys.stdin.buffer.readline(12 << 20), validate=False)
    os.chdir("/tmp")
    with tarfile.open(fileobj=io.BytesIO(packed), mode="r:") as tar:
        for entry in tar:
            path = Path(entry.name)
            if path.is_absolute() or ".." in path.parts or not entry.isfile():
                raise ValueError("invalid package entry")
            if not path.parts or path.parts[0] not in {module_name, module_name + ".py"}:
                raise ValueError("unexpected package path")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as out:
                out.write(tar.extractfile(entry).read())
    sys.path.insert(0, "/tmp")
    if module_name in sys.modules or not (Path(module_name).is_dir() or Path(module_name + ".py").is_file()):
        raise ValueError("submission module must come from the staged package")
    submission = importlib.import_module(module_name)
    print("ready")
    sys.stdout.write(solve(adapter, submission, sys.stdin.buffer.readline(65537)))


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    extra = sys.argv[3:] if sys.argv[1] == "reference" else sys.argv[2:]
    task, module_name = extra or ("vf2", "fast_networkx")
    if not all(name.isascii() and name.isidentifier() for name in (task, module_name)):
        raise ValueError("expected task and submission module identifiers")
    adapter = importlib.import_module("adapters." + task)
    if sys.argv[1] == "reference":
        calibrate(int(sys.argv[2]), adapter)
    elif sys.argv[1] == "worker":
        worker(adapter, module_name)
    else:
        raise SystemExit(2)
