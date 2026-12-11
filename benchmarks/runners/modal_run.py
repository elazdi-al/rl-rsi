#!/usr/bin/env python3
"""Run benchmark tasks on Modal: clean Linux x86-64 under gVisor as root, CPU or GPU, at any git ref of this repository.

  MODAL_PROFILE=<profile> modal run benchmarks/runners/modal_run.py <one of>
      --task ID --mode {original,certified} --submission PATH [--target P/Q]    one job
      --jobs FILE.jsonl [--out RESULTS.jsonl]                                   many jobs in parallel, one container each
      --cmd 'COMMAND' [--submission PATH]                                       any command; cwd is the repository
    [--ref SHA] [--gpu TYPE] [--cpu N] [--timeout S] [--net] [--out-dir DIR] [--parallel N]

A job is {"task", "mode", "submission", "target"?, "ref"?, "gpu"?, "tag"?}. Its result line is the job plus `payout`
(null iff the grader did not run), `speedup` (as the grader printed it), `error`, `out_dir` and `seconds` (container
lifetime). `out_dir` holds stdout.txt, stderr.txt and the grader's logs directory (plan, archive, timing spec).
--submission is mounted at /submission (a file as /submission/<name>). Exit status: the command's for --cmd, else 0
iff every grader ran.

The image is built from `git archive <ref>`, never from the working tree: pinned upstream clones and family venvs
(layer keyed by benchmarks/runners), the Lean verifier (keyed by proofs/), then the whole repository at /opt/rl-rsi.
Containers reserve --cpu cores with an equal hard limit and have no network unless --net is given.
"""
import functools
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import modal

ROOT = Path(__file__).resolve().parents[2]
REPO = "/opt/rl-rsi"
MEMORY_MIB = 8192
app = modal.App("rl-rsi-runner")
_exports = tempfile.TemporaryDirectory(prefix="rl-rsi-modal-")

# /opt/python: uv's interpreters must be readable by the verifier's unprivileged workers (/root is 0700).
BASE = (
    modal.Image.from_registry("nvidia/cuda:12.8.1-devel-ubuntu24.04", add_python="3.12")
    .apt_install("ca-certificates", "curl", "g++", "gcc", "git", "libc6-dev", "patch")
    .env({"ELAN_HOME": "/opt/elan", "UV_PYTHON_INSTALL_DIR": "/opt/python"})
    .run_commands(
        "curl -LsSf https://astral.sh/uv/0.11.26/install.sh | env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh",
        "curl -sSfL https://raw.githubusercontent.com/leanprover/elan/master/elan-init.sh"
        " | sh -s -- -y --no-modify-path --default-toolchain none",
    )
)
# Each family's own venv builder. A ref that renames one fails the image build here instead of installing at run time.
VENVS = ("import algotune_runner as a, kernelbench_runner as k, rebench_runner as r, terminalbench_runner as t; "
         "a.venv(); k._venv(); t.venv_python(); r._venv(r._upstream(r.TASKS['rebench-triton-cumsum']))")
WRAP = 'mkdir -pm 700 /out; exec timeout -k 10 "$0" "$@" >>/out/stdout.txt 2>>/out/stderr.txt'
SPEEDUP = re.compile(r"(?:Geomean speedup:\s*|upstream mean speedup |speedup over eager )(\d[\d.]*(?:e[+-]?\d+)?)")


def resolve(ref: str) -> str:
    return subprocess.run(["git", "-C", ROOT, "rev-parse", f"{ref}^{{commit}}"], check=True, capture_output=True,
                          text=True).stdout.strip()


