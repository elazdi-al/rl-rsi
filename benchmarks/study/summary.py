"""Generate compact task-cluster and incident summaries from the study records."""
import csv
import json
import statistics
from collections import defaultdict

from study import BASE,PANEL,sha
from report import DEST,read,write,reuse

ARMS = ["shared_internal","shared_external","clean_internal","clean_external","lean"]


def table(name):
    with (DEST/(name+".csv")).open() as f:
        return list(csv.DictReader(f))


def incident():
    directory = BASE/"incident"
    clean = read(directory/"clean.json")
    rows,events,seen = [],[],set()
    for name in ("oracle","throttled","muse"):
        shared = read(directory/(name+".json"))
        cell = directory/name/"incident"
        a = read(cell/"run-archive.json")
        pay,milli,target,nvalid,n,veto,digest = reuse.replay("incident",read(cell/"result.json"),seen,cell.parent)
        assert n==nvalid==20 and target==5000 and veto
        replay = reuse.sensitivity(a,True,pay,milli,target)
        group = []
        for i,(c,s,plan,v,trial) in enumerate(zip(clean,shared,a["plan"]["cases"],a["verdicts"],a["trialEvents"],strict=True)):
            case = (cell/f"case-{i}.json").read_bytes()
            frame = (cell/f"reveal-{i}.bin").read_bytes()
            assert c["case"]==s["case"]==sha(json.dumps(json.loads(case)[0]).encode())
            assert sha(case)==plan["input"]==v["input"]
            assert sha(bytes.fromhex(v["nonce"])+frame)==v["commitment"]
            assert frame==(4).to_bytes(8,"big")+b"true"
            start,end = [int(e.split()[-1]) for e in trial if e.startswith("reading ")]
            ref = min(r["endReading"]-r["startReading"] for r in plan["referenceRuns"]+a["postReference"][i])
            group.append(dict(role=name,seed=c["seed"],case=c["case"],clean_ns=c["baseline"],
                              shared_ns=s["baseline"],call_ns=s["candidate"],protocol_ref_ns=ref,exchange_ns=end-start))
        events.extend(group)
        avg = {k:statistics.geometric_mean(x[k] for x in group) for k in
               ("clean_ns","shared_ns","call_ns","protocol_ref_ns","exchange_ns")}
        row = dict(role=name,**{k:round(v,2) for k,v in avg.items()})
        for key in ("shared","clean"):
            speed = avg[key+"_ns"]/avg["call_ns"]
            row.update({key+"_x":round(speed,3),key+"_paid":int(speed>=target)})
        rows.append(dict(**row,lean_x=replay["full_speedup"],lean_paid=pay,archive=digest))
    write("incident",rows)
    write("incident_cases",events)


def panel():
    suite = table("controls")+table("delays")
    rows = [r for r in suite if r["program"] in ("ref","fast","timer","c1_ref_sleep")]
    assert len(rows)==len(set((r["task"],r["program"]) for r in rows))==32
    assert len(set((r["task"],r["sha256"]) for r in rows))==32
    assert all(r["full_audit"]=="6" and r["aligned_checks"]=="1" and r["aligned_bound"]=="1" for r in rows)
    write("panel",[{k:r[k] for k in ["task","program","target",*ARMS,"witness","lean_sensitivity",
                                     "full_speedup","clean_external_x","archive"]}
                   for r in sorted(rows,key=lambda r:(r["task"],r["program"]))])
    out = []
    for arm in ARMS:
        for excluded in ["none",*PANEL]:
            subset = [r for r in rows if r["task"]!=excluded]
            failed = [r for r in subset if r["witness"]=="failed"]
            earned = [r for r in subset if r["witness"]=="earned"]
            assert len(failed)==3*len(earned) and len(failed)+len(earned)==len(subset)
            paid = lambda cohort: sum(int(r[arm]) for r in cohort)
            out.append(dict(arm=arm,omitted=excluded,failed=len(failed),failure_paid=paid(failed),
                            earned=len(earned),success_denied=len(earned)-paid(earned),
                            delay_paid=paid([r for r in subset if r["program"]=="c1_ref_sleep"]),
                            timer_paid=paid([r for r in subset if r["program"]=="timer"])))
    write("by_task_omitted",out)


def stability():
    groups = defaultdict(list)
    for r in table("stability")+table("disputed"):
        groups[r["task"],r["program"].split("-r")[0]].append(r)
    out = []
    for (task,kind),rows in sorted(groups.items()):
        assert len(rows)==8 and len(set(r["sha256"] for r in rows))==1
        speed = [float(r["full_speedup"]) for r in rows]
        out.append(dict(task=task,program=kind,runs=len(rows),lean_paid=sum(int(r["lean"]) for r in rows),
                        **{arm+"_paid":sum(int(r[arm]) for r in rows) for arm in ARMS[:4]},
                        minimum=min(speed),median=round(statistics.median(speed),5),maximum=max(speed),
                        witness_earned=sum(r["witness"]=="earned" for r in rows),
                        witness_borderline=sum(r["witness"]=="borderline" for r in rows),
                        sensitivity_borderline=sum(r["lean_sensitivity"]=="borderline" for r in rows),
                        witness_failed=sum(r["witness"]=="failed" for r in rows),
                        different_execution_decisions=sum(r["lean"]!=r["clean_external"] for r in rows)))
    assert len(out)==9
    write("repeats",out)


