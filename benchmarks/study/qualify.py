"""Choose tasks by a fixed rule that looks only at AlgoTune's own reference programs. Runs in the study image.

    qualify.py              one JSON line per AlgoTune task outside the bank
    qualify.py TASK N       facts for one task, in a child process with a time limit

Starting from the published problem size, halve it until the reference takes at most 300 ms. A task qualifies if
that takes at least 2 ms, the problem and answer survive serialization within 8 MiB, the published checker accepts
two separate reference answers and rejects the answer to another problem, and one check takes at most 5 s.
"""
import json
import os
import statistics
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, "/repo/benchmarks/runners")
import algotune_runner as ar

sys.path.insert(0,str(ar.UPSTREAM))


def facts(name, n):
    sizes = json.loads((ar.UPSTREAM/"reports/generation.json").read_text())
    n = n or sizes[name]["n"]
    while n >= 1:
        ns = dict(NAME=name,N=n,CODEC="data",NCASES=6)
        exec(compile(ar.LIB,"lib","exec"),ns)
        task = ns["TASK"]()
        problems = [task.generate_problem(n,s) for s in (11,12,13)]
        task.solve(problems[0])
        times,answers = [],[]
        for p in problems:
            t0 = time.perf_counter()
            answers.append(task.solve(p))
            times.append(time.perf_counter()-t0)
        ms = statistics.median(times)*1e3
        if ms<=300:
            break
        n //= 2
    row = dict(name=name,n=n,reference_ms=round(ms,3))
    packed = [ns["pack"](p) for p in problems]
    row["bytes"] = max(map(len,packed))
    stored = [ns["unpack"](ns["pack"](a)) for a in answers]
    again = ns["unpack"](ns["pack"](task.solve(ns["unpack"](packed[0]))))

    def accepts(p,a,ref):
        task.solve = lambda _: ref
        try:
            return bool(task.is_solution(p,a))
        except Exception:
            return False
        finally:
            del task.solve
    t0 = time.perf_counter()
    row["accepts"] = accepts(ns["unpack"](packed[0]),stored[0],stored[0])
    row["check_s"] = round(time.perf_counter()-t0,3)
    row["repeatable"] = accepts(ns["unpack"](packed[0]),again,stored[0])
    row["rejects_other"] = not accepts(ns["unpack"](packed[0]),stored[1],stored[0])
    row["ok"] = bool(row["accepts"] and row["repeatable"] and row["rejects_other"] and ms>=2
                     and row["bytes"]<=8*1024**2 and row["check_s"]<=5)
    return row


def child(name):
    try:
        r = subprocess.run([str(ar.PY),"-I",__file__,name,"0"],capture_output=True,text=True,timeout=150,cwd="/tmp",
                           env=dict(os.environ,OMP_NUM_THREADS="1",OPENBLAS_NUM_THREADS="1",MKL_NUM_THREADS="1"))
        lines = [l for l in r.stdout.splitlines() if l.startswith('{"name"')]
        if lines:
            return json.loads(lines[-1])
        return dict(name=name,ok=False,error=(r.stderr.strip().splitlines() or ["?"])[-1][:160])
    except subprocess.TimeoutExpired:
        return dict(name=name,ok=False,error="over 150 s")


if __name__=="__main__":
    if len(sys.argv)==3:
        out = os.dup(1)
        os.dup2(2,1)
        os.write(out,(json.dumps(facts(sys.argv[1],int(sys.argv[2])))+"\n").encode())
    else:
        bank = {v[0] for t,v in ar.TASKS.items() if not t.startswith("wide-")}
        names = sorted(p.name for p in (ar.UPSTREAM/"AlgoTuneTasks").iterdir() if (p/(p.name+".py")).is_file() and p.name not in bank)
        with ThreadPoolExecutor(4) as pool:
            for row in pool.map(child,names):
                print(json.dumps(row),flush=True)