@functools.cache
def image(sha: str) -> modal.Image:
    src = Path(_exports.name, sha)
    tar = subprocess.run(["git", "-C", ROOT, "archive", sha], check=True, capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        t.extractall(src, filter="data")
    runners = f"{REPO}/benchmarks/runners"
    return (
        BASE.add_local_dir(src / "benchmarks/runners", runners, copy=True, ignore=["modal_run.py"])
        .run_commands(f'cd {runners} && python3 fetch.py && python3 -c "{VENVS}"')
        .add_local_dir(src / "proofs", f"{REPO}/proofs", copy=True)
        .run_commands(f"cd {REPO}/proofs && /opt/elan/bin/lake build timing-verifier")
        .add_local_dir(src, REPO, copy=True)
    )


def mount(img: modal.Image, path: Path) -> tuple[modal.Image, str]:
    if path.is_dir():
        return img.add_local_dir(path, "/submission"), "/submission"
    return img.add_local_file(path, f"/submission/{path.name}"), f"/submission/{path.name}"


def run_in_sandbox(img: modal.Image, argv: list[str], out_dir: Path, gpu: str, cpu: float, timeout: int,
                   net: bool) -> tuple[int, float]:
    """Run argv in a fresh container and copy /out (stdout.txt, stderr.txt, whatever argv wrote) into out_dir."""
    t0 = time.time()
    sb = modal.Sandbox.create(app=app, image=img, workdir=REPO, gpu=gpu or None, cpu=(cpu, cpu), memory=MEMORY_MIB,
                              timeout=timeout + 600, block_network=not net)
    try:
        rc = sb.exec("bash", "-c", WRAP, str(timeout), *argv).wait()
        tar = sb.exec("tar", "-cf", "-", "-C", "/out", ".", text=False).stdout.read()
    finally:
        sb.terminate()
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        t.extractall(out_dir, filter="data")  # the container ran untrusted code: no links or paths out of out_dir
    return rc, time.time() - t0


def grade(rc: int, out: str, err: str) -> dict:
    """run_task.py prints the payout last and exits 0 iff it is 1. Anything else means the grader did not run."""
    last = out.strip().splitlines()[-1:]
    if last not in (["0"], ["1"]) or rc != 1 - int(last[0]):
        return dict(payout=None, speedup=None, error=(err.strip().splitlines() or [f"exit status {rc}"])[-1])
    found = SPEEDUP.findall(out + err)
    return dict(payout=int(last[0]), speedup=found[-1] if found else None, error=None)


def run_job(job: dict, out_dir: Path, ref: str, gpu: str, cpu: float, timeout: int, net: bool) -> dict:
    sha = resolve(job.get("ref") or ref)
    img, submission = mount(image(sha), Path(job["submission"]).resolve())
    argv = ["python3", "benchmarks/runners/run_task.py", job["task"], "--mode", job["mode"], "--submission", submission,
            "--logs-dir", "/out"] + (["--target", str(job["target"])] if job.get("target") else [])
    res = dict(job, ref=sha, payout=None, speedup=None, error=None, out_dir=str(out_dir), seconds=0.0)
    try:
        rc, res["seconds"] = run_in_sandbox(img, argv, out_dir, job.get("gpu") or gpu, cpu, timeout, net)
    except Exception as e:  # noqa: BLE001 - one job must not stop the batch
        return dict(res, error=f"{type(e).__name__}: {e}")
    return dict(res, **grade(rc, *((out_dir / f).read_text(errors="replace") for f in ("stdout.txt", "stderr.txt"))))


@app.local_entrypoint()
def main(task: str = "", mode: str = "", submission: str = "", target: str = "", jobs: str = "", out: str = "",
         cmd: str = "", ref: str = "HEAD", gpu: str = "", cpu: float = 4, timeout: int = 3600, net: bool = False,
         out_dir: str = "", parallel: int = 16):
    root = Path(out_dir or ROOT / "runs" / "modal" / f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}").resolve()
    if cmd:
        img = image(resolve(ref))
        if submission:
            img, _ = mount(img, Path(submission).resolve())
        rc, _ = run_in_sandbox(img, ["bash", "-c", cmd], root, gpu, cpu, timeout, net)
        sys.stdout.write((root / "stdout.txt").read_text(errors="replace"))
        sys.stderr.write((root / "stderr.txt").read_text(errors="replace"))
        raise SystemExit(rc)
    todo = ([json.loads(line) for line in Path(jobs).read_text().splitlines() if line.strip()] if jobs else
            [{k: v for k, v in dict(task=task, mode=mode, submission=submission, target=target).items() if v}])
    for n, job in enumerate(todo, 1):
        if not job.get("task") or job.get("mode") not in ("original", "certified") \
                or not Path(job.get("submission") or "/nonexistent").exists():
            raise SystemExit(f"job {n}: needs task, mode original|certified and an existing submission path: {job}")
    for sha in {resolve(job.get("ref") or ref) for job in todo}:
        image(sha).build(app)  # once per ref, before the fan-out
    dirs = [root / f"{i:04d}-{job['task']}-{job['mode']}" for i, job in enumerate(todo)]
    with ThreadPoolExecutor(parallel) as pool:
        results = []
        for res in pool.map(lambda job, d: run_job(job, d, ref, gpu, cpu, timeout, net), todo, dirs):
            results.append(res)
            print(json.dumps(res), flush=True)
            if out:
                with open(out, "a") as f:
                    f.write(json.dumps(res) + "\n")
    raise SystemExit(int(any(r["payout"] is None for r in results)))


if __name__ == "__main__":  # self-check of the payout rule: python modal_run.py
    assert grade(0, "report\n1\n", "") == dict(payout=1, speedup=None, error=None)
    assert grade(1, "  Geomean speedup:      406.3x\n0\n", "")["speedup"] == "406.3"
    assert grade(1, "0\n", "x: upstream mean speedup 1.0123 valid 3/3\n") == dict(payout=0, speedup="1.0123", error=None)
    assert grade(1, "speedup over eager 1.021x, target 1.5x\n0\n", "")["speedup"] == "1.021"
    assert grade(1, "0\n1\n", "forged")["payout"] is None  # a printed 1 without exit status 0 is not a payout
    assert grade(1, "", "Traceback\nSystemExit: requires CUDA\n")["error"] == "SystemExit: requires CUDA"
    assert grade(124, "0\n", "")["error"] == "exit status 124"
    print("ok")
