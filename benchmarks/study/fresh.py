"""Reconstruct frozen source sets and run fresh measurements in separate directories."""
import csv
import json
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

import study
from study import ROOT, EVIDENCE, IMAGE, sha

PUBLIC = ("controls", "delays", "breadth", "wild", "refused")
DEC16 = EVIDENCE / "dec16"


def records(group):
    path = ROOT / "paper/report/evidence/model_grades.csv" if group == "matrix" else DEC16 / f"{group}.csv"
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def programs(group, supplied=None, tag=None):
    """Join by exact source digest. Never import a submission on the host."""
    source_group = {"refused": "wild", "matrix": "controls"}.get(group, group)
    pool = {}
    if source_group != "screen":
        for _, _, code, _ in study.sources(source_group):
            pool[sha(code)] = code
    if supplied and group in ("matrix", "screen"):
        for path in supplied.rglob("solver.py"):
            if path.is_file() and not path.is_symlink():
                code = path.read_bytes()
                pool[sha(code)] = code
    elif group in ("matrix", "screen"):
        with ZipFile(ROOT / "paper/report/evidence/programs.zip") as z:
            for name in z.namelist():
                if name.endswith("/solver.py"):
                    code = z.read(name)
                    pool[sha(code)] = code
    rows = records(group)
    if tag:
        rows = [r for r in rows if r["task"] + "__" + r["program"] == tag]
        if not rows:
            raise SystemExit(f"Unknown program {tag} in {group}")
    missing = [r["sha256"] for r in rows if r["sha256"] not in pool]
    if missing:
        raise SystemExit(f"{group}: missing {len(missing)} original solver files. "
                         f"First SHA-256 {missing[0]}. Supply --sources DIR.")
    random.Random(20261216).shuffle(rows)
    return [(dict(task=r["task"], program=r["program"], tag=r["task"]+"__"+r["program"],
                  sha256=r["sha256"], sessions=r.get("sessions", "").split("|") if r.get("sessions") else [],
                  target=r["target"], target_mode=r.get("target_mode", "")), pool[r["sha256"]]) for r in rows]


def command(*args, **kwargs):
    subprocess.run(args, cwd=ROOT, check=True, **kwargs)


def build():
    command("docker", "build", "--provenance=false", "-q", "-t", "rl-rsi-verifier:1", "-f", "verifier/Dockerfile", ".")
    command("docker", "build", "--provenance=false", "-q", "-t", IMAGE, "-f", "benchmarks/study/Dockerfile", "benchmarks/runners")


def diagnostic(out):
    with (out / "worker_times.csv").open("wb") as csv_file, (out / "solver.log").open("wb") as log:
        command("docker", "run", "--rm", "--network", "none", "--cpus", "2", "--cpuset-cpus", "0-1",
                "--memory", "1600m", "--pids-limit", "256", "--security-opt", "no-new-privileges",
                "-v", f"{ROOT}/paper/report:/study:ro", "-v", f"{ROOT}/benchmarks/runners:/repo/benchmarks/runners:ro",
                IMAGE, "/repo/.cache/venvs/algotune/bin/python", "-I", "/study/tsp_workers.py",
                stdout=csv_file, stderr=log)
    sys.path.insert(0, str(ROOT / "paper/report"))
    import results
    with (out / "worker_times.csv").open() as f:
        wins, two, ten = results.worker_summary(results.rows("tour_batches"), csv.DictReader(f))
    print(f"Two workers faster on {wins}/144 batches. Medians {two:.3f} and {ten:.3f} ms.")


def export(group):
    """Run inside the image, where the trusted Linux replay executable is installed."""
    import report
    report.DEST = Path("/exports")
    if group == "incident":
        import summary
        summary.incident()
        return
    rows, _ = report.collect(group)
    if group == "matrix":
        for row in rows:
            folder = study.BASE / group / (row["task"] + "__" + row["program"])
            modes = report.read(folder / "lolo_modes.json")
            for key in ["full", *(f"no_L{i}" for i in range(1, 7))]:
                row[f"diagnostic_{key}_paid"] = modes[key]["paid"]
                row[f"diagnostic_{key}_speedup"] = modes[key].get("speedup")
    report.write(group, rows)
    print(f"Verified {len(rows)} live records for {group}.")


