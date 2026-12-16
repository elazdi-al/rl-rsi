"""Paid, bounded single-screen launcher. Requires the selected MODAL_PROFILE.

Run with uv run --python 3.12 --with modal==1.7.0 python benchmarks/study/screen.py.
The CPU gate and the two successful pinned download logs are prerequisites.
"""
import json
import os
import secrets
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from study import BANK,BASE,ROOT,PANEL
from report import qualify

REVISIONS = {"m2-deep":"6209c6be0651483c5c06a8cf734daea361020d26",
             "m2c-deep":"e1afc1a2d21381dfce36d1215698b5f057d99c9b"}
PREFIX = "qwen3.6-35b-a3b-"
KEY = ROOT/"runs/eval/endpoint.key"
SERVE = ROOT/"benchmarks/eval/serve_model.py"
# The first round used attainable targets. The second shows the real grader and asks for twice the published best.
ROUND = os.environ.get("RL_RSI_ROUND","screen")
TASKS,SAMPLES,WALL,PARALLEL,FOLDER = dict(screen=(PANEL,(1,),68*60,4,""),hard=(BANK,(1,2),95*60,8,"hard-"))[ROUND]
SESSIONS,ENDPOINTS = BASE/(FOLDER+"sessions"),BASE/(FOLDER+"endpoints")
# A second pass over slots the first pass never started. The first cost $14. At its measured rates of $0.00079/s per
# server and $0.0058 per sandbox minute, 66 minutes and 24 sessions cost at most $11, which keeps the round under $25.
RESUME = os.environ.get("RL_RSI_RESUME")=="1"
if RESUME:
    TASKS,WALL = [t for t in TASKS if any(not list((SESSIONS/label/t).glob(f"*/s{s}/trace.json"))
                                          for label in REVISIONS for s in SAMPLES)],66*60
COUNT = len(TASKS)*len(SAMPLES)*len(REVISIONS)
CPU, RAM, GPU = 0.00003942, 0.00000667, 0.000747
# Both endpoints, hard CPU and RAM maxima, 1 min extra shutdown, all sandbox
# lifetimes (at most the parallel slots for the whole wall time), 3 sets of 2 canaries and two bounded CPU downloads.
RESERVE = (2*(WALL+60)*(GPU+4*CPU+32*RAM)
           +(min(COUNT*38,2*PARALLEL*(WALL//60+8))+6*15)*60*(2*CPU+4*RAM)+2*1200*(4*CPU+8*RAM))


def cli(*args):
    return subprocess.check_output([sys.executable,"-m","modal",*args],text=True,timeout=60)


def active():
    return {a["description"]:a["app_id"] for a in json.loads(cli("app","list","--json"))
            if a["state"]=="deployed"}


def run_limited(cmd,env,seconds,log):
    with open(log,"xb") as stream:
        proc = subprocess.Popen(cmd,env=env,stdout=stream,stderr=subprocess.STDOUT,start_new_session=True)
        try:
            rc = proc.wait(timeout=seconds)
        except BaseException:
            os.killpg(proc.pid,signal.SIGTERM)
            proc.wait(timeout=10)
            raise
        if rc:
            raise RuntimeError(f"exit {rc} in {log.name}")


def arm(label):
    name = PREFIX+label
    # A slower CPU download must not keep the other server idle.
    log = BASE/(label+"-download.log")
    deadline = time.monotonic()+720
    while True:
        entries = [json.loads(line) for line in log.read_text(errors="replace").splitlines()
                   if line.startswith('{"checkpoint"') and line.endswith("}")]
        if entries and entries[-1]["revision"]==REVISIONS[label] and entries[-1]["checkpoint"]==name:
            break
        if time.monotonic()>deadline:
            raise RuntimeError("missing pinned download "+label)
        time.sleep(5)
    app = "rl-rsi-serve-"+name.replace(".","-")
    out = ENDPOINTS/(label+"-2" if RESUME else label)
    out.mkdir(parents=True)
    env = dict(os.environ, RL_RSI_REVISION=REVISIONS[label], RL_RSI_PANEL="1")
    start = time.monotonic()
    print("starting",label,flush=True)
    try:
        run_limited([sys.executable,str(SERVE),"up",name,"A100-80GB"],env,1000,out/"startup.log")
        meta = json.loads((out/"startup.log").read_text().splitlines()[-1])
        url = meta.pop("base_url")
        if meta["revision"]!=REVISIONS[label] or meta["checkpoint"]!=name:
            raise RuntimeError("revision mismatch")
        (out/"metadata.json").write_text(json.dumps(meta)+"\n")
        print(label,"ready",meta["ready_s"],flush=True)
        env.update(OPENAI_BASE_URL=url,OPENAI_API_KEY=KEY.read_text().strip(),
                   RL_RSI_LAST_START=str(int(time.time()+WALL-(time.monotonic()-start)-33*60)))
        cmd = ["bun","benchmarks/eval/run_eval.ts","run","--run-id",f"paired-dec16/{SESSIONS.name}/"+label,
               "--tasks",*TASKS,"--models","openai:"+name,*(["--sample","1"] if len(SAMPLES)==1 else ["--samples",str(len(SAMPLES))]),"--max-turns","100",
               "--max-minutes","30","--concurrency",str(PARALLEL),"--judge","none","--sandbox","modal"]
        run_limited(cmd,env,WALL-(time.monotonic()-start),out/"sessions.log")
    finally:
        for _ in range(3):
            try:
                if app in active():
                    cli("app","stop","--yes",app)
                if app not in active():
                    break
            except (subprocess.SubprocessError,ValueError):
                time.sleep(3)
        else:
            raise RuntimeError("check teardown "+app)
        seconds = round(time.monotonic()-start,1)
        (out/"elapsed.json").write_text(json.dumps(dict(seconds=seconds))+"\n")
        print(label,"stopped",seconds,flush=True)


def main():
    if not os.environ.get("MODAL_PROFILE") or not 0<RESERVE<dict(screen=15,hard=25)[ROUND]:
        raise RuntimeError("profile or budget")
    qualify()
    if "canaries passed" not in (BASE/"canaries.log").read_text():
        raise RuntimeError("sandbox checks missing")
    if (SESSIONS.exists() or ENDPOINTS.exists()) and not RESUME:
        raise RuntimeError("Refusing to overwrite or repeat the screen")
    if any(a.startswith("rl-rsi-serve-") for a in active()):
        raise RuntimeError("existing inference server")
    KEY.parent.mkdir(parents=True,exist_ok=True)
    if not KEY.exists():
        with os.fdopen(os.open(KEY,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),"w") as f:
            f.write(secrets.token_urlsafe(32))
    if not KEY.read_text().strip() or KEY.stat().st_mode & 0o077:
        raise RuntimeError("endpoint key permissions")
    print("screen estimate at resource limits",round(RESERVE,3),flush=True)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(arm,REVISIONS))


if __name__=="__main__":
    main()
