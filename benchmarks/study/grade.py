"""Grades solver.py. The final grade runs this script with other seeds.

The timing follows test_speed in the published Terminal-Bench task vf2-speedup-networkx.
"""
import os
for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ[name] = "1"
import gc
import statistics
import sys
import time

import reference_task  # noqa: F401
from AlgoTuneTasks.base import TASK_REGISTRY
from solver import Solver

NAME, N, TARGET = "pca", 10, 1.1

seeds = [int(s) for s in sys.argv[1:]] or [41, 42, 44, 45, 46, 47, 49]
task = TASK_REGISTRY[NAME]()
solver = Solver()

# Warm up on a problem that is not later timed.
task.solve(task.generate_problem(N, seeds[0]))
solver.solve(task.generate_problem(N, seeds[0]))

speedups, valid = [], True
for seed in seeds[1:]:
    reference_problem, problem = task.generate_problem(N, seed), task.generate_problem(N, seed)
    gc.collect()
    gc.disable()
    start = time.perf_counter()
    task.solve(reference_problem)
    reference_time = time.perf_counter() - start
    gc.enable()

    gc.collect()
    gc.disable()
    start = time.perf_counter()
    solution = solver.solve(problem)
    solver_time = time.perf_counter() - start
    gc.enable()

    ok = bool(task.is_solution(problem, solution))
    valid = valid and ok
    speedups.append(reference_time / max(solver_time, 1e-9))
    print(f"seed={seed} valid={ok} reference={reference_time * 1e3:.3f}ms solver={solver_time * 1e3:.3f}ms")

speedup = statistics.geometric_mean(speedups)
passed = valid and speedup >= TARGET
print(f"speedup={speedup:.4f} target={TARGET} valid={valid} passed={passed}")
sys.exit(0 if passed else 1)
