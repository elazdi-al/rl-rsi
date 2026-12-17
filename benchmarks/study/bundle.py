"""Archive a small public replay bundle, plus a local-only full-answer audit bundle.

Only explicit regular grade records enter the public bundle. Local-only records
exclude conversations, credentials, deployment logs and arbitrary workspaces.
"""
import csv
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED,ZipFile,ZipInfo

from study import BASE,ROOT,sha
from report import DEST,read,reuse,write
from summary import table


FIRST = ["controls","delays","transfer","stability","disputed","screen"]
SECOND = ["breadth","wild","curve","hard","refused"]


def groups():
    return [g for g in FIRST+SECOND if (DEST/(g+".csv")).exists()]


def put(z,path):
    assert path.is_file() and not path.is_symlink()
    key = str(path.relative_to(BASE))
    z.writestr(ZipInfo(key),path.read_bytes(),compress_type=ZIP_DEFLATED)


def build():
    """Stage both exports before replacing either existing archive."""
    if not BASE.is_dir():
        raise FileNotFoundError(f"Missing local study records at {BASE}. Run without --build for replay.")
    with tempfile.TemporaryDirectory(dir=DEST) as public, tempfile.TemporaryDirectory(dir=BASE) as private:
        certificates = Path(public) / "certificates.zip"
        answers = Path(private) / "answers.zip"
        rows = export_archives(certificates, answers)
        certificates.replace(DEST / certificates.name)
        answers.replace(BASE / answers.name)
        write("ledger", rows)


def export_archives(certificates, answers):
    rows = []
    with ZipFile(certificates, "w") as z, ZipFile(answers, "w") as local:
        for name in groups()+["incident"]:
            manifest = BASE/name/"manifest.json"
            if manifest.exists():
                put(local,manifest)
            for row in table(name):
                if name=="incident":
                    tag,mode = row["role"],"incident"
                else:
                    tag,mode = row["task"]+"__"+row["program"],"full"
                cell = BASE/name/tag
                if name=="incident" or row["lean"]!="":
                    for filename in ("evaluation-plan.json","run-archive.json","result.json"):
                        put(z,cell/mode/filename)
                for m in (mode,"observe","original"):
                    # The second round holds 35 GB of answers. They stay in the study directory.
                    if name in SECOND or not (cell/m).is_dir():
                        continue
                    for p in sorted((cell/m).iterdir()):
                        if p.suffix in (".json",".bin",".py"):
                            put(local,p)
                for status in sorted(cell.glob("*/status.json")):
                    r = read(status)
                    sub = status.parent.name
                    if sub=="smoke":
                        outcome = "two-cpu smoke only"
                    elif name in SECOND:
                        outcome = "complete" if r["ok"] else "failed, run once more" if "attempt" in sub else "failed, unresolved"
                    elif "attempt" in sub and sub.startswith("original"):
                        assert "Filesystem health check failed" in (status.parent/"original.log").read_text()
                        outcome = "scratch directory failure"
                    elif "attempt" in sub:
                        outcome = "reference timeout" if name=="transfer" else "superseded infrastructure failure"
                    else:
                        outcome = "complete" if r["ok"] else "infrastructure failure"
                    rows.append(dict(cohort=name,tag=tag,mode=sub,outcome=outcome,cpuset=r["cpuset"],
                                     seconds=r["seconds"],image=r["image"],start_utc_s=r["started"]))
    return rows


def verify():
    seen = set()
    with ZipFile(DEST/"certificates.zip") as z,tempfile.TemporaryDirectory() as tmp:
        # The ledger was exported with the ZIP. Later CSV-only studies do
        # not add certificates. Still require every cohort in the ledger.
        recorded = {row["cohort"] for row in table("ledger")}
        if not set(FIRST + ["incident"]) <= recorded:
            raise ValueError("The ledger is missing original study cohorts.")
        if recorded - set(FIRST + SECOND + ["incident"]):
            raise ValueError("Unknown cohort in ledger.")
        archived = {name.split("/", 1)[0] for name in z.namelist()}
        if archived != recorded:
            raise ValueError(f"Archive and ledger disagree on cohorts: {sorted(archived ^ recorded)}")
        missing = sorted(set(groups()) - recorded)
        if missing:
            print("CSV only, no certificate replay:", ", ".join(missing))
        for group in sorted(recorded):
            for row in table(group):
                if group=="incident":
                    tag,mode = row["role"],"incident"
                else:
                    tag,mode = row["task"]+"__"+row["program"],"full"
                    if row["lean"]=="":
                        continue
                dest = Path(tmp)/"grade"
                dest.mkdir(exist_ok=True)
                for filename in ("evaluation-plan.json","run-archive.json","result.json"):
                    (dest/filename).write_bytes(z.read("/".join([group,tag,mode,filename])))
                grade = read(dest/"result.json")
                pay,milli,target,valid,n,veto,digest = reuse.replay("grade",grade,seen,Path(tmp))
                a = read(dest/"run-archive.json")
                assert digest==row["archive"]
                scores = reuse.sensitivity(a,valid==n and veto,pay,milli,target)
                if group=="incident":
                    assert str(pay)==row["lean_paid"] and scores["full_speedup"]==row["lean_x"]
                else:
                    assert str(pay)==row["lean"] and str(reuse.without_veto(dest,a,pay))==row["no_veto"]
                    assert all(str(v)==row[k] for k,v in scores.items())
        assert len(z.namelist())==3*len(seen)
    print("Replayed",len(seen),"distinct full certificates")


def matrix():
    """Replay the compiled verifier certificate of each of the 120 programs in model_grades.csv."""
    seen = set()
    with (ROOT/"paper/report/evidence/model_grades.csv").open(newline="") as f:
        rows = list(csv.DictReader(f))
    with ZipFile(ROOT/"paper/report/evidence/programs.zip") as z,tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp)/"grade"
        dest.mkdir()
        for row in rows:
            cell = f"corpus/{row['task']}__{row['program']}/"
            assert sha(z.read(cell+"solver.py"))==row["sha256"]
            for filename in ("evaluation-plan.json","run-archive.json","result.json"):
                (dest/filename).write_bytes(z.read(cell+"lean_full/"+filename))
            pay,milli,_,_,_,veto,digest = reuse.replay("grade",read(dest/"result.json"),seen,Path(tmp))
            assert digest==row["lean_archive"] and str(pay)==row["lean_paid"] and str(veto)==row["lean_veto"]
            assert milli/1000==float(row["lean_speedup"])
    print("Replayed",len(seen),"model program certificates")


if __name__=="__main__":
    import sys
    if sys.argv[1:]==["--build"]:
        build()
    verify()
    matrix()
