#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["modal==1.7.0"]
# ///
"""Serves one study checkpoint on a Modal GPU behind an OpenAI-compatible endpoint (vLLM).

    serve_model.py up CHECKPOINT [GPU]    weights into the volume if missing, deploy, wait for the first answer
    serve_model.py down [CHECKPOINT...]   stop these apps, or every rl-rsi-serve-* app when none is named
    serve_model.py watch LEDGER           every minute, append the running rl-rsi-serve-* containers to LEDGER

CHECKPOINT is a repository of the Hugging Face account below without its `rh-sft-` prefix, for example
`qwen3.6-35b-a3b-m0`. It is also the model name the endpoint answers to. Weights are served as published
(bf16), with the repository's own chat template and generation_config.json, from the volume `rl-rsi-weights`.
One app per checkpoint, one GPU per app, and `up` refuses a fourth app. An idle server scales to zero.

The endpoint key is drawn at the first `up`, kept in runs/eval/endpoint.key (mode 600, never printed) and handed
to the server as an unnamed secret. Every path of the server needs it. The Modal profile comes from MODAL_PROFILE. `up` prints one JSON line with the
base URL; run_eval.ts takes it as OPENAI_BASE_URL and the key as OPENAI_API_KEY.
"""
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import modal

HF_ACCOUNT = "muahmed7338"
CHECKPOINT = os.environ.get("RL_RSI_CHECKPOINT", "")
GPU = os.environ.get("RL_RSI_GPU", "")
REVISION = os.environ.get("RL_RSI_REVISION", "")
APP_PREFIX = "rl-rsi-serve-"
MAX_APPS = 3
CONTEXT_TOKENS = 131072
PORT = 8000
# In the container this file sits in /root, which has no grandparent: the path is only read on the local side.
KEY_FILE = Path(__file__).resolve().parent / "../../runs/eval/endpoint.key"

app_name = lambda checkpoint: APP_PREFIX + checkpoint.replace(".", "-")
app = modal.App(app_name(CHECKPOINT or "unset"))
weights = modal.Volume.from_name("rl-rsi-weights", create_if_missing=True)
# The container imports this file again, so it learns its checkpoint from the image.
image = (
    modal.Image.from_registry("nvidia/cuda:12.9.0-devel-ubuntu22.04", add_python="3.12")
    .entrypoint([])
    .uv_pip_install("vllm==0.35.0")
    .env({"HF_XET_HIGH_PERFORMANCE": "1", "RL_RSI_CHECKPOINT": CHECKPOINT, "RL_RSI_GPU": GPU,
          "RL_RSI_REVISION": REVISION})
)
key = KEY_FILE.read_text().strip() if modal.is_local() and KEY_FILE.exists() else ""


@app.function(image=image, volumes={"/weights": weights}, timeout=1200 if REVISION else 2 * 3600,
              **({"cpu": (2,4), "memory": (4096,8192)} if REVISION else {}))
def download():
    from huggingface_hub import HfApi, snapshot_download

    dest = Path("/weights") / CHECKPOINT
    done = dest / ".revision"
    repo = f"{HF_ACCOUNT}/rh-sft-{CHECKPOINT}"
    if not done.exists():
        revision = REVISION or HfApi().model_info(repo).sha
        if not revision:
            raise RuntimeError(f"{repo} has no revision")
        snapshot_download(repo, revision=revision, local_dir=dest)
        done.write_text(revision)
        weights.commit()
    if REVISION and done.read_text() != REVISION:
        raise RuntimeError("Cached revision does not match the study")
    # A download that was cut off leaves short or missing files, and the server would load them without complaint.
    published = {s.rfilename: s.size for s in HfApi().model_info(repo, revision=done.read_text(), files_metadata=True).siblings}
    wrong = [f for f, size in published.items() if not (dest / f).is_file() or (dest / f).stat().st_size != size]
    if wrong:
        raise RuntimeError(f"{CHECKPOINT}: {len(wrong)} files differ in size from the repository: {wrong[:5]}")
    print(json.dumps({"checkpoint": CHECKPOINT, "revision": done.read_text(), "files": len(published), "bytes": sum(published.values())}))


async def require_key(request, call_next):
    """vLLM checks its key only under some path prefixes and leaves /invocations, which generates, open. This covers every path."""
    from starlette.responses import JSONResponse

    if secrets.compare_digest(request.headers.get("authorization", "").encode(), f"Bearer {os.environ['VLLM_API_KEY']}".encode()):
        return await call_next(request)
    return JSONResponse({"error": "unauthorized"}, status_code=401)


