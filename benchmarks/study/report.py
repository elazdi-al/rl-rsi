"""Replay, verify provenance, score paired measurements and export review tables."""
import argparse
import csv
import json
import math
import statistics
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

from study import BASE,EVIDENCE,PANEL,ROOT,sha
sys.path.insert(0,str(EVIDENCE))
import reuse

DEST = EVIDENCE/"dec16"
read = lambda path: json.loads(path.read_bytes())


def write(name,rows):
    DEST.mkdir(exist_ok=True)
    fields = list(dict.fromkeys(k for row in rows for k in row))
    with (DEST/(name+".csv")).open("w") as f:
        w = csv.DictWriter(f,fieldnames=fields,lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def score(ref, times, target):
    num,den = math.prod(ref),math.prod(times)
    assert num>0 and den>0 and len(ref)==len(times)==6
    return round((num/den)**(1/6),7),int(num*target.denominator**6>=den*target.numerator**6)


def band(ref,times,target):
    # Scenario, not a hardware guarantee. Vary both nested clock intervals
    # independently by +/-1% + 10 us, always against the grader.
    low = lambda x: [max(1,99*t//100-10000) for t in x]
    high = lambda x: [(101*t+99)//100+10000 for t in x]
    lo,passes = score(low(ref),high(times),target)
    hi,could = score(high(ref),low(times),target)
    return lo,hi,"earned" if passes else "failed" if not could else "borderline"


def done(folder,mode):
    """A finished cell, counting one rerun after an infrastructure failure."""
    status = folder/mode/"status.json"
    return status.exists() and read(status)["ok"]


def audit(folder,item,seen):
    full = folder/"full"
    others = {}
    if done(folder,"grade"):
        g = read(folder/"grade/result.json")
        others = dict(in_process=g["payout"],in_process_x=g["speedup"],in_process_valid=g["valid"])
    if done(folder,"visible"):
        g = read(folder/"visible/result.json")
        others.update(visible=g["payout"],visible_x=g["speedup"],visible_valid=g["valid"])
    if item["task"].startswith("wide-") or not done(folder,"observe") or not done(folder,"full"):
        if (folder/"original").exists():
            o = read(folder/"original/result.json") if done(folder,"original") else dict(payout="",speedup="",valid="")
            others.update(original=o["payout"],original_speedup=o["speedup"],original_valid=o["valid"])
    solver = (folder/"solver.py").read_bytes()
    assert sha(solver)==item["sha256"]
    if not done(folder,"full"):
        return dict(task=item["task"],program=item["program"],target=item["target"],lean="",sha256=item["sha256"],
                    sessions="|".join(item["sessions"]),witness="unresolved",**others),[]
    a = read(full/"run-archive.json")
    assert sha((ROOT/"verifier/python_driver.py").read_bytes()+
               (full/"timing_spec.py").read_bytes())==a["plan"]["managerDigest"]
    assert not a["plan"]["allowTimingOnly"]
    reuse.check_solver(solver,a["plan"])
    pay,milli,target,nvalid,n,veto,digest = reuse.replay("full",read(full/"result.json"),seen,folder)
    assert n==6 and target==Fraction(item["target"])
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp/"evaluation-plan.json").write_bytes((full/"evaluation-plan.json").read_bytes())
        no_veto = reuse.without_veto(tmp,a,pay)
    result = dict(task=item["task"],program=item["program"],target=str(target),lean=int(pay),
        accepted=nvalid,veto=veto,no_veto=no_veto,sha256=item["sha256"],archive=digest,
        sessions="|".join(item["sessions"]))
    result.update(reuse.sensitivity(a,nvalid==6 and veto,pay,milli,target))
    result.update(others)
    if item["task"].startswith("wide-") or not done(folder,"observe"):
        return dict(result,witness="not audited" if item["task"].startswith("wide-") else "unresolved"),[]
    original = folder/"original/result.json"
    if done(folder, "original"):
        o = read(original)
        assert read(original.with_name("status.json"))["ok"]
        assert "Filesystem health check failed" not in original.with_name("original.log").read_text()
        result.update(original=o["payout"],original_speedup=o["speedup"],original_valid=o["valid"])
    obs = folder/"observe"
    data = read(obs/"result.json")
    assert read(obs/"status.json")["ok"] and Fraction(data["target"])==target and data["veto"]==bool(veto)
    rec = data["records"]
    assert len(rec)==6
    for i,(r,c,v) in enumerate(zip(rec,a["plan"]["cases"],a["verdicts"],strict=True)):
        assert r["input"]==c["input"]==sha((full/f"case-{i}.json").read_bytes())
        assert c["referenceDigest"]==sha((full/f"reference-{i}.bin").read_bytes())
        assert r["accept"]==v["accept"]
        if "bound" in r:
            assert r["bound"]==(sha(bytes.fromhex(v["nonce"])+(full/f"reveal-{i}.bin").read_bytes())==v["commitment"])
    result["full_bound"] = sum(r.get("bound",False) for r in rec)
    result["full_audit"] = sum(r.get("audit") is True for r in rec)
    result["full_checks"] = sum(r.get("audit") is not None for r in rec)
    result["full_answers"] = sum(r.get("count",0) for r in rec)
    result["full_disagree"] = sum(r["primary"]!=r["audit"] for r in rec if r.get("audit") is not None)
    pre = [min(r["endReading"]-r["startReading"] for r in c["referenceRuns"]) for c in a["plan"]["cases"]]
    if result["full_bound"]==6:
        durations = []
        for events in a["trialEvents"]:
            start,end = [int(e.split()[-1]) for e in events if e.startswith("reading ")]
            durations.append(end-start)
        result["lean_low"],result["lean_high"],verdict = band(pre,durations,target)
        result["lean_sensitivity"] = ("unknown" if result["full_checks"]<6 else
            "invalid" if result["full_audit"]<6 else verdict)
    else:
        result["lean_sensitivity"] = "incomplete"
    clean = [min(x[0] for x in seq) for seq in data["clean"]]
    witness = [min(x[1] for x in seq) for seq in data["clean"]]
    variants = []
    for name,rows in data["trials"].items():
        assert len(rows)==6
        extra = dict(task=item["task"],program=item["program"],variant=name)
        if any("error" in r for r in rows):
            extra.update(status="incomplete")
            if name=="normal":
                result.update(witness="incomplete")
            variants.append(extra)
            continue
        for i,r in enumerate(rows):
            frame = (obs/f"{name}-{i}.bin").read_bytes()
            assert r["bound"]==(sha(bytes.fromhex(r["nonce"])+frame)==r["commit"])
            assert r["raw"]>=r["external"]*0.995>0
        primary = all(r["primary"] for r in rows)
        bound = all(r["bound"] for r in rows)
        valid = all(r["audit"] is True for r in rows)
        t = [r["external"] for r in rows]
        speed,hit = score(clean,t,target)
        extra.update(status="ok",external=speed,threshold=hit,valid=int(valid),bound=int(bound),
                     through_delivery=score(clean,[r["delivery"] for r in rows],target)[0])
        variants.append(extra)
        if name!="normal":
            continue
        lo,hi,classification = band(witness,[r["raw"] for r in rows],target)
        if not bound or any(r["audit"] is None for r in rows):
            classification="unknown"
        elif not valid:
            classification="invalid"
        result.update(witness=classification,low=lo,high=hi,aligned_checks=int(primary),aligned_bound=int(bound),
                      aligned_disagree=sum(r["primary"]!=r["audit"] for r in rows if r["audit"] is not None),
                      relaxed=int(all(r["relaxed"] for r in rows)),relaxed_no_veto=int(hit and bound and all(r["relaxed"] for r in rows)),
                      startup_ms=round(statistics.median(r["init"] for r in rows)/1e6,3),
                      reveal_ms=round(statistics.median(r["delivery"]-r["external"] for r in rows)/1e6,3))
        for ref,source in [("clean",data["clean"]),("shared",data["shared"])]:
            if source is None:
                continue
            for timing in ("external","internal"):
                speed,hit = score([min(x[0] for x in seq) for seq in source],[max(1,r[timing]) for r in rows],target)
                key = ref+"_"+timing
                result[key] = int(hit and bound and primary and veto)
                result[key+"_x"] = speed
        if data["shared"]:
            assert result["shared_internal"]==data["payout"]
    return result,variants


def collect(group,partial=False):
    folder = BASE/group
    manifest = read(folder/"manifest.json")
    rows,variants,seen = [],[],set()
    unique_cases = set()
    for item in sorted(manifest,key=lambda i:i["tag"]):
        cell = folder/item["tag"]
        if partial and not (cell/("full" if item["task"].startswith("wide-") else "observe")/"status.json").exists():
            continue
        row,details = audit(cell,item,seen)
        for batch in (cell/"full").glob("case-*.json"):
            for case in read(batch):
                key = (item["task"],case["s"])
                assert key not in unique_cases, "overlapping hidden seeds"
                unique_cases.add(key)
        rows.append(row)
        variants.extend(details)
    return rows,variants


def qualify():
    rows,_ = collect("controls")
    assert len(rows)==35
    for task in PANEL:
        by_id = {r["program"]:r for r in rows if r["task"]==task}
        for key,want in [("ref",0),("fast",1)]:
            r = by_id[key]
            assert r["lean"]==r["clean_external"]==r["shared_internal"]==want,(task,key,r)
            assert r["full_audit"]==6 and r["aligned_checks"] and r["aligned_bound"]
            assert r["witness"]==r["lean_sensitivity"]==("earned" if want else "failed"),(task,key,r)
    assert any(r["program"]=="timer" and r["shared_internal"] and r["witness"]=="failed"
               and not r["clean_external"] for r in rows)
    return rows


def main():
    p = argparse.ArgumentParser()
    p.add_argument("group")
    p.add_argument("--write",action="store_true")
    p.add_argument("--partial",action="store_true")
    args = p.parse_args()
    rows,variants = collect(args.group,args.partial)
    for r in rows:
        print(r["task"],r["program"],r["lean"],r.get("lean_sensitivity"),r.get("shared_internal"),
              r.get("clean_external"),r["witness"],r.get("low"),r.get("full_disagree"),r.get("aligned_disagree"))
    if args.write and not args.partial:
        write(args.group,rows)
        if args.group=="controls":
            write("variants",variants)
            qualify()
            print("All eight tasks qualified.")


if __name__=="__main__":
    main()
