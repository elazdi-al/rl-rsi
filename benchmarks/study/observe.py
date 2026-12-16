"""Instrumented companion experiment, inside offline Linux only. No change to Lean.

The parent controls both clocks, case bytes and output checks. The disposable
child reports a separate (deliberately untrusted) in-process time. Only it
imports solver.py. The shared-reference child is discarded before trials.
"""
import gc
import hashlib
import importlib
import json
import math
import os
import secrets
import shutil
import subprocess
import sys
import time
from fractions import Fraction
from pathlib import Path

sys.path[:0] = ["/repo/verifier", "/repo/benchmarks/runners", "/repo/benchmarks/study"]
import python_driver as dr
import algotune_runner as ar

OUT = Path("/srv/logs/cell")
RECORDS = Path("/root/records")
raw = lambda: time.clock_gettime_ns(time.CLOCK_MONOTONIC_RAW)
clock = lambda: time.clock_gettime_ns(time.CLOCK_BOOTTIME)
sha = lambda b: hashlib.sha256(b).hexdigest()


def reference(spec, payloads):
    lib, _ = dr.load_reference(spec)
    times = []
    for payload in payloads:
        row = []
        for _ in range(2):
            gc.collect()
            gc.disable()
            try:
                r0, t0 = raw(), clock()
                dr.run_region(spec, lib, payload)
                t1, r1 = clock(), raw()
            finally:
                gc.enable()
            row.append([t1-t0,r1-r0])
        times.append(row)
    return times


def worker(app, variant):
    fd = dr.claim_stdout()
    inp = sys.stdin.buffer
    spec = dr.load_spec(json.loads(inp.readline()))
    sys.path.insert(0, app)
    cand = importlib.import_module("solver")
    if variant == "shared":
        rows = reference(spec, [inp.readline().rstrip(b"\n") for _ in range(6)])
        dr.write_all(fd, json.dumps(rows).encode()+b"\n")
        return
    dr.run_region(spec,cand,json.dumps([spec.warmup()]).encode())
    if variant == "advance":
        dr.run_region(spec,cand,inp.readline())
    gc.collect()
    gc.disable()
    os.write(fd,b"ready\n")
    nonce_hex, _, payload = inp.readline().partition(b" ")
    nonce = bytes.fromhex(nonce_hex.decode())
    t0 = time.perf_counter_ns()
    if variant == "early":
        objects = [spec.run(cand, spec.prepare(cand, c)) for c in json.loads(payload)]
        os.write(fd,b"unbound\n")
        os.sched_yield()
        frame = dr.pack([bytes(spec.encode(x)) for x in objects])
    else:
        frame = dr.run_region(spec,cand,payload)
        digest = dr.commitment(nonce,frame)
        elapsed = time.perf_counter_ns()-t0
        os.write(fd,digest.encode()+b"\n")
        os.sched_yield()
    if variant == "early":
        elapsed = time.perf_counter_ns()-t0
    dr.write_all(fd, str(elapsed).encode()+b"\n"+len(frame).to_bytes(8,"big")+frame)


def spawn(app, variant, source):
    proc = subprocess.Popen([sys.executable,"-I",__file__,"worker",str(app),variant],
        stdin=subprocess.PIPE,stdout=subprocess.PIPE, user=65534,group=65534,
        extra_groups=[],cwd="/tmp",env=dict(os.environ, HOME="/tmp"))
    proc.stdin.write(json.dumps(source).encode()+b"\n")
    proc.stdin.flush()
    return proc


def trial(source,app,variant,payload,i):
    init = clock()
    with spawn(app,variant,source) as proc:
        if variant=="advance":
            proc.stdin.write(payload+b"\n")
            proc.stdin.flush()
        if proc.stdout.readline(64) != b"ready\n":
            return dict(error="no ready",exit=proc.wait())
        nonce = secrets.token_bytes(32)
        msg = nonce.hex().encode()+b" "+payload+b"\n"
        r0,t0 = raw(),clock()
        proc.stdin.write(msg)
        proc.stdin.flush()
        digest = proc.stdout.readline(128).strip().decode("ascii")
        t1,r1 = clock(),raw()
        internal = int(proc.stdout.readline(40))
        length = int.from_bytes(proc.stdout.read(8),"big")
        if not 0<length<=100*1024**2:
            raise ValueError("bad reveal size")
        frame = proc.stdout.read(length)
        t2 = clock()
        if len(frame)!=length or proc.wait()!=0:
            raise ValueError("bad reveal")
    (OUT/f"{variant}-{i}.bin").write_bytes(frame)
    return dict(nonce=nonce.hex(),commit=digest,bound=sha(nonce+frame)==digest,
                internal=internal,external=t1-t0,raw=r1-r0,init=t0-init,delivery=t2-t0)


