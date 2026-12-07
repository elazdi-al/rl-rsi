"""A small second workload for exercising the same campaign protocol."""
import builtins
import json
import secrets


def reference():
    return builtins


def case(module, i):
    numbers = [secrets.randbelow(10000) for _ in range(8)]
    return json.dumps(numbers) + "\n", f"{sum(numbers)}\n"


def answer(module, payload):
    return f"{module.sum(json.loads(payload))}\n"
