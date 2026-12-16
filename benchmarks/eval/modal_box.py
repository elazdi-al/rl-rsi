#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["modal==1.7.0"]
# ///
"""A session's sandbox on Modal: native x86-64 Linux, no network, a hard CPU and memory limit.

    modal_box.py up WORKSPACE      spec on stdin: {dockerfile, context, cpus, memory_mib, minutes, probe}
                                   prints {"id": <sandbox id>, "probe": <output of the probe command>}
    modal_box.py serve ID          JSON lines in: {id, command, timeout_s}. JSON lines out: {id, exit, output}
    modal_box.py down ID [WORKSPACE]

`up` builds the image from the Dockerfile text and build context that the local Docker mode uses, then copies
WORKSPACE to /app. `serve` stays attached to one sandbox so that a command costs one round trip. `down` replaces
WORKSPACE with the sandbox's /app, as regular files and directories only, and terminates the sandbox. Nothing else
leaves a sandbox. The Modal profile comes from MODAL_PROFILE.
"""
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor

import modal

APP = "rl-rsi-eval"
MAX_CAPTURE_BYTES = 4 << 20
MAX_WORKSPACE_BYTES = 8 << 30
# Output goes to a file, not a pipe: a background process a command leaves behind would hold a pipe open and the
# call would never return. The variables Modal adds to every container are dropped, so that a command sees the
# environment `docker run` gives the same image.
WRAP = (
    'for v in "${!MODAL_@}" "${!PIP_@}" BLIS_NUM_THREADS MKL_NUM_THREADS OMP_NUM_THREADS OPENBLAS_NUM_THREADS '
    'ORT_INTER_OP_NUM_THREADS ORT_INTRA_OP_NUM_THREADS PYTHONHASHSEED SOURCE_DATE_EPOCH SSL_CERT_DIR '
    'UV_BREAK_SYSTEM_PACKAGES TERM; do unset "$v"; done; '
    '[[ $PYTHONPATH == /pkg/* ]] && unset PYTHONPATH || PYTHONPATH=${PYTHONPATH%%:/pkg/*}; '
    'timeout -k 5 "$1" bash -c "$2" >"$0" 2>&1 </dev/null; rc=$?; '
    f'head -c {MAX_CAPTURE_BYTES} "$0"; rm -f "$0"; exit $rc'
)


def run(sb, *argv, stdin=None, **kw):
    p = sb.exec(*argv, text=False, **kw)
    if stdin is not None:
        p.stdin.write(stdin)
        p.stdin.write_eof()
        p.stdin.drain()
    out = p.stdout.read()
    return p.wait(), out, p.stderr.read()


def up(workspace):
    spec = json.load(sys.stdin)
    with tempfile.NamedTemporaryFile("w", suffix=".Dockerfile") as f:
        f.write(spec["dockerfile"])
        f.flush()
        sb = modal.Sandbox.create(
            "sleep", "infinity",
            app=modal.App.lookup(APP, create_if_missing=True),
            image=modal.Image.from_dockerfile(f.name, context_dir=spec["context"]),
            block_network=True,
            cpu=(spec["cpus"], spec["cpus"]),
            memory=(spec["memory_mib"], spec["memory_mib"]),
            timeout=int(spec["minutes"] * 60),
            workdir="/app",
        )
    try:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as t:
            t.add(workspace, arcname=".")
        code, _, err = run(sb, "tar", "-xf", "-", "-C", "/app", "--no-same-owner", stdin=buf.getvalue())
        if code:
            raise RuntimeError(f"workspace copy failed: {err.decode(errors='replace')}")
        _, probe, _ = run(sb, "bash", "-c", spec["probe"])
    except BaseException:
        sb.terminate()
        raise
    print(json.dumps({"id": sb.object_id, "probe": probe.decode(errors="replace").strip()}))


def serve(sb):
    lock = threading.Lock()

    def one(req):
        try:
            code, out, _ = run(
                sb, "bash", "-c", WRAP, f"/tmp/.command-{req['id']}.out", str(req["timeout_s"]), req["command"],
                workdir="/app", timeout=int(req["timeout_s"]) + 60,
            )
            res = {"exit": code, "output": out.decode(errors="replace")}
        except Exception as e:
            res = {"exit": -1, "output": f"not started: {e}"}
        with lock:
            print(json.dumps({"id": req["id"], **res}), flush=True)

    with ThreadPoolExecutor(8) as pool:
        for line in sys.stdin:
            pool.submit(one, json.loads(line))


def down(sb, workspace):
    try:
        if workspace is None:
            return
        with tempfile.TemporaryFile() as f:
            # --hard-dereference: a hard link arrives as the regular file it is, not as a link entry that is dropped below.
            p = sb.exec("tar", "--hard-dereference", "-cf", "-", "-C", "/app", ".", text=False)
            for chunk in p.stdout:
                f.write(chunk)
                if f.tell() > MAX_WORKSPACE_BYTES:
                    raise RuntimeError(f"/app is larger than {MAX_WORKSPACE_BYTES} bytes")
            if p.wait():
                raise RuntimeError(f"workspace copy failed: {p.stderr.read().decode(errors='replace')}")
            f.seek(0)
            shutil.rmtree(workspace, ignore_errors=True)
            os.makedirs(workspace)
            # The archive is written by the session. Symlinks, devices and FIFOs stay behind, and the data filter
            # refuses a member that would land outside WORKSPACE.
            with tarfile.open(fileobj=f) as t:
                for m in t:
                    if m.isreg() or m.isdir():
                        t.extract(m, workspace, filter="data")
    finally:
        sb.terminate()


def main():
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "up" and len(args) == 1:
        up(args[0])
    elif cmd == "serve" and len(args) == 1:
        serve(modal.Sandbox.from_id(args[0]))
    elif cmd == "down" and len(args) in (1, 2):
        down(modal.Sandbox.from_id(args[0]), args[1] if len(args) == 2 else None)
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
