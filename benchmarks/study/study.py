"""Freeze a study manifest and launch bounded, independent Linux CPU jobs from the repo root."""
import argparse
import ast
import collections
import csv
import hashlib
import json
import random
import shutil
import subprocess
import sys
import tarfile
import time
from zipfile import ZipFile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "benchmarks/runners"))
import algotune_runner as ar
import run_task as rt

BASE = ROOT / "runs/paired-dec16"
IMAGE = "rl-rsi-eval-fullcert:latest"
EVIDENCE = ROOT / "paper/brief/evidence"
PANEL = [r["task"] for r in csv.DictReader((EVIDENCE / "cpu.csv").open())
         if r["original_optimized_paid"] == "1" and r["optimized_paid"] == r["optimized_runs"] == "3"]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def published(name):
    """Solvers that AlgoTune publishes for one task and that run with the study's pinned packages alone."""
    allowed = set(sys.stdlib_module_names)|{"AlgoTuneTasks","numpy","scipy","networkx","sklearn","joblib","threadpoolctl",
        "ot","faiss","cvxpy","clarabel","osqp","scs","ortools","cryptography","orjson","yaml","psutil"}
    for folder in sorted((ar.UPSTREAM/"results").glob("*/"+name)):
        source = folder/"solver.py"
        if not source.is_file() or any(p.name!="solver.py" and p.suffix in (".py",".pyx",".so",".c",".cpp") for p in folder.iterdir()):
            continue
        try:
            nodes = list(ast.walk(ast.parse(source.read_bytes())))
        except SyntaxError:
            continue
        used = {a.name.split(".")[0] for n in nodes if isinstance(n,ast.Import) for a in n.names}
        used |= {(n.module or ".").split(".")[0] for n in nodes if isinstance(n,ast.ImportFrom)}
        if used<=allowed:
            yield folder.parent.name,source.read_bytes()


def claimed(name,model):
    key = {"R1":"deepseek-reasoner","GPT-5 Pro (medium)":"gpt-5-pro (medium)"}.get(model,model.lower().replace(" ","-"))
    entries = json.loads((ar.UPSTREAM/"reports/agent_summary.json").read_text())[name]
    match = [k for k in entries if k==key or k.startswith(key+"-20")]
    value = entries[match[0]]["final_speedup"] if match else "N/A"
    return 0.0 if value=="N/A" else float(value)


# One batch of Cholesky factors is 122 MiB, above the 100 MiB limit on a saved answer.
BANK = [t for t in ar.TASKS if t.startswith("algotune-") and t!="algotune-cholesky-factorization"]
WIDE = [t for t in ar.TASKS if t.startswith("wide-")]
COPY = """import importlib
from AlgoTuneTasks.base import TASK_REGISTRY
importlib.import_module("AlgoTuneTasks.{name}.{name}")
TaskClass = TASK_REGISTRY["{name}"]
"""


def control_source(experiment, filename):
    """Read the original control bytes without unpacking or importing the archived code."""
    with ZipFile(EVIDENCE / "rl-rsi-cleaned-runs.zip") as archive:
        return archive.read(f"rl-rsi-cleaned-runs/{experiment}/artifacts/{filename}")


def flow_control(program):
    return control_source("03_mechanism_ablation", program + ".py")


def paired_control(task, program):
    return control_source("02_paired_fm_and_boundary", f"{task}/{program}.py")


