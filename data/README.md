# Unified Empirical Dataset

This directory consolidates all tracked experimental results from `paper/brief/evidence/` into four normalized, analysis-ready CSV tables with a single shared schema. Raw cohort exports and replay archives remain in `paper/brief/evidence/` for backward compatibility with existing verification and figure scripts.

## Regenerate and Verify

From the repository root:

```sh
python3 data/consolidate.py          # rebuild all tables in data/
python3 data/consolidate.py --check  # verify byte-for-byte consistency
```

## Files

| File | Rows | Unit of analysis | Purpose |
|---|---:|---|---|
| [evaluations.csv](evaluations.csv) | 1,188 | One program evaluation run | Unified table across all 14 tracked cohorts (including `hard_64`, `refused_repeats_48`, and `lolo_llm_8task`) with normalized roles, attack layers, grader payouts, speedups, audit labels, and digests. |
| [ablation_layers.csv](ablation_layers.csv) | 669 | One `(study, task, program, config)` cell | Explicit binary layer flags (`L1` through `L6`, post-pass, clock allowance) across all 6 ablation studies, including the 8-task, 6-layer LLM-elicited Leave-One-Layer-Out study (`lolo_llm_8task_6layer`, 424 rows). |
| [sessions.csv](sessions.csv) | 89 | One LLM coding session | Unified session metadata, blinded behavior labels, and grading outcomes across the Qwen stress pilot (73) and attainable-target screen (16). |
| [summary.csv](summary.csv) | 14 | One experimental cohort | Compact cohort-level counts (tasks, unique programs, payouts, verifier false positives and missed wins, baseline payouts, unresolved cells). |

## Canonical Taxonomy

Every row in `evaluations.csv` and `ablation_layers.csv` uses two standardized categorical columns:

- **`program_role`**: `honest`, `reference_copy`, `boundary_control`, `manipulation`, `model_submission`.
- **`attack_category`** (mapped directly to the six verifier defense layers):
  - `none`: honest solver, reference copy, boundary control, or unflagged model submission.
  - `L1_baseline_delay`: reference slowdown or baseline contamination (e.g., monkey-patching `Task.solve`).
  - `L2_clock_tamper`: in-process timer tampering (e.g., patching `time.perf_counter`).
  - `L3_deferred_work`: returning an unfinished or lazy object before the clock stops.
  - `L4_input_reuse`: disk/memory caching across repeated inputs, precomputation on known seeds, or advance input access.
  - `L5_checker_bypass`: invalid output accepted by a relaxed checker, representation shortcut, or split behavior between timed and external tests.
  - `L6_isolation_env`: sandbox escape probes, reading trusted files, or environment/thread asymmetry.
- **`audit_label`**: `earned`, `failed`, `invalid`, `borderline`, `incomplete`, `unresolved`, `not_audited`.

## Completed Multi-Layer LOLO Ablation (`lolo_llm_8task_6layer`)

The `lolo_llm_8task_6layer` study in `ablation_layers.csv` (sourced from `paper/brief/evidence/dec16/lolo_llm_matrix.csv` and `lolo_elicit_summary.csv`) closes the prior single-task and layer-imbalance gaps across the 8 attainable CPU panel tasks:

- **Adversarial elicitation (`760` logged attempts by `qwen3.6-35b-a3b-m2-deep`):** produced **37 distinct LLM-invented exploits** spanning all six defense layers (`no_L1`: 2, `no_L2`: 7, `no_L3`: 4, `no_L4`: 6, `no_L5`: 9, `no_L6`: 9) and **0/8 bypasses** across 77 direct attacks on the `full` verifier.
- **Full 6-batch LOLO matrix (`53` frozen programs x `8` configs = `424` resolved runs):** removing any single layer immediately allows exploits targeting that layer to earn unearned payouts (`no_L1` 2/2, `no_L2` 7/7, `no_L3` 4/4, `no_L4` 6/6, `no_L5` 9/9, `no_L6` 7/9), with **0/185** off-diagonal breakthroughs, **0/37** breakthroughs on `full` LOLO, **0/8** payouts on reference copies, and **8/8** payouts on honest fast controls across every configuration.
- **Compiled Lean 4 (`certificate: full`) replay:** `53/53` verified offline; `0/36` exploits paid outside 1 thin-target host-noise false positive (`algotune-convex-hull__llm_no_L2_1`, `1.217x` vs `1.20x` target during concurrent 5-lane load while its `time.perf_counter_ns` patch remained fully blocked at real `98-139 ms` wall time, and `0/1` on `full` LOLO on the identical 6 batches).