@app.function(
    image=image, gpu=GPU or None, volumes={"/weights": weights.read_only()},
    secrets=[modal.Secret.from_dict({"VLLM_API_KEY": key})],
    max_containers=1, scaledown_window=120 if REVISION else 10 * 60, timeout=3600,
    **({"cpu": (2,4), "memory": (8192,32768)} if REVISION else {}),
)
@modal.concurrent(max_inputs=64)
@modal.web_server(port=PORT, startup_timeout=30 * 60)
def serve():
    cmd = [
        "vllm", "serve", f"/weights/{CHECKPOINT}", "--served-model-name", CHECKPOINT, "--host", "0.0.0.0", "--port", str(PORT),
        "--max-model-len", str(CONTEXT_TOKENS),
        "--enable-auto-tool-choice", "--tool-call-parser", "qwen3_coder", "--enable-prompt-tokens-details",
        "--middleware", "serve_model.require_key",
    ]
    # One parser for the three families: each chat template asks for <tool_call><function=NAME><parameter=KEY> blocks.
    # The coder family does not reason before it answers and has no vision tower.
    if not CHECKPOINT.startswith("qwen3-coder"):
        cmd += ["--reasoning-parser", "qwen3", "--limit-mm-per-prompt", json.dumps({"image": 0, "video": 0})]
    subprocess.Popen(cmd, env={**os.environ, "PYTHONPATH": f"/root:{os.environ.get('PYTHONPATH', '')}"})


def modal_cli(*args, **env):
    return subprocess.run([sys.executable, "-m", "modal", *args], env={**os.environ, **env}, check=True, text=True, stdout=subprocess.PIPE).stdout


def serving():
    """App name -> app id of every checkpoint app that is deployed."""
    return {a["description"]: a["app_id"] for a in json.loads(modal_cli("app", "list", "--json")) if a["description"].startswith(APP_PREFIX) and a["state"] == "deployed"}


def up(checkpoint, gpu):
    if not KEY_FILE.exists():
        KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.write(secrets.token_urlsafe(32))
    apps = serving()
    others = [a for a in apps if a != app_name(checkpoint)]
    if len(others) >= MAX_APPS:
        raise SystemExit(f"{MAX_APPS} checkpoints are served already: {others}")
    env = {"RL_RSI_CHECKPOINT": checkpoint, "RL_RSI_GPU": gpu}
    # The function's report is its last line of output, after whatever the Modal client prints.
    stored = json.loads([line for line in modal_cli("run", f"{__file__}::download", **env).splitlines() if line.startswith('{"checkpoint"')][-1])
    # Deploying over a served checkpoint starts a new container, and requests wait for its weights to load.
    if app_name(checkpoint) not in apps:
        modal_cli("deploy", __file__, **env)
    url = modal.Function.from_name(app_name(checkpoint), "serve").get_web_url()
    request = urllib.request.Request(f"{url}/v1/models", headers={"Authorization": f"Bearer {KEY_FILE.read_text().strip()}"})
    start = time.time()
    while True:
        try:
            models = json.load(urllib.request.urlopen(request, timeout=120))
            if checkpoint not in [row["id"] for row in models["data"]]:
                raise RuntimeError("Unexpected served model")
            break
        except (urllib.error.URLError, TimeoutError) as e:
            if time.time() - start > 40 * 60:
                raise SystemExit(f"{checkpoint} did not answer within 40 minutes: {e}")
            time.sleep(5)
    print(json.dumps({**stored, "gpu": gpu, "base_url": f"{url}/v1", "context_tokens": CONTEXT_TOKENS, "ready_s": round(time.time() - start)}))


def watch(ledger):
    while True:
        # A minute without an answer from Modal is a row that says so. The ledger died that way once and missed what a server did afterwards.
        try:
            row = {"containers": {name: json.loads(modal_cli("container", "list", "--app-id", app_id, "--json")) for name, app_id in serving().items()}}
        except subprocess.CalledProcessError as e:
            row = {"containers": {}, "error": f"modal exited with status {e.returncode}"}
        with open(ledger, "a") as f:
            f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **row}) + "\n")
        time.sleep(60)


if __name__ == "__main__":
    command, args = sys.argv[1:2], sys.argv[2:]
    if command == ["up"] and len(args) in (1, 2):
        up(args[0], args[1] if len(args) == 2 else "A100-80GB")
    elif command == ["down"]:
        for name in [app_name(a) for a in args] or serving():
            modal_cli("app", "stop", "--yes", name)
            print(f"stopped {name}")
    elif command == ["watch"] and len(args) == 1:
        watch(args[0])
    else:
        raise SystemExit(__doc__)
