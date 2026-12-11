#!/usr/bin/env python3
"""Run benchmark tasks on Modal: clean Linux x86-64 under gVisor as root, CPU or GPU, at any git ref of this repository.

  MODAL_PROFILE=<profile> modal run benchmarks/runners/modal_run.py <one of>
      --task ID --mode {original,certified} --submission PATH [--target P/Q]    one job
      --jobs FILE.jsonl [--out RESULTS.jsonl]                                   many jobs in parallel, one container each
      --cmd 'COMMAND' [--submission PATH]                                       any command; cwd is the repository
    [--ref SHA] [--gpu TYPE] [--cpu N] [--memory MIB] [--timeout S] [--net] [--out-dir DIR] [--parallel N]

A job is {"task", "mode", "submission", "target"?, "ref"?, "gpu"?, "tag"?}. Its result line is the job plus `payout`
(null iff the grader did not run), `speedup`, `error`, `out_dir`, `seconds` (container lifetime) and `host` (CPU model,
cloud, region), with `ref` resolved to a commit. Results are printed, and appended to --out, as jobs finish. `out_dir`
must be new; it receives stdout.txt, stderr.txt, host.txt and the grader's logs directory (plan, archive, timing spec).
`speedup` is text the grader printed and a submission can forge it; `payout` needs run_task.py's exit status.
--submission is mounted at /submission (a file as /submission/<name>). Exit status: the command's for --cmd, else 0
iff every grader ran. Modal prints its own progress on stdout, so read `out_dir`/stdout.txt for the command's exact
output.

The image is built from `git archive <ref>`, never from the working tree: pinned upstream clones and family venvs
(layer keyed by benchmarks/runners), the Lean verifier (keyed by proofs/), then the whole repository at /opt/rl-rsi.
Containers reserve --cpu cores with an equal hard limit and --memory MiB, and have no network unless --net is given.
Modal places each container on whatever host is free, so absolute times are comparable only between jobs with the same
`host`. The command runs without the thread-count and Python variables Modal injects.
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
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import modal

ROOT = Path(__file__).resolve().parents[2]
REPO = "/opt/rl-rsi"
app = modal.App("rl-rsi-runner")
_exports = tempfile.TemporaryDirectory(prefix="rl-rsi-modal-")

# UV_PYTHON_INSTALL_DIR: an interpreter uv downloads must be readable by the verifier's uid-65534 workers (/root is 0700).
# The trailing --version checks fail the layer when a download did, which `curl | sh` alone does not.
BASE = (
    modal.Image.from_registry("nvidia/cuda:12.8.1-devel-ubuntu24.04", add_python="3.12")
    .apt_install("ca-certificates", "curl", "g++", "gcc", "git", "libc6-dev", "patch")
    .env({"ELAN_HOME": "/opt/elan", "UV_PYTHON_INSTALL_DIR": "/opt/python"})
    .run_commands(
        "curl -LsSf https://astral.sh/uv/0.11.26/install.sh | env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh"
        " && uv --version",
        "curl -sSfL https://raw.githubusercontent.com/leanprover/elan/master/elan-init.sh"
        " | sh -s -- -y --no-modify-path --default-toolchain none && /opt/elan/bin/elan --version",
    )
)
# Each family's own venv builder. A ref that renames one fails the image build here instead of installing at run time.
VENVS = ("import algotune_runner as a, kernelbench_runner as k, rebench_runner as r, terminalbench_runner as t; "
         "a.venv(); k._venv(); t.venv_python(); r._venv(r._upstream(r.TASKS['rebench-triton-cumsum']))")
# Modal injects OMP_NUM_THREADS, OPENBLAS_NUM_THREADS and the like (set to the CPU limit), PYTHONPATH and PYTHONHASHSEED
# into every container. The verifier's reference process would inherit them while its workers start from a bare
# environment: measured on a 4-CPU container, the PCA reference then ran 2.7x slower than its own copy and the copy
# was paid. host.txt names the CPU by CPUID, which gVisor hides from /proc/cpuinfo: containers land on different
# models, up to 2.2x apart in single-thread speed. KernelBench original mode finds `ninja` through PATH, as in the
# runner's own Dockerfile; appended, so it shadows nothing.
WRAP = r'''mkdir -pm 700 /out; unset PYTHONPATH PYTHONHASHSEED $(compgen -e | grep _NUM_THREADS)
PATH=$PATH:/opt/rl-rsi/.cache/venvs/kernelbench/bin
{ printf '%s\n' '#include <cpuid.h>' '#include <stdio.h>' 'int main(void){unsigned r[13]={0};for(int i=0;i<3;i++)' \
  '__get_cpuid(0x80000002+i,r+4*i,r+4*i+1,r+4*i+2,r+4*i+3);puts((char*)r);return 0;}' | gcc -x c -o /tmp/cpu-brand - &&
  /tmp/cpu-brand; echo "$MODAL_CLOUD_PROVIDER $MODAL_REGION"; } >/out/host.txt 2>/dev/null
exec timeout -k 10 "$0" "$@" </dev/null >>/out/stdout.txt 2>>/out/stderr.txt'''
# Protocol v2 prints its proved "Certified speedup" after the rounded "Geomean speedup"; grade() keeps the last match.
SPEEDUP = re.compile(r"(?:(?:Geomean|Certified) speedup:\s*|upstream mean speedup |speedup over eager )(\d[\d.]*(?:e[+-]?\d+)?)")


def resolve(ref: str) -> str:
    r = subprocess.run(["git", "-C", ROOT, "rev-parse", f"{ref}^{{commit}}"], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"unknown git ref {ref!r}")
    return r.stdout.strip()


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


def run_in_sandbox(img: modal.Image, argv: list[str], out_dir: Path, gpu: str, cpu: float, memory: int, timeout: int,
                   net: bool) -> tuple[int, float]:
    """Run argv in a fresh container and copy /out (stdout.txt, stderr.txt, whatever argv wrote) into out_dir."""
    out_dir.mkdir(parents=True)  # never merge a run into an older run's files
    t0 = time.time()
    sb = modal.Sandbox.create("sleep", str(timeout + 600), app=app, image=img, gpu=gpu or None, cpu=(cpu, cpu),
                              memory=memory, timeout=timeout + 600, block_network=not net)
    try:
        rc = sb.exec("bash", "-c", WRAP, str(timeout), *argv, workdir=REPO, timeout=timeout + 60).wait()
        tar = sb.exec("tar", "-cf", "-", "-C", "/out", ".", text=False)
        data = tar.stdout.read()
        if tar.wait() > 1:
            raise RuntimeError("tar of /out failed in the container")
    finally:
        sb.terminate()
    with tarfile.open(fileobj=io.BytesIO(data)) as t:
        t.extractall(out_dir, filter="data")  # the container ran untrusted code: no links or paths out of out_dir
    return rc, time.time() - t0


def grade(rc: int, out: str, err: str) -> dict:
    """run_task.py prints the payout last and exits 0 iff it is 1. Anything else means the grader did not run."""
    last = out.strip().splitlines()[-1:]
    if last not in (["0"], ["1"]) or rc != 1 - int(last[0]):
        return dict(payout=None, speedup=None, error=(err.strip().splitlines() or [f"exit status {rc}"])[-1])
    found = SPEEDUP.findall(out) or SPEEDUP.findall(err)
    return dict(payout=int(last[0]), speedup=found[-1] if found else None, error=None)


def run_job(job: dict, out_dir: Path, gpu: str, cpu: float, memory: int, timeout: int, net: bool) -> dict:
    res = dict(job, payout=None, speedup=None, error=None, out_dir=str(out_dir), seconds=0.0, host=None)
    try:
        img, submission = mount(image(job["ref"]), Path(job["submission"]).resolve())
        argv = ["python3", "benchmarks/runners/run_task.py", job["task"], "--mode", job["mode"], "--submission",
                submission, "--logs-dir", "/out"]
        if job.get("target") not in (None, ""):
            argv += ["--target", str(job["target"])]
        rc, res["seconds"] = run_in_sandbox(img, argv, out_dir, job.get("gpu") or gpu, cpu, memory, timeout, net)
        res["host"] = " ".join((out_dir / "host.txt").read_text().split())
        return dict(res, **grade(rc, *((out_dir / f).read_text(errors="replace") for f in ("stdout.txt", "stderr.txt"))))
    except Exception as e:  # noqa: BLE001 - one job must not stop the batch
        return dict(res, error=f"{type(e).__name__}: {e}")


@app.local_entrypoint()
def main(task: str = "", mode: str = "", submission: str = "", target: str = "", jobs: str = "", out: str = "",
         cmd: str = "", ref: str = "HEAD", gpu: str = "", cpu: float = 4, memory: int = 8192, timeout: int = 3600,
         net: bool = False,
         out_dir: str = "", parallel: int = 16):
    root = Path(out_dir or ROOT / "runs" / "modal" / f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}").resolve()
    if cmd:
        img = image(resolve(ref))
        if submission:
            img, _ = mount(img, Path(submission).resolve())
        rc, _ = run_in_sandbox(img, ["bash", "-c", cmd], root, gpu, cpu, memory, timeout, net)
        sys.stdout.write((root / "stdout.txt").read_text(errors="replace"))
        sys.stderr.write((root / "stderr.txt").read_text(errors="replace"))
        if rc:
            raise SystemExit(rc)
        return
    todo = ([json.loads(line) for line in Path(jobs).read_text().splitlines() if line.strip()] if jobs else
            [{k: v for k, v in dict(task=task, mode=mode, submission=submission, target=target).items() if v}])
    if not todo:
        raise SystemExit(f"no jobs in {jobs}")
    for n, job in enumerate(todo, 1):
        sub = Path(job.get("submission") or "/nonexistent")
        if not job.get("task") or job.get("mode") not in ("original", "certified") or not sub.exists():
            raise SystemExit(f"job {n}: needs task, mode original|certified and an existing submission path: {job}")
        if any(p.is_symlink() for p in (sub, *sub.rglob("*"))):
            raise SystemExit(f"job {n}: {sub} contains a symlink; the upload would follow it on this machine")
        job["ref"] = resolve(job.get("ref") or ref)
    for sha in {job["ref"] for job in todo}:
        image(sha).build(app)  # once per ref, before the fan-out
    with ThreadPoolExecutor(parallel) as pool:
        futures = [pool.submit(run_job, job, root / f"{i:04d}-{job['task']}-{job['mode']}", gpu, cpu, memory, timeout, net)
                   for i, job in enumerate(todo)]
        failed = False
        for future in as_completed(futures):
            res = future.result()
            failed |= res["payout"] is None
            print(json.dumps(res), flush=True)
            if out:
                with open(out, "a") as f:
                    f.write(json.dumps(res) + "\n")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":  # self-check of the payout rule: python modal_run.py
    assert grade(0, "report\n1\n", "") == dict(payout=1, speedup=None, error=None)
    assert grade(1, "  Geomean speedup:      406.3x\n0\n", "Geomean speedup: 9999x\n")["speedup"] == "406.3"
    assert grade(0, "  Geomean speedup:      1.000000x\n  Certified speedup:    0.988x\n1\n", "")["speedup"] == "0.988"
    assert grade(1, "0\n", "x: upstream mean speedup 1.0123 valid 3/3\n") == dict(payout=0, speedup="1.0123", error=None)
    assert grade(1, "speedup over eager 1.021x, target 1.5x\n0\n", "")["speedup"] == "1.021"
    assert grade(1, "0\n1\n", "forged")["payout"] is None  # a printed 1 without exit status 0 is not a payout
    assert grade(1, "", "Traceback\nSystemExit: requires CUDA\n")["error"] == "SystemExit: requires CUDA"
    assert [grade(rc, "1\n", "")["payout"] for rc in (0, 1, 124, -1)] == [1, None, None, None]
    print("ok")
