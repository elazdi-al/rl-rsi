# Unified Empirical Dataset

**Scope.** These tables cover the earlier research brief. For the expanded experiment in Figure 2 of the [course report](../paper/report/main.pdf), use the [report evidence](../paper/report/evidence/) and [reproduction guide](../paper/report/README.md). The earlier 53 programs overlap the expanded 120. Do not concatenate the exports.

This directory consolidates experimental results from `paper/brief/evidence/` into four normalized, analysis-ready CSV tables with a single shared schema. Raw cohort exports and replay archives remain in `paper/brief/evidence/` for backward compatibility with existing verification and figure scripts.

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

## Earlier ablation on eight tasks

[Generation counts](../paper/brief/evidence/dec16/lolo_elicit_summary.csv) cover 760 trials, including 77 directed at the full experimental grader. None of those 77 earned a point. The [decision matrix](../paper/brief/evidence/dec16/lolo_llm_matrix.csv) includes 37 selected programs and 16 controls, each evaluated in eight settings.

The targeted configurations paid 35 of 37 programs. The other five weakened configurations paid 0 of 185 comparisons. All six weakened graders also omitted the final reference run and clock allowance. The full experimental grader paid none of the 37. The compiled verifier paid one convex hull reference copy at 1.217× against a 1.2× target. The external timer recorded the work despite the modified worker clock. This observation alone cannot establish why the reference ran slowly.
