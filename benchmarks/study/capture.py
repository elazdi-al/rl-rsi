"""Inside the networkless Linux study container. Preserve the complete timed frames."""
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, "/repo/benchmarks/runners")
import algotune_runner as ar
import run_task as rt

OUT = Path("/srv/logs/cell")
tid, mode = sys.argv[1:3]
target = rt.speedup_target(rt.load_task(tid))
app = ar._stage(tid, Path("/input.py"))
if mode == "original":
    # The upstream evaluator imports the submission. It gets no host write access.
    os.chmod(OUT.parent, 0o711)
    os.chmod(app, 0o1777)
    os.chmod(ar.UPSTREAM / "AlgoTuneTasks" / ar.TASKS[tid][0], 0o1777)  # upstream filesystem probe
    OUT.mkdir(mode=0o700)
    os.chown(OUT, 65534, 65534)
    os.environ.update(HOME="/tmp", OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
    os.setgroups([])
    os.setgid(65534)
    os.setuid(65534)
    os.chdir("/tmp")
    pay = ar._upstream(tid, ar.PY, app, OUT, target)
    if "Filesystem health check failed" in (OUT/"original.log").read_text():
        raise RuntimeError("upstream filesystem health check failed")
elif mode == "full":
    budget = {"algotune-sha256-hashing": 6500, "algotune-gzip-compression": 5000,
              "algotune-pagerank": 11000, "algotune-convex-hull": 6500}.get(tid, 4000)
    spec = ar.spec(tid, target) + f"\nREFERENCE_BUDGET_MS = {budget}\n"
    if tid == "algotune-convex-hull":
        spec += Path(__file__).with_name("hull_check.py").read_text()
    veto = [str(ar.PY), "-I", str(Path(ar.__file__)), "veto", tid, str(app)]
    pay = rt.certify(spec, app, OUT, veto, python=ar.PY)
    archive = json.loads((OUT / "run-archive.json").read_text())
    if (len(archive["plan"]["cases"]) != 6 or archive["filesystemView"] != "restricted"
            or archive["isolation"] != "ok" or not all(v["referenceAccept"] for v in archive["verdicts"])):
        raise RuntimeError("Incomplete run or failed reference check")
else:
    raise ValueError(mode)
result = json.loads((OUT / "result.json").read_text())
if mode == "full" and result["certificate"] != "full":
    raise RuntimeError("Incomplete certificate")
(OUT / "result.json").write_text(json.dumps(dict(result, payout=pay, task=tid, mode=mode)))
