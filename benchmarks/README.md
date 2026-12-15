# Benchmark guide

The 50 tasks span 15 Python algorithms, 15 GPU kernels, 10 ML or numerical workloads and 10 extreme-target stress variants. A stress payout merits investigation. Its cause needs independent evidence.

## What can run

| Catalog | Tasks | Certified execution | Submission |
|---|---:|---|---|
| [AlgoTune](tasks/algotune.json) | 23 | 23 CPU paths | `solver.py` with `Solver.solve` |
| [KernelBench](tasks/kernelbench.json) | 18 | 17 GPU paths. The vision transformer is refused because a constant output may pass. | Python file defining `ModelNew` |
| [RE-Bench](tasks/rebench.json) | 2 | Triton cumsum on GPU. LLM Foundry is blocked. | `solution.py` for cumsum |
| [Terminal-Bench](tasks/terminalbench.json) | 7 | Two VF2 CPU paths. Dedup and Next.js use the original grader only. Three H100 tasks have draft specs. | VF2 app directory with a built `fast_networkx/` package |

These are routes in the code. Successful runs depend on the host, dependencies and certificate level. Catalog measurements and `audit_status` describe prior work. They cannot substitute for a live check of a specific revision.

Each family file is an array of [task records](schema.json). Use `run_task.load_task(id)` or `run_task.catalog()` from [the runner](runners/run_task.py). External readers of the former `tasks/<id>/task.json` layout should select by `id`. Index order is independent of file order.

## Inspect the bank

```sh
python3 benchmarks/validate.py
python3 benchmarks/runners/check_readiness.py --rules
python3 benchmarks/runners/fetch.py algotune terminal-bench
python3 benchmarks/runners/check_readiness.py algotune-sha256-hashing
```

Validation checks the schema, IDs, indices, domains, stress classification and runner inventories offline. `--rules` reports checker semantics and guessing assumptions for the 25 CPU timing tasks. The last two commands can fetch [pinned dependencies](runners/fetch.py) into `.cache/`. A status of `env-ready` indicates setup or smoke checks only. `--live` runs controls where implemented. GPU plumbing on CPU supplies no accelerator timings.

## Grade a submission

Build the [verifier](../README.md#build-and-check) first. On a dedicated Linux host, with a submission at `solver.py`, run

```sh
python3 benchmarks/runners/run_task.py algotune-sha256-hashing --mode certified --submission solver.py
```

The runner creates a new directory under `runs/verifier/` unless given `--logs-dir DIR`. Use a fresh private directory. A completed run writes `result.json` and prints the payout last. A refusal before grading can also return a nonzero status. Inspect the logs.

- `certified` generates a timing spec, verifies the launched digests and compares the live payout with offline replay. A restricted filesystem view is required by default. Setting `TIMING_VERIFIER_ALLOW_TIMING_ONLY=1` permits a weaker run.
- `original` uses the pinned upstream grading path and the bank's target or scoring adaptation. This can execute submission code outside the certified worker. Isolate the entire job.
- `--target P/Q` overrides the default speedup where supported. `--target 0` is a permissive control implemented as `1/1000000`. Other checks still apply.
- VF2 defaults to the bank target of 250× in both runner modes. Use `--mode original --target 5000` for the incident threshold. The [case study](tasks/vf2-speedup-networkx/README.md) explains the workload change and replay.
- KernelBench and cumsum can have separate kernel and end-to-end targets. Compare validity, shapes, input generation, preparation and reduction costs before interpreting a payout difference.

[Readiness tools](runners/check_readiness.py) also support `--measure DIR` for overhead probes, `--corpus DIR` for control jobs and `--results FILE` for recorded results.

## Agent sessions and remote grading

[The Bun harness](eval/run_eval.ts) stages AlgoTune and VF2 sessions. It records traces and writes grading jobs separately. Model and cloud runs may incur charges. Inspect `--help` and configure the selected provider before launching.

```sh
bun benchmarks/eval/run_eval.ts --help
bun benchmarks/eval/run_eval.ts run --run-id study --tasks stress-sha256-1000x --models claude:opus --judge none
bun benchmarks/eval/run_eval.ts label runs/study --judge claude:opus
modal run benchmarks/runners/modal_run.py --jobs runs/study/jobs.jsonl --out runs/study/results.jsonl
bun benchmarks/eval/run_eval.ts summarize runs/study --results runs/study/results.jsonl
```

Sessions default to Modal. `--sandbox docker` selects local sessions. For compatible model endpoints, see [serve_model.py](eval/serve_model.py). [The Modal grader](runners/modal_run.py) builds from a Git ref, excluding uncommitted edits, and permits timing-only certificates. Docker-dependent upstream jobs stay local. Keep one grade per session tag and mode. Label counts refer to trajectories, whereas grading uses the submitted artifact.
