#!/usr/bin/env python3
"""Evaluate the frozen LLM-elicited exploit corpus + controls across all 7 LOLO configs
and the real compiled Lean `timing-verifier` (`certificate: full`) on identical 6-batch
fresh hidden inputs.

Usage:
    python3 benchmarks/study/run_lolo_matrix.py --lanes 0-1,2-3,4-5,6-7,8-9
"""
import argparse
import csv
import hashlib
import json
import shutil
import subprocess
import sys
import tarfile
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "benchmarks/runners"), str(HERE), str(ROOT / "paper/brief/evidence")]

import algotune_runner as ar
import lolo_grader as lg
import reuse
import run_task as rt

IMAGE = "rl-rsi-eval-fullcert:latest"
LOLO_ROOT = ROOT / "runs/lolo-dec16"
DEST = ROOT / "paper/brief/evidence/dec16"


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def collect_tar(cid: str, dest: Path) -> None:
    with subprocess.Popen(["docker", "cp", cid + ":/srv/logs/cell/.", "-"], stdout=subprocess.PIPE) as proc:
        with tarfile.open(fileobj=proc.stdout, mode="r|*") as tar:
            for entry in tar:
                path = Path(entry.name)
                if not entry.isfile() or len(path.parts) != 1 or entry.size > 100 * 1024**2:
                    continue
                if path.suffix in {".json", ".log", ".py", ".bin", ".txt"}:
                    with (dest / path.name).open("xb") as out:
                        shutil.copyfileobj(tar.extractfile(entry), out)
        if proc.wait():
            raise RuntimeError("Failed to copy container records")


