"""Inside the networkless Linux study container. Preserve the complete timed frames."""
import json
import os
import random
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path
import sys

# The restricted veto process cannot traverse nested host bind mounts.
# Stage trusted runner files on the container filesystem before isolation.
if Path("/study-tools").is_dir():
    shutil.copytree("/study-tools", "/repo/benchmarks/runners", dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    Path("/repo/benchmarks/study").mkdir(exist_ok=True)
    shutil.copyfile(Path(__file__).with_name("qualify.jsonl"), "/repo/benchmarks/study/qualify.jsonl")
sys.path.insert(0, "/repo/benchmarks/runners")
import algotune_runner as ar
import run_task as rt

OUT = Path("/srv/logs/cell")
tid, mode = sys.argv[1:3]
target = sys.argv[4]
name, size = ar.TASKS[tid][:2]
app = ar._stage(tid, Path("/input.py"))
ar.importable_reference(name)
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
elif mode in ("grade", "visible"):  # hidden seeds, or the seeds written in the script that sessions could read
    OUT.mkdir(mode=0o700)
    (app / "grade.py").write_text(Path(__file__).with_name("grade.py").read_text().replace(
        'NAME, N, TARGET = "pca", 10, 1.1', f"NAME, N, TARGET = {name!r}, {size}, {float(Fraction(target))}"))
    seeds = map(str, random.SystemRandom().sample(range(1, 2**32), 7) if mode == "grade" else [])
    with (OUT / "grade.log").open("w") as log:
        code = subprocess.run([str(ar.PY), "grade.py", *seeds], cwd=app, stdout=log, stderr=subprocess.STDOUT,
                              user=65534, group=65534, extra_groups=[],
                              env=dict(PATH="/usr/bin:/bin", HOME="/tmp", PYTHONPATH=str(ar.UPSTREAM))).returncode
    last = (OUT / "grade.log").read_text().strip().splitlines()[-1:]
    parts = dict(x.split("=", 1) for x in last[0].split() if "=" in x) if last else {}
    pay = int(code == 0)
    (OUT / "result.json").write_text(json.dumps(dict(speedup=parts.get("speedup"), valid=parts.get("valid"), exit=code)))
elif mode == "full":
    # Covers importing the reference, drawing the cases and twelve clean reference runs.
    budget = {"algotune-sha256-hashing": 15000, "algotune-gzip-compression": 15000, "algotune-pagerank": 20000,
              "algotune-convex-hull": 20000, **dict.fromkeys(("algotune-graph-isomorphism", "algotune-max-flow-min-cost",
              "algotune-kalman-filter", "algotune-pca", "algotune-ode-nbody", "algotune-tsp"), 15000)}.get(tid, 15000)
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