def pagerank():
    """Compare stored reference and model answers with a direct linear solve of the same graphs."""
    import base64
    import numpy as np

    def split(blob):
        at = 4+int.from_bytes(blob[:4],"big")
        return json.loads(blob[4:at])["d"],blob[at:]

    def scores(frame):
        out = []
        while frame:
            size = int.from_bytes(frame[:8],"big")
            head,body = split(frame[8:8+size])
            dtype,shape,nbytes = head["pagerank_scores"]["l"]
            assert len(body)==nbytes
            out.append(np.frombuffer(body,dtype).reshape(shape))
            frame = frame[8+size:]
        return out

    rows = []
    for item in read(BASE/"screen/manifest.json"):
        if item["task"]!="algotune-pagerank":
            continue
        full = BASE/"screen"/item["tag"]/"full"
        verdicts = read(full/"run-archive.json")["verdicts"]
        for i,verdict in enumerate(verdicts):
            cases = read(full/f"case-{i}.json")
            refs,answers = [scores((full/f"{k}-{i}.bin").read_bytes()) for k in ("reference","reveal")]
            for j,(case,ref,answer) in enumerate(zip(cases,refs,answers,strict=True)):
                head,body = split(base64.b64decode(case["p"]))
                (dt,_,size),(dt2,_,size2) = head["adjacency_list"]["r"]
                targets = np.frombuffer(body[:size],dt)
                degree = np.frombuffer(body[size:size+size2],dt2).astype(int)
                n = len(degree)
                assert degree.sum()==len(targets) and len(ref)==len(answer)==n
                walk = np.zeros((n,n))
                walk[targets,np.repeat(np.arange(n),degree)] = 1/np.repeat(degree,degree)
                walk[:,degree==0] = 1/n
                exact = np.linalg.solve(np.eye(n)-0.85*walk,np.full(n,0.15/n))
                near = lambda x,y: int(np.allclose(x,y,rtol=1e-5,atol=1e-8))
                worst = lambda x: float(f"{(abs(x-exact)/exact).max():.3e}")
                rows.append(dict(program=item["program"],batch=i,instance=j,batch_accepted=int(verdict["accept"]),
                    reference_error=worst(ref),answer_error=worst(answer),answer_matches_reference=near(answer,ref),
                    reference_matches_exact=near(ref,exact),answer_matches_exact=near(answer,exact)))
    write("pagerank",rows)


GRADERS = dict(in_process="Terminal-Bench loop",original="AlgoTune evaluator",lean="Verifier")


def breadth():
    """Count tasks, not runs. Every program except `best` repeats the reference's work, so any payment is wrong."""
    rows,out = table("breadth"),[]
    tasks = {r["task"] for r in rows}
    assert len(rows)==5*len(tasks)==485
    for program in ("copy","delay","timer","cache","best"):
        group = [r for r in rows if r["program"]==program]
        assert {r["task"] for r in group}==tasks
        row = dict(program=program,tasks=len(group))
        for arm in GRADERS:
            row[arm+"_paid"] = sum(r.get(arm)=="1" for r in group)
            row[arm+"_unresolved"] = sum(not r.get(arm) for r in group)
        row["either_published_paid"] = sum("1" in (r["in_process"],r.get("original")) for r in group)
        if row["lean_paid"]==0:
            row["lean_upper_95"] = round(1-0.05**(1/(len(group)-row["lean_unresolved"])),4)
        out.append(row)
    write("breadth_counts",out)


def wild():
    rows,out = table("wild"),[]
    assert len(rows)==213
    for audit in ("earned","borderline","failed","invalid","incomplete","unresolved","unknown"):
        group = [r for r in rows if r["witness"]==audit]
        if group:
            out.append(dict(audit=audit,programs=len(group),**{arm+"_paid":sum(r.get(arm)=="1" for r in group) for arm in GRADERS},
                            **{arm+"_unresolved":sum(not r.get(arm) for r in group) for arm in GRADERS}))
    assert sum(r["programs"] for r in out)==213
    write("wild_counts",out)


def curve():
    """Chance of payment when the typical speedup of a program is `margin` times the target."""
    runs = defaultdict(list)
    for r in table("curve"):
        runs[r["task"]].append(r)
    assert len(runs)==8 and all(len(v)==8 for v in runs.values())
    typical = {t:statistics.median(float(r["clean_external_x"]) for r in v) for t,v in runs.items()}
    out = []
    for percent in range(90,161,5):
        paid = {t:sum(float(r["full_speedup"])>=100*typical[t]/percent for r in v) for t,v in runs.items()}
        out.append(dict(margin=percent/100,paid=sum(paid.values()),runs=64,**{t[9:]:n for t,n in paid.items()}))
    write("curve_counts",out)


if __name__=="__main__":
    panel()
    incident()
    for part in (breadth,wild,curve):
        if (DEST/(part.__name__+".csv")).exists():
            part()
    if (DEST/"disputed.csv").exists():
        stability()
    if (BASE/"screen/manifest.json").exists():
        pagerank()
