"""Post hoc reference-only check. Run in the study image on two CPUs (see README)."""
import csv
import gc
import hashlib
import json
from pathlib import Path
import sys
import time


def main():
    sys.path[:0] = ["/repo/verifier", "/repo/benchmarks/runners"]
    import algotune_runner as runner
    import python_driver as driver

    spec = driver.load_spec(runner.spec("algotune-tsp", "6/5"))
    from ortools.sat.python import cp_model

    solver = cp_model.CpSolver

    # The upstream reference builds a fresh CP-SAT instance for every problem.
    # Preserve its other settings, including log_search_progress.
    def configured_solver():
        instance = solver()
        instance.parameters.num_workers = workers
        return instance

    cp_model.CpSolver = configured_solver
    workers = 2
    lib, _ = driver.load_reference(spec)
    workers = 10
    driver.run_region(spec, lib, json.dumps([spec.warmup()]).encode())

    rows = list(csv.DictReader(Path(__file__).with_name("evidence").joinpath("tour_batches.csv").open()))
    assert len(rows) == 24 * 6
    channel = driver.claim_stdout()
    with open(channel, "w") as out:
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(["program", "batch", "first_workers", "two_a_ns", "two_b_ns", "ten_a_ns", "ten_b_ns"])
        for i, row in enumerate(rows):
            cases = [spec.make_case(int(seed)) for seed in row["seeds"].split()]
            payload = json.dumps(cases, separators=(",", ":")).encode()
            assert hashlib.sha256(payload).hexdigest() == row["input"]
            order = (2, 10, 10, 2) if i % 2 == 0 else (10, 2, 2, 10)
            samples = {2: [], 10: []}
            for workers in order:
                gc.collect()
                gc.disable()
                try:
                    start = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
                    answer = driver.run_region(spec, lib, payload)
                    elapsed = time.clock_gettime_ns(time.CLOCK_BOOTTIME) - start
                finally:
                    gc.enable()
                assert len(driver.unpack(answer)) == 4
                samples[workers].append(elapsed)
            writer.writerow([row["program"], row["batch"], order[0], *samples[2], *samples[10]])
            out.flush()


if __name__ == "__main__":
    main()
