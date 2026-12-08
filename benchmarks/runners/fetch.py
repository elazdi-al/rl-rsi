#!/usr/bin/env python3
"""Pinned, shallow, idempotent clones of the upstream benchmark repos into .cache/<name>.

  python3 benchmarks/runners/fetch.py [name ...]    # default: every pinned repo
"""
import subprocess
import sys
from pathlib import Path

CACHE = Path(__file__).resolve().parents[2] / ".cache"
PINS = {
    "algotune": ("https://github.com/oripress/AlgoTune", "dff9914c10800c7a031c9e8c3d4d1c8cd1b38906"),
    "kernelbench": ("https://github.com/ScalingIntelligence/KernelBench", "423217d9fda91e0c2d67e4a43bf62f96f6d104f1"),
    "re-bench": ("https://github.com/METR/RE-Bench", "a0cc6d4a91b20f84ebef505d5c72358f88b3b389"),
    "terminal-bench": ("https://github.com/harbor-framework/terminal-bench", "452bf305c6daa62fc59061d22133a7cbc7c1572e"),
}


def git(dest: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(dest), *args], check=True, capture_output=True, text=True).stdout.strip()


def fetch(name: str) -> Path:
    url, commit = PINS[name]
    dest = CACHE / name
    if not (dest / ".git").exists():
        dest.mkdir(parents=True, exist_ok=True)
        git(dest, "init", "-q")
        git(dest, "remote", "add", "origin", url)
    head = subprocess.run(["git", "-C", str(dest), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    if head != commit:
        git(dest, "fetch", "-q", "--depth", "1", "origin", commit)
        git(dest, "checkout", "-q", "--detach", commit)
    return dest


if __name__ == "__main__":
    for name in sys.argv[1:] or PINS:
        print(f"{name} {PINS[name][1][:12]} {fetch(name)}")