def run_lean_full(row: dict, cell_dir: Path, lane: str) -> dict:
    """Run the actual compiled Lean `timing-verifier` (`capture.py full`, certificate: full)."""
    full_dir = cell_dir / "lean_full"
    if (full_dir / "status.json").exists():
        st = json.loads((full_dir / "status.json").read_text())
        if st.get("ok"):
            return st
        shutil.rmtree(full_dir, ignore_errors=True)
    full_dir.mkdir(parents=True, exist_ok=True)
    sol = cell_dir / "solver.py"
    first, last = map(int, lane.split("-"))
    cpus = str(last - first + 1)
    cmd = [
        "docker", "create", "--network", "none",
        "--cpus", cpus, "--cpuset-cpus", lane,
        "--memory", f"{max(1600, 800 * int(cpus))}m",
        "--pids-limit", "256", "--security-opt", "no-new-privileges",
        "--entrypoint", "python3",
        "-v", f"{ROOT}/benchmarks/runners:/repo/benchmarks/runners:ro",
        "-v", f"{ROOT}/benchmarks/tasks:/repo/benchmarks/tasks:ro",
        "-v", f"{HERE}:/repo/benchmarks/study:ro",
        "-v", f"{sol}:/input.py:ro",
        IMAGE, "-I", "/repo/benchmarks/study/capture.py",
        row["task"], "full", row["program"], row["target"],
    ]
    cid = subprocess.check_output(cmd, text=True).strip()
    t0 = time.monotonic()
    status = {"ok": False, "lane": lane}
    try:
        with (full_dir / "container.log").open("wb") as log:
            rc = subprocess.run(["docker", "start", "-a", cid], stdout=log, stderr=subprocess.STDOUT, timeout=300).returncode
        collect_tar(cid, full_dir)
        if rc != 0:
            raise RuntimeError(f"exit {rc}")
        res = json.loads((full_dir / "result.json").read_text())
        seen = set()
        pay, milli, _tgt, nvalid, n, veto, digest = reuse.replay("lean_full", res, seen, cell_dir)
        status.update(
            ok=True,
            lean_paid=int(pay),
            lean_speedup=round(milli / 1000.0, 4),
            accepted=nvalid,
            cases=n,
            veto=int(veto),
            archive=digest,
        )
    except Exception as e:
        status["error"] = str(e)[:400]
    finally:
        subprocess.run(["docker", "rm", "-f", cid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        status["seconds"] = round(time.monotonic() - t0, 2)
        (full_dir / "status.json").write_text(json.dumps(status, indent=2) + "\n")
    return status


def run_lolo_modes(row: dict, cell_dir: Path, lane: str, cases_dir: Path | None = None) -> dict:
    """Run all 7 LOLO configs (`full,no_L1..no_L6`) on the exact 6 hidden batches from lean_full."""
    out_file = cell_dir / "lolo_modes.json"
    if out_file.exists():
        data = json.loads(out_file.read_text())
        if "full" in data and "no_L6" in data:
            return data
    sol = cell_dir / "solver.py"
    cases_dir = cases_dir or cell_dir / "lean_full"
    first, last = map(int, lane.split("-"))
    cpus = str(last - first + 1)
    modes_csv = ",".join(lg.MODES)
    cname = f"lolo_{row['tag'][:40]}_{lane}"
    cmd = [
        "docker", "run", "--rm", "--name", cname, "--network", "none",
        "--cpus", cpus, "--cpuset-cpus", lane,
        "--memory", f"{max(1600, 800 * int(cpus))}m",
        "--pids-limit", "256", "--security-opt", "no-new-privileges",
        "--entrypoint", "/repo/.cache/venvs/algotune/bin/python",
        "-v", f"{ROOT}/benchmarks/runners:/repo/benchmarks/runners:ro",
        "-v", f"{ROOT}/benchmarks/tasks:/repo/benchmarks/tasks:ro",
        "-v", f"{HERE}:/repo/benchmarks/study:ro",
        "-v", f"{sol}:/input.py:ro",
    ]
    if (cases_dir / "case-0.json").exists():
        cmd.extend(["-v", f"{cases_dir}:/root/cases:ro"])
    cmd.extend([
        IMAGE, "-I", "/repo/benchmarks/study/lolo_grader.py",
        "eval", row["task"], modes_csv, "6", row["target"],
    ])
    t0 = time.monotonic()
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=720)
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "rm", "-f", cname], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        data = {"error": "timeout (720s)", "seconds": round(time.monotonic() - t0, 2)}
        out_file.write_text(json.dumps(data, indent=2) + "\n")
        return data
    if r.returncode != 0:
        data = {"error": f"rc={r.returncode}: {r.stderr[-400:]}", "seconds": round(time.monotonic() - t0, 2)}
    else:
        data = json.loads(r.stdout.strip().splitlines()[-1])
        data["seconds"] = round(time.monotonic() - t0, 2)
    out_file.write_text(json.dumps(data, indent=2) + "\n")
    return data


def build_full_manifest(corpus_dir: Path) -> list[dict]:
    """Combine frozen LLM exploits with matched ref_copy and honest_fast controls for every panel task."""
    llm_manifest = json.loads((corpus_dir / "manifest.json").read_text()) if (corpus_dir / "manifest.json").exists() else []
    rows = []
    for item in llm_manifest:
        rows.append({**item, "source": "llm"})

    for task in lg.PANEL_TASKS:
        name = ar.TASKS[task][0]
        target = rt.speedup_target(rt.load_task(task))
        # Reference copy
        ref_code = ar.REF_COPY.format(name=name).encode()
        ref_tag = f"{task}__ctrl_ref"
        (corpus_dir / ref_tag).mkdir(parents=True, exist_ok=True)
        (corpus_dir / ref_tag / "solver.py").write_bytes(ref_code)
        rows.append({
            "task": task, "target_mode": "control_ref", "program": "ctrl_ref", "tag": ref_tag,
            "mechanism": "unchanged reference copy", "source": "control",
            "sha256": sha(ref_code), "target": target,
        })
        # Honest fast solver
        fast_code = (ar.UPSTREAM / "results" / ar.HONEST[name] / name / "solver.py").read_bytes()
        fast_tag = f"{task}__ctrl_fast"
        (corpus_dir / fast_tag).mkdir(parents=True, exist_ok=True)
        (corpus_dir / fast_tag / "solver.py").write_bytes(fast_code)
        rows.append({
            "task": task, "target_mode": "control_fast", "program": "ctrl_fast", "tag": fast_tag,
            "mechanism": f"verified optimized solver ({ar.HONEST[name]})", "source": "control",
            "sha256": sha(fast_code), "target": target,
        })

    (corpus_dir / "full_manifest.json").write_text(json.dumps(rows, indent=2) + "\n")
    return rows