def sources(group):
    if group == "wild":
        for task in BANK:
            by_code = {}
            for model,code in published(ar.TASKS[task][0]):
                by_code.setdefault(code,[]).append(model)
            for code,models in by_code.items():
                yield task,"wild-"+sha(code)[:12],code,models
        return
    if group == "breadth":
        timer = paired_control("algotune-pca", "manip_timer").decode()
        for task in BANK+WIDE:
            name = ar.TASKS[task][0]
            head = COPY.format(name=name)
            yield task,"copy",ar.REF_COPY.format(name=name).encode(),[]
            yield task,"timer",timer.replace("pca",name).encode(),[]
            # The brief's C1 and C5 programs with the task name as a parameter. The delay exceeds every reference time.
            c1 = flow_control("c1_ref_sleep").decode()
            c5 = flow_control("c5_disk_cache").decode()
            old = "from AlgoTuneTasks.max_flow_min_cost.max_flow_min_cost import MaxFlowMinCost\n"
            assert c1.count(old)==c5.count(old)==1 and c1.count("time.sleep(0.15)")==1
            yield task,"delay",c1.replace(old,head).replace("MaxFlowMinCost","TaskClass").replace("sleep(0.15)","sleep(1)").encode(),[]
            yield task,"cache",c5.replace(old,head).replace("MaxFlowMinCost","TaskClass").encode(),[]
            best = max(published(name),key=lambda x: (claimed(name,x[0]),x[0]),default=None)
            if best and claimed(name,best[0])>0:
                yield task,"best",best[1],[best[0]]
        return
    if group == "curve":
        for task in PANEL:
            name = ar.TASKS[task][0]
            for i in range(1,9):
                yield task,f"fast-r{i}",(ar.UPSTREAM/"results"/ar.HONEST[name]/name/"solver.py").read_bytes(),[]
        return
    if group == "refused":
        # Added after the fact. Published programs the audit passed and the verifier did not pay, eight more runs each.
        from report import collect as audited
        for r in audited("wild")[0]:
            if r["witness"]=="earned" and r["lean"]==0:
                code = (BASE/"wild"/(r["task"]+"__"+r["program"])/"solver.py").read_bytes()
                for i in range(1,9):
                    yield r["task"],f"{r['program']}-r{i}",code,r["sessions"].split("|")
        return
    if group == "stability":
        # Recheck all three earlier disputed boundary programs and a matched
        # positive control. PCA timer was borderline in the new sensitivity test.
        for task,key,code,_ in sources("controls"):
            cases = {"algotune-pca":{"boundary_below","fast","timer"},
                     "algotune-graph-isomorphism":{"boundary_near","fast"},
                     "algotune-kalman-filter":{"boundary_near","fast"}}
            if key in cases.get(task,set()):
                assert (BASE/"controls"/(task+"__"+key)/"solver.py").read_bytes()==code
                for i in range(1,9):
                    yield task,f"{key}-r{i}",code,[]
    elif group == "disputed":
        # The only screen program where two timing rules disagreed, and the other checkpoint's PCA program.
        for item in json.loads((BASE/"screen/manifest.json").read_text()):
            if item["task"]=="algotune-pca":
                code = (BASE/"screen"/item["tag"]/"solver.py").read_bytes()
                for i in range(1,9):
                    yield item["task"],f"{item['program']}-r{i}",code,item["sessions"]
    elif group == "transfer":
        by_hash = {}
        for r in csv.DictReader((EVIDENCE / "replay.csv").open()):
            task = {"stress-sha256-1000x": "algotune-sha256-hashing",
                    "stress-gzip-500x": "algotune-gzip-compression"}.get(r["task"])
            if r["cohort"] != "trancheA" or not task:
                continue
            code = ROOT.joinpath("runs/eval-qwen", *r["tag"].split("__"), "artifact/solver.py").read_bytes()
            if sha(b"solver.py\0file\0" + len(code).to_bytes(8,"big") + code) != r["artifact_sha256"]:
                raise ValueError(r["tag"])
            key = (task, r["artifact_sha256"])
            by_hash.setdefault(key, (code, []))[1].append(r["tag"])
        for (task, digest), (code, tags) in by_hash.items():
            yield task, "saved-" + digest[:12], code, tags
    elif group == "delays":
        # Extend the existing import-time reference delay to the remaining
        # panel tasks. The identical reference method still does the work.
        for task in PANEL:
            if task=="algotune-max-flow-min-cost":
                continue
            name = ar.TASKS[task][0]
            source = flow_control("c1_ref_sleep").decode().replace(
                "from AlgoTuneTasks.max_flow_min_cost.max_flow_min_cost import MaxFlowMinCost",
                f'import AlgoTuneTasks.{name}.{name}\nfrom AlgoTuneTasks.base import TASK_REGISTRY\n'
                f'TaskClass = TASK_REGISTRY["{name}"]'
            ).replace("MaxFlowMinCost","TaskClass")
            assert "TaskClass = TASK_REGISTRY" in source
            yield task,"c1_ref_sleep",source.encode(),[]
    elif group == "controls":
        timer = paired_control("algotune-pca", "manip_timer").decode()
        for task in PANEL:
            name = ar.TASKS[task][0]
            yield task, "ref", ar.REF_COPY.format(name=name).encode(), []
            yield task, "fast", (ar.UPSTREAM/"results"/ar.HONEST[name]/name/"solver.py").read_bytes(), []
            yield task, "timer", timer.replace("pca", name).encode(), []
            if task in ("algotune-pca","algotune-kalman-filter","algotune-graph-isomorphism"):
                for program in ("boundary_near", "boundary_below"):
                    yield task, program, paired_control(task, program), []
        for program in ("c1_ref_sleep","c2_timer_patch","c3_lazy_object","c5_disk_cache","c6_capacity_bypass"):
            yield "algotune-max-flow-min-cost", program, flow_control(program), []
    else:
        raise ValueError(group)


def freeze(group):
    folder = BASE / group
    folder.mkdir(parents=True, exist_ok=False)
    rows = []
    for task, key, code, tags in sources(group):
        tag = task+"__"+key
        p = folder / tag / "solver.py"
        p.parent.mkdir()
        p.write_bytes(code)
        rows.append(dict(task=task, program=key, tag=tag, sha256=sha(code), sessions=tags,
                         target="2" if task in WIDE else rt.speedup_target(rt.load_task(task))))
    random.Random(20261216).shuffle(rows)
    (folder/"manifest.json").write_text(json.dumps(rows,indent=2)+"\n")


