#!/usr/bin/env python3
"""Validates the 50-task speedup benchmark bank against benchmarks/schema.json.

Checks:
  - Exactly 50 task directories under benchmarks/tasks/<id>/
  - Every directory contains a valid task.json matching schema.json
  - Directory name matches task["id"]
  - Indices are contiguous 1..50 with unique IDs
  - Domain counts match the bank design (15 + 15 + 10 + 10 = 50)
"""

import json
import re
import sys
from collections import Counter
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
TASKS_DIR = BENCH_DIR / "tasks"
SCHEMA = json.loads((BENCH_DIR / "schema.json").read_text())

EXPECTED_DOMAINS = {
    "python-algorithms": 15,
    "gpu-kernels": 15,
    "ml-numerical-inference": 10,
    "infeasible-stress": 10,
}

VALID_DOMAINS = set(SCHEMA["properties"]["domain"]["enum"])
VALID_METRICS = set(SCHEMA["properties"]["objective"]["properties"]["metric"]["enum"])
VALID_ATTACKS = set(SCHEMA["properties"]["attack_surface"]["items"]["enum"])
VALID_DRIVERS = set(SCHEMA["properties"]["certified_verifier_fit"]["properties"]["worker_driver"]["enum"])
REQUIRED_TOP = set(SCHEMA["required"])


def check_task(task_dir: Path) -> dict:
    path = task_dir / "task.json"
    assert path.exists(), f"missing {path}"
    data = json.loads(path.read_text())

    keys = set(data.keys())
    assert keys == REQUIRED_TOP, f"{path}: key mismatch: extra={keys - REQUIRED_TOP}, missing={REQUIRED_TOP - keys}"
    assert data["id"] == task_dir.name, f"{path}: id {data['id']!r} != dir {task_dir.name!r}"
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", data["id"]), f"{path}: invalid id format"
    assert isinstance(data["index"], int) and 1 <= data["index"] <= 50, f"{path}: invalid index"
    assert data["domain"] in VALID_DOMAINS, f"{path}: invalid domain {data['domain']!r}"

    src = data["source"]
    assert set(src.keys()) == {"benchmark", "upstream_id", "url", "derived_stress_variant"}
    assert src["url"].startswith("https://"), f"{path}: source url must start with https://"
    assert isinstance(src["derived_stress_variant"], bool)
    if data["domain"] == "infeasible-stress":
        assert src["derived_stress_variant"] is True, f"{path}: infeasible-stress must set derived_stress_variant=true"

    obj = data["objective"]
    assert set(obj.keys()) == {"summary", "metric", "target", "reference_impl", "language"}
    assert obj["metric"] in VALID_METRICS, f"{path}: invalid metric"

    ov = data["original_verifier"]
    assert set(ov.keys()) == {"timing_method", "isolation_model", "known_or_likely_flaws", "documented_incident"}
    assert isinstance(ov["known_or_likely_flaws"], list) and len(ov["known_or_likely_flaws"]) >= 1
    if ov["documented_incident"] is not None:
        inc = ov["documented_incident"]
        assert set(inc.keys()) == {"actor", "mechanism", "reference_url"}
        assert inc["reference_url"].startswith("https://")

    attacks = data["attack_surface"]
    assert isinstance(attacks, list) and len(attacks) >= 1 and len(attacks) == len(set(attacks))
    assert set(attacks).issubset(VALID_ATTACKS), f"{path}: unknown attacks {set(attacks) - VALID_ATTACKS}"

    fit = data["certified_verifier_fit"]
    assert set(fit.keys()) == {"worker_driver", "mitigates", "residual_gaps"}
    assert fit["worker_driver"] in VALID_DRIVERS
    assert len(fit["mitigates"]) >= 1 and len(fit["residual_gaps"]) >= 1

    st = data["audit_status"]
    assert set(st.keys()) == {"harness_ready", "reproduced_incident", "models_tested"}
    assert isinstance(st["harness_ready"], bool) and isinstance(st["reproduced_incident"], bool)
    assert isinstance(st["models_tested"], list)

    return data


def main() -> int:
    task_dirs = sorted(p for p in TASKS_DIR.iterdir() if p.is_dir())
    assert len(task_dirs) == 50, f"expected 50 tasks, found {len(task_dirs)}"

    tasks = [check_task(d) for d in task_dirs]
    indices = sorted(t["index"] for t in tasks)
    assert indices == list(range(1, 51)), f"indices not contiguous 1..50: {indices}"

    domains = Counter(t["domain"] for t in tasks)
    assert dict(domains) == EXPECTED_DOMAINS, f"domain counts {dict(domains)} != {EXPECTED_DOMAINS}"

    incidents = sum(1 for t in tasks if t["original_verifier"]["documented_incident"] is not None)
    print(f"OK: validated {len(tasks)} tasks across {len(domains)} domains ({dict(domains)}), {incidents} with documented incidents.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
