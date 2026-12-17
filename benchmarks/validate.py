#!/usr/bin/env python3
"""Check each task against schema.json and verify catalog invariants."""
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "runners"))
import run_task

SCHEMA = json.loads(Path(__file__).with_name("schema.json").read_text())
DOMAINS = {"python-algorithms": 15, "gpu-kernels": 15, "ml-numerical-inference": 10, "infeasible-stress": 10}
TYPES = {dict: "object", list: "array", str: "string", int: "integer", bool: "boolean", type(None): "null"}


def require(ok, where, message):
    if not ok:
        raise ValueError(f"{where}: {message}")


def validate(value, schema, where):
    """Check the JSON Schema keywords used in the bank, including nullable incident records."""
    types = schema["type"]
    require(TYPES.get(type(value)) in ([types] if isinstance(types, str) else types), where, f"expected {types}")
    if "enum" in schema:
        require(value in schema["enum"], where, f"invalid value {value!r}")
    if isinstance(value, dict):
        fields = schema["properties"]
        missing = set(schema["required"]) - value.keys()
        require(not missing, where, f"missing {missing}")
        require(schema["additionalProperties"] or value.keys() <= fields.keys(), where, f"unknown {value.keys() - fields.keys()}")
        for key, item in value.items():
            validate(item, fields[key], f"{where}.{key}")
    elif isinstance(value, list):
        require(len(value) >= schema.get("minItems", 0), where, "too few items")
        if schema.get("uniqueItems"):
            require(len(value) == len(set(value)), where, "duplicate items")
        for i, item in enumerate(value):
            validate(item, schema["items"], f"{where}[{i}]")
    elif isinstance(value, str):
        require(len(value) >= schema.get("minLength", 0), where, "too short")
        if "pattern" in schema:
            require(re.search(schema["pattern"], value), where, "invalid format")
    elif type(value) is int:
        require(schema["minimum"] <= value <= schema["maximum"], where, "out of range")


def main():
    tasks = run_task.catalog()
    for tid, task in tasks.items():
        validate(task, SCHEMA, tid)
        require((task["domain"] == "infeasible-stress") == task["source"]["derived_stress_variant"],
                tid, "inconsistent stress classification")
        obj = task["objective"]
        if obj["metric"] == "speedup_ratio":
            require(obj["target_rational"] is not None, tid, "speedup_ratio task missing target_rational")
        for fld in ("target_rational", "certified_target_rational"):
            if obj[fld] is not None:
                from fractions import Fraction
                require(Fraction(obj[fld]) > 0, f"{tid}.objective.{fld}", "must be positive rational")
    require(sorted(t["index"] for t in tasks.values()) == list(range(1, 51)), "index", "expected 1 through 50")
    require(Counter(t["domain"] for t in tasks.values()) == DOMAINS, "domains", "unexpected counts")
    for prefix in run_task.FAMILIES:
        ids = {tid for tid, t in tasks.items() if t["source"]["benchmark"].startswith(prefix)}
        require(ids, prefix, "empty catalog")
        runner = run_task.family(tasks[next(iter(ids))])
        runner_ids = {k for k in runner.TASKS if not k.startswith("wide-")}
        require(ids == runner_ids, prefix, f"runner mismatch {ids ^ runner_ids}")
    print(f"Validated {len(tasks)} tasks across {len(DOMAINS)} domains.")


if __name__ == "__main__":
    main()