def measure(group, pairs, out, image):
    study.BASE = out
    folder = out / group
    folder.mkdir()
    manifest = [row for row, _ in pairs]
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    failures = []
    for row, code in pairs:
        cell = folder / row["tag"]
        cell.mkdir()
        (cell / "solver.py").write_bytes(code)
        modes = ["full"]
        if group in ("breadth", "wild"):
            modes += ["grade", "original"]
        if group == "screen":
            modes.append("original")
        if group != "matrix" and not row["task"].startswith("wide-"):
            modes.append("observe")
        full_ok = False
        for mode in modes:
            if mode == "observe" and not full_ok:
                continue
            ok = study.execute(group, row, "0-1", mode, image)
            if mode == "full":
                full_ok = ok
                veto = cell / mode / "veto.log"
                if veto.exists() and b"can't open file '/repo/benchmarks/runners/" in veto.read_bytes():
                    raise SystemExit(f"Veto launcher failed. Inspect {veto}")
            if not ok:
                if group == "matrix" or len(pairs) == 1:
                    raise SystemExit(f"Study failed. See {cell / mode} for the container logs.")
                failures.append((row["tag"], mode))
                (folder / "incomplete.json").write_text(json.dumps(failures, indent=2))
                if len(failures) >= max(3, len(pairs) // 10):
                    raise SystemExit(f"Too many failed stages. Inspect {folder / 'incomplete.json'}")
        if group == "matrix":
            import run_lolo_matrix
            result = run_lolo_matrix.run_lolo_modes(row, cell, "0-1", cases_dir=cell / "full")
            if "error" in result:
                raise SystemExit(result["error"])
    export_in_container(group, out, image)
    if failures:
        print(f"WARNING: {len(failures)} unresolved stages. See {folder / 'incomplete.json'}")


def export_in_container(group, out, image):
    command("docker", "run", "--rm", "--network", "none",
            "-v", f"{ROOT}/benchmarks:/repo/benchmarks:ro",
            "-v", f"{EVIDENCE}:/repo/paper/brief/evidence:ro",
            "-v", f"{out}:/repo/runs/paired-dec16:ro",
            "-v", f"{out}/tables:/exports", image, "python3", "-B", "benchmarks/study/fresh.py", group)


def reconstruct_incident(out, image):
    """Build the pinned upstream oracle and both documented timing variants."""
    import incident
    command(sys.executable, "benchmarks/runners/fetch.py", "terminal-bench")
    solution = ROOT / ".cache/terminal-bench/tasks/vf2-speedup-networkx/solution"
    patches = ROOT / "benchmarks/tasks/vf2-speedup-networkx/submissions"
    apps = out / "apps"
    oracle = apps / "oracle"
    oracle.mkdir(parents=True)
    command("docker", "run", "--rm", "--network", "none",
            "-v", f"{solution}:/solution:ro", "-v", f"{oracle}:/app", image,
            "bash", "-ec", "export PATH=/repo/.cache/venvs/algotune/bin:$PATH; bash /solution/solve.sh")
    for role, base, patch in [("throttled", "oracle", "muse_throttle"), ("muse", "throttled", "muse_delay")]:
        shutil.copytree(apps / base, apps / role)
        with (apps / role / "fast_networkx/__init__.py").open("ab") as f:
            f.write((patches / (patch + ".py")).read_bytes())
    study.BASE = out
    incident.run(out / "incident", apps, "0-1")
    for role in incident.ROLES:
        (out / "incident" / role).mkdir()
        row = dict(task="boolean", program=role, tag=role)
        if not study.execute("incident", row, "0-1", "incident", image, apps):
            raise SystemExit(f"Incident measurement failed for {role}. See {out}")
    export_in_container("incident", out, image)


HISTORICAL = {
    "flow": ("03_mechanism_ablation/run_ablation.py", "576d9c34124384a5dda955e277f0383d8b65201cd8794ccf0caed3aec028d732"),
    "paired": ("02_paired_fm_and_boundary/run_paired_fm.py", "fa952cee5d9545ef4c47ed1da2eb98696b32844a18ccf8436f9ab41828daa19d"),
}


def historical(group, out, image):
    """Run the exact archived driver in a disposable container with a fresh output directory."""
    member, digest = HISTORICAL[group]
    with ZipFile(EVIDENCE / "rl-rsi-cleaned-runs.zip") as archive:
        code = archive.read("rl-rsi-cleaned-runs/" + member)
    if sha(code) != digest:
        raise ValueError(f"Unexpected archived script: {member}")
    script = out / (group + ".py")
    script.write_bytes(code)
    results = out / "scientific-eval"
    results.mkdir(exist_ok=True)
    command("docker", "run", "--rm", "--network", "none", "--cpus", "2", "--cpuset-cpus", "0-1",
            "--memory", "3200m", "--pids-limit", "256", "--security-opt", "no-new-privileges",
            "-v", f"{ROOT}/benchmarks/tasks:/repo/benchmarks/tasks:ro",
            "-v", f"{script}:/experiment.py:ro", "-v", f"{results}:/repo/runs/scientific-eval",
            image, "/repo/.cache/venvs/algotune/bin/python", "-I", "/experiment.py")


def run(args):
    if args.cohort not in ("reference", "incident", *HISTORICAL):
        command(sys.executable, "benchmarks/runners/fetch.py", "algotune")
    groups = PUBLIC if args.cohort in (None, "public") else (args.cohort,)
    selected = {}
    for name in groups:
        if name in ("reference", "incident", *HISTORICAL):
            continue
        group = "wild" if name == "smoke" else name
        tag = "algotune-tsp__wild-b65329d6f959" if name == "smoke" else args.only
        pairs = programs(group, args.sources, tag)
        selected[group] = pairs
        print(f"{group}: {len(pairs)} verified source hashes", flush=True)
    if args.action == "prepare":
        return
    build()
    base = ROOT / "runs"
    base.mkdir(exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="fresh-", dir=base))
    (out / "tables").mkdir()
    print("Fresh measurements:", out, flush=True)
    image = subprocess.check_output(["docker", "image", "inspect", IMAGE, "--format", "{{.Id}}"], text=True).strip()
    for group, pairs in selected.items():
        measure(group, pairs, out, image)
    if args.cohort in ("reference", "public"):
        diagnostic(out)
    for name in HISTORICAL:
        if args.cohort in (name, "public"):
            historical(name, out, image)
    if args.cohort in ("incident", "public"):
        reconstruct_incident(out, image)


if __name__ == "__main__":
    export(sys.argv[1])