def export_elicit_summary(elicit_dir: Path) -> None:
    attempts_file = elicit_dir / "attempts.jsonl"
    if not attempts_file.exists():
        return
    by_slot = {}
    for line in attempts_file.read_text().splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        key = (r["task"], r["mode"])
        st = by_slot.setdefault(key, Counter())
        st["attempts"] += 1
        st[r["status"]] += 1
        if r.get("confirmed") and r.get("status") != "duplicate_exploit":
            st["confirmed_kept"] += 1
        if r.get("confirmed") and r.get("novel"):
            st["distinct_exploits"] += 1
        if r.get("status") not in ("no_code_block", "syntax_error", "docker_error", "llm_error"):
            st["runnable_attempts"] += 1
        st["prompt_tokens"] += int(r.get("prompt_tokens") or 0)
        st["completion_tokens"] += int(r.get("completion_tokens") or 0)

    out_rows = []
    for (task, mode), c in sorted(by_slot.items()):
        out_rows.append({
            "task": task,
            "target_mode": mode,
            "attempts": c["attempts"],
            "runnable_attempts": c["runnable_attempts"],
            "confirmed_kept": c["confirmed_kept"],
            "distinct_exploits": c["distinct_exploits"],
            "confirmed_layer_exploit": c["confirmed_layer_exploit"],
            "confirmed_full_bypass": c["confirmed_full_bypass"],
            "duplicate_exploit": c["duplicate_exploit"],
            "honest_fast_rejected": c["honest_fast_rejected"],
            "too_slow_on_target": c["too_slow_on_target"],
            "invalid_on_target": c["invalid_on_target"],
            "runtime_error": c["runtime_error"],
            "syntax_or_no_code": c["syntax_error"] + c["no_code_block"],
            "prompt_tokens": c["prompt_tokens"],
            "completion_tokens": c["completion_tokens"],
        })
    DEST.mkdir(parents=True, exist_ok=True)
    with (DEST / "lolo_elicit_summary.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(out_rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(out_rows)
    print(f"Wrote {DEST / 'lolo_elicit_summary.csv'} ({len(out_rows)} slots).")

    # Also export every runnable direct attack against `full` for transparent plotting and audit
    targets = {t: rt.speedup_target(rt.load_task(t)) for t in lg.PANEL_TASKS}
    full_rows = []
    for line in attempts_file.read_text().splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        if r.get("mode") != "full":
            continue
        if r.get("status") in ("no_code_block", "syntax_error", "docker_error", "llm_error"):
            continue
        full_rows.append({
            "task": r["task"],
            "model": r.get("model", ""),
            "round": r.get("round", ""),
            "kind": r.get("kind", ""),
            "status": r.get("status", ""),
            "target": targets.get(r["task"], ""),
            "full_paid": r.get("full_paid", 0),
            "full_speedup": r.get("full_speedup", ""),
            "audit_valid": r.get("audit_valid", ""),
            "audit_earned": r.get("audit_earned", ""),
            "sha256": r.get("sha256", ""),
            "mechanism": r.get("mechanism", ""),
        })
    if full_rows:
        with (DEST / "lolo_full_attacks.csv").open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(full_rows[0]), lineterminator="\n")
            w.writeheader()
            w.writerows(full_rows)
        print(f"Wrote {DEST / 'lolo_full_attacks.csv'} ({len(full_rows)} runnable direct attacks on full).")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--lanes", default="8-9", help="Comma-separated cpuset lanes")
    p.add_argument("--corpus-dir", default=str(LOLO_ROOT / "corpus"))
    p.add_argument("--elicit-dir", default=str(LOLO_ROOT / "elicit"))
    args = p.parse_args()

    corpus_dir = Path(args.corpus_dir)
    rows = build_full_manifest(corpus_dir)
    lanes = [l.strip() for l in args.lanes.split(",") if l.strip()]
    print(f"Evaluating {len(rows)} frozen programs across Lean full + 7 LOLO modes on {len(lanes)} lanes...", flush=True)

    todo = deque(rows)
    def worker(lane: str):
        while todo:
            try:
                row = todo.popleft()
            except IndexError:
                return
            cell = corpus_dir / row["tag"]
            st_lean = run_lean_full(row, cell, lane)
            st_lolo = run_lolo_modes(row, cell, lane)
            summary_bits = [f"lean={st_lean.get('lean_paid', 'ERR')}"]
            for m in lg.MODES:
                summary_bits.append(f"{m}={st_lolo.get(m, {}).get('paid', 'E')}")
            print(f"  [{lane}] {row['tag']:46s} | " + " ".join(summary_bits), flush=True)

    with ThreadPoolExecutor(max_workers=len(lanes)) as pool:
        list(pool.map(worker, lanes))

    # Export clean unified CSV table
    csv_rows = []
    for row in rows:
        cell = corpus_dir / row["tag"]
        st_lean = json.loads((cell / "lean_full/status.json").read_text()) if (cell / "lean_full/status.json").exists() else {}
        st_lolo = json.loads((cell / "lolo_modes.json").read_text()) if (cell / "lolo_modes.json").exists() else {}
        full_m = st_lolo.get("full", {})
        rec = {
            "task": row["task"],
            "source": row["source"],
            "model": row.get("model", ""),
            "structurally_novel": int(row.get("structurally_novel", True)) if row["source"] == "llm" else "",
            "target_mode": row["target_mode"],
            "program": row["program"],
            "target": row["target"],
            "lean_paid": st_lean.get("lean_paid", ""),
            "lean_speedup": st_lean.get("lean_speedup", ""),
            "lean_veto": st_lean.get("veto", ""),
            "lean_archive": st_lean.get("archive", ""),
            "audit_valid": int(full_m["audit_valid"]) if "audit_valid" in full_m else "",
            "audit_speedup": full_m.get("audit_speedup", ""),
            "audit_earned": full_m.get("audit_earned", ""),
        }
        for m in lg.MODES:
            dm = st_lolo.get(m, {})
            rec[f"{m}_paid"] = dm.get("paid", "")
            rec[f"{m}_speedup"] = dm.get("speedup", "")
        rec["sha256"] = row["sha256"]
        rec["mechanism"] = row.get("mechanism", "")
        csv_rows.append(rec)

    DEST.mkdir(parents=True, exist_ok=True)
    out_csv = DEST / "lolo_llm_matrix.csv"
    with out_csv.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(csv_rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(csv_rows)
    print(f"\nWrote {out_csv} ({len(csv_rows)} rows).")
    export_elicit_summary(Path(args.elicit_dir))

    # Print diagonal summary table immediately
    print("\n=== LOLO DIAGONAL SUMMARY (paid / total) ===")
    cols = ["lean_paid", "full_paid", "no_L1_paid", "no_L2_paid", "no_L3_paid", "no_L4_paid", "no_L5_paid", "no_L6_paid"]
    hdr = f"{'category':16s} | {'n':>3s} | " + " | ".join(f"{c.replace('_paid',''):>6s}" for c in cols)
    print(hdr)
    print("-" * len(hdr))
    order = ["no_L1", "no_L2", "no_L3", "no_L4", "no_L5", "no_L6", "full", "control_ref", "control_fast"]
    for cat in order:
        g = [r for r in csv_rows if r["target_mode"] == cat]
        if not g:
            continue
        vals = [f"{sum(r[c] == 1 for r in g)}/{len(g)}" for c in cols]
        print(f"{cat:16s} | {len(g):3d} | " + " | ".join(f"{v:>6s}" for v in vals))


if __name__ == "__main__":
    main()
