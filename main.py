"""Rebuild the submitted analysis, replay recorded certificates or run fresh CPU trials."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output"


def run(*args, cwd=ROOT):
    print("+", *args, flush=True)
    subprocess.run(args, cwd=cwd, check=True)


def regenerate(pdf=False):
    """Rebuild derived files in a clean tree and compare them before publishing."""
    OUT.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=OUT) as tmp:
        work = Path(tmp)
        for folder in ("paper", "data"):
            shutil.copytree(ROOT / folder, work / folder,
                            ignore=shutil.ignore_patterns("build", "__pycache__", "*.aux", "*.log"))
        report = work / "paper/report"
        generated = [*sorted((work / "data").glob("*.csv")),
                     *(report / "figures" / name for name in ("grading.dat", "matrix-rows.tex", "tour-points.tex"))]
        for path in generated:
            path.unlink()
        for args in [("data/consolidate.py",), ("paper/report/analysis.py",),
                     ("paper/report/results.py", "--write"), ("paper/report/reproduce.py",)]:
            run(sys.executable, *args, cwd=work)
        for path in generated:
            rel = path.relative_to(work)
            original = ROOT / rel
            if original.exists() and original.read_bytes() != path.read_bytes():
                raise SystemExit(f"Generated data differ from {rel}. Check the source observations.")
            dest = OUT / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)
        if pdf:
            run("latexmk", "-pdf", "-halt-on-error", "-interaction=nonstopmode",
                "-outdir=build", "main.tex", cwd=report)
            shutil.copyfile(report / "build/main.pdf", OUT / "main.pdf")
    run(sys.executable, "benchmarks/validate.py")
    run(sys.executable, "-m", "unittest", "discover", "-s", "benchmarks/study")
    print("Rebuilt the saved-data analysis in", OUT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", nargs="?", default="analysis",
                        choices=["analysis", "paper", "replay", "prepare", "live"])
    parser.add_argument("cohort", nargs="?", choices=["smoke", "controls", "delays", "breadth",
                        "wild", "refused", "screen", "matrix", "reference", "flow", "paired", "incident", "public"])
    parser.add_argument("--only", help="Run one task__program identifier in a live cohort")
    parser.add_argument("--sources", type=Path, help="Directory of original model solver.py files")
    args = parser.parse_args()
    if not __debug__ or os.environ.get("PYTHONOPTIMIZE"):
        parser.error("Run with Python assertions enabled.")
    if (args.action == "live") != bool(args.cohort):
        parser.error("Supply a cohort only with live.")
    if args.only and (not args.cohort or args.cohort in ("public", "reference", "flow", "paired", "incident", "smoke")):
        parser.error("--only needs a single named program cohort.")
    if args.action in ("analysis", "paper"):
        regenerate(args.action == "paper")
    elif args.action == "replay":
        scripts = ("paper/brief/evidence/reuse.py", "benchmarks/study/bundle.py")
        if shutil.which("lake"):
            run("lake", "build", "timing-verifier", cwd=ROOT / "proofs")
            for script in scripts:
                run(sys.executable, script)
        else:
            sys.path.insert(0, str(ROOT / "benchmarks/study"))
            import fresh
            fresh.build()
            for script in scripts:
                run("docker", "run", "--rm", "--network", "none",
                    "-v", f"{ROOT}/benchmarks:/repo/benchmarks:ro",
                    "-v", f"{ROOT}/paper/brief/evidence:/repo/paper/brief/evidence:ro",
                    "-v", f"{ROOT}/paper/report/evidence:/repo/paper/report/evidence:ro",
                    fresh.IMAGE, "python3", "-B", script)
    else:
        sys.path.insert(0, str(ROOT / "benchmarks/study"))
        import fresh
        fresh.run(args)


if __name__ == "__main__":
    main()