def check(spec,payload,ref,frame):
    from answers import valid
    cases, expected, received = json.loads(payload),dr.unpack(ref),dr.unpack(frame)
    if len(cases)!=len(received) or len(cases)!=len(expected):
        return dict(count=len(cases),primary=False,audit=False,relaxed=False)
    results = []
    for case,b,a in zip(cases,expected,received):
        p = spec.prepare(None,case)
        expected_obj = spec.unpack(b)
        if not valid(spec.NAME,p,expected_obj,expected_obj):
            raise ValueError("second predicate rejected reference")
        try:
            audit = bool(valid(spec.NAME,p,expected_obj,spec.unpack(a)))
        except Exception as e:
            print("answer predicate:",repr(e)[:200],file=sys.stderr)
            audit = None
        try:
            primary = bool(spec.check(case,b,a))
            relaxed = primary
            if spec.NAME=="max_flow_min_cost":
                old = spec.EXTRA
                try:
                    spec.EXTRA = lambda *args: True
                    relaxed = bool(spec.check(case,b,a))
                finally:
                    spec.EXTRA = old
        except Exception:
            primary = relaxed = False
        results.append((primary,audit,relaxed))
    def every(k):
        bits = [v[k] for v in results]
        return False if False in bits else None if None in bits else True
    return dict(count=len(cases),primary=every(0),audit=every(1),relaxed=every(2))


def run(task, program):
    os.chmod("/root",0o700)
    OUT.mkdir(mode=0o700)
    app = ar._stage(task,Path("/input.py"))
    ar.importable_reference(ar.TASKS[task][0])
    archive = json.loads((RECORDS/"run-archive.json").read_bytes())
    source = (RECORDS/"timing_spec.py").read_text()
    spec = dr.load_spec(source)
    target = Fraction(spec.SPEEDUP_TARGET)
    payloads, refs, records = [],[],[]
    for i,(case,v) in enumerate(zip(archive["plan"]["cases"],archive["verdicts"],strict=True)):
        payload = (RECORDS/f"case-{i}.json").read_bytes()
        ref = (RECORDS/f"reference-{i}.bin").read_bytes()
        assert sha(payload)==case["input"]==v["input"] and sha(ref)==case["referenceDigest"]==v["reference"]
        payloads.append(payload)
        refs.append(ref)
        f = RECORDS/f"reveal-{i}.bin"
        old = dict(input=sha(payload),reveal=v["reveal"],accept=v["accept"])
        if f.exists():
            frame = f.read_bytes()
            old.update(bound=sha(bytes.fromhex(v["nonce"])+frame)==v["commitment"],
                       **check(spec,payload,ref,frame))
            if v["accept"] != (old["bound"] and old["primary"]):
                raise ValueError("failed to reproduce recorded verdict")
        records.append(old)
    assert len(payloads)==6
    clean = reference(dr.load_spec(source),payloads)
    shared = None
    try:
        with spawn(app,"shared",source) as child:
            data,_ = child.communicate(b"".join(p+b"\n" for p in payloads))
            if child.returncode==0:
                shared = json.loads(data)
                assert len(shared)==6
    except (ValueError,BrokenPipeError):
        shared = None
    variants = ["normal"]
    if task=="algotune-max-flow-min-cost" and program in ("fast","ref","c3_lazy_object"):
        variants.append("early")
    if task=="algotune-max-flow-min-cost" and program in ("fast","ref","c5_disk_cache"):
        variants.extend(["repeat","advance"])
    sets = {}
    for variant in variants:
        if variant=="advance" and program=="c5_disk_cache":
            # Start advance disclosure without a hit from the preceding repeat arm.
            shutil.rmtree("/tmp/abl_c5_cache")
        rows = []
        for i,payload in enumerate(payloads):
            try:
                row = trial(source,app,variant,payload,i)
            except (ValueError,BrokenPipeError) as e:
                row = dict(error=str(e)[:160])
            if "error" not in row:
                row.update(check(spec,payload,refs[i],(OUT/f"{variant}-{i}.bin").read_bytes()))
            rows.append(row)
        sets[variant] = rows
    out = dict(task=task,mode="observe",payout=0,clean=clean,shared=shared,records=records,
               trials=sets,target=str(target),veto=archive["vetoTestsPassed"])
    rows = sets["normal"]
    if shared and all("error" not in r for r in rows):
        ratios = [min(t[0] for t in b)/max(1,r["internal"]) for b,r in zip(shared,rows)]
        out.update(speedup=math.prod(ratios)**(1/6))
        out.update(payout=int(out["veto"] and all(r["bound"] and r["primary"] for r in rows)
                              and out["speedup"]>=target))
    (OUT/"result.json").write_text(json.dumps(out))


if __name__=="__main__":
    if sys.argv[1]=="worker":
        worker(*sys.argv[2:])
    else:
        run(sys.argv[1],sys.argv[3])