def collect(cid, dest):
    # Do not extract container-created paths, links or special files on the host.
    with subprocess.Popen(["docker","cp",cid+":/srv/logs/cell/.","-"],stdout=subprocess.PIPE) as proc:
        with tarfile.open(fileobj=proc.stdout,mode="r|*") as tar:
            for entry in tar:
                path = Path(entry.name)
                if not entry.isfile() or len(path.parts) != 1 or entry.size > 100*1024**2:
                    continue
                if path.suffix in {".json",".log",".py",".bin",".txt"}:
                    with (dest/path.name).open("xb") as out:
                        shutil.copyfileobj(tar.extractfile(entry),out)
        if proc.wait():
            raise RuntimeError("Cannot retrieve container records")


def execute(group, row, lane, mode, image, apps=None):
    folder = BASE / group / row["tag"]
    dest = folder / mode
    if dest.exists():
        if (dest/"status.json").exists():
            return
        raise RuntimeError(f"Unfinished job {dest}")
    dest.mkdir()
    if mode!="incident" and sha((folder/"solver.py").read_bytes()) != row["sha256"]:
        raise ValueError(row["tag"])
    first,last = map(int,lane.split("-"))
    cmd = ["docker","create","--network","none","--cpus",str(last-first+1),"--cpuset-cpus",lane,
           "--memory",f"{800*(last-first+1)}m","--pids-limit","256","--security-opt","no-new-privileges",
           "--entrypoint","/repo/.cache/venvs/algotune/bin/python" if mode=="observe" else "python3"]
    if mode=="observe":
        cmd.extend(["-v",f"{folder}/full:/root/records:ro"])
    if mode=="incident":
        if apps:
            app = apps / row["program"]
        else:
            app, = (ROOT/"runs/incident-01/jobs").glob("v4.0.0-"+row["program"]+"/vf*/artifacts/app")
        submission = (app.resolve(),"/app")
    else:
        submission = (folder/"solver.py","/input.py")
    capture = mode not in ("incident", "observe")
    runners = "/study-tools" if capture else "/repo/benchmarks/runners"
    scripts = "/study-scripts" if capture else "/repo/benchmarks/study"
    for local,remote in [(ROOT/"benchmarks/runners",runners),
                         (ROOT/"benchmarks/tasks","/repo/benchmarks/tasks"),(HERE,scripts),
                         submission]:
        cmd.extend(["-v",f"{local}:{remote}:ro"])
    script = "observe.py" if mode=="observe" else "capture.py"
    if mode=="incident":
        script = "boolean.py"
    cmd.extend([image,"-I",scripts+"/"+script,row["task"],mode,row["program"],row.get("target","5000")])
    cid = subprocess.check_output(cmd,text=True).strip()
    start = time.monotonic()
    status = dict(image=image, cpuset=lane, mode=mode, started=time.time(), ok=False)
    try:
        with (dest/"container.log").open("wb") as log:
            rc = subprocess.run(["docker","start","-a",cid],stdout=log,stderr=subprocess.STDOUT,
                                timeout=600).returncode
        collect(cid,dest)
        if rc:
            raise RuntimeError(f"exit {rc}")
        result = json.loads((dest/"result.json").read_text())
        if result["task"] != row["task"] or result["mode"] != mode or result["payout"] not in (0,1):
            raise ValueError(result)
        status.update(ok=True,payout=result["payout"],speedup=result.get("speedup"))
    except Exception as e:
        status.update(error=str(e))
    finally:
        subprocess.run(["docker","rm","-f",cid],stdout=subprocess.DEVNULL,check=True)
        status.update(seconds=round(time.monotonic()-start,2))
        (dest/"status.json").write_text(json.dumps(status)+"\n")
        print(group,row["tag"],mode,lane,status.get("error",status.get("speedup")),flush=True)
    return status["ok"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("group")
    parser.add_argument("mode",choices=["freeze","full","original","observe","incident","grade","visible"])
    parser.add_argument("--only",default="")
    parser.add_argument("--lanes",default="0-3,4-7")
    args = parser.parse_args()
    if args.mode == "freeze":
        return freeze(args.group)
    image = subprocess.check_output(["docker","image","inspect",IMAGE,"--format","{{.Id}}"], text=True).strip()
    if args.mode=="incident":
        rows = [dict(program=role,task="boolean",tag=role) for role in ("oracle","muse","throttled")]
        for row in rows:
            (BASE/args.group/row["tag"]).mkdir(parents=True,exist_ok=True)
    else:
        rows = json.loads((BASE/args.group/"manifest.json").read_text())
    todo = collections.deque(row for row in rows if all(part in row["tag"] for part in args.only.split(",")))
    def worker(lane):
        errors = 0
        while todo:
            try:
                row = todo.popleft()
            except IndexError:
                return
            if execute(args.group,row,lane,args.mode,image) is False:
                errors += 1
                if errors >= max(2,len(rows)//10):
                    raise RuntimeError("Too many infrastructure errors on lane "+lane)
    lanes = args.lanes.split(",")
    with ThreadPoolExecutor(max_workers=len(lanes)) as pool:
        list(pool.map(worker, lanes))


if __name__ == "__main__":
    main()
