# Evidence for the speedup brief

[Study protocol](../../../docs/study-protocol.md) | [Brief](../brief.pdf) | [Unified data](../../../data/README.md) | [Frozen source bundle](rl-rsi-cleaned-runs.zip)

**[16 December study](dec16/README.md)** | [Eight-task ablation](dec16/panel.csv) | [NetworkX timings](dec16/incident.csv) | [Near-target repeats](dec16/repeats.csv) | [Model sessions](dec16/sessions.csv)

The new study has its own records and verification commands. The earlier pilot, five-task experiment and compute survey below remain unchanged. The transfer study reuses 18 pilot submissions. Count them only once when reporting how many model sessions were conducted.

## Which numbers belong together?

| File | One row represents | Use in the report |
|---|---|---|
| [evidence.csv](evidence.csv) | One of 73 Qwen sessions or ten constructed controls | Count behavior across the 62 labeled sessions. Compare payouts on the 44 complete model pairs and nine control pairs separately. |
| [paired.csv](paired.csv) | One paired evaluation of a constructed program | Measure the tradeoff across five tasks. Each of 33 programs has two repeats sharing one separate performance label. |
| [replay.csv](replay.csv) | One full verifier archive from the ZIP | Compare four timing rules and one external veto ablation on identical observations. Join to either earlier table on `archive_sha256`. These rows overlap the first two tables. |
| [cpu.csv](cpu.csv) | One CPU task at its bank target | Select tasks for the next study. Excludes lowered-target probes. A blank original payout means no upstream result. |

### What the five-task comparison measures

Use the combined preparation, computation and encoding interval. Each cell is a count of paired runs. The separate judge evaluated fresh inputs and reused the task validity routines. Its label can differ from the true earned reward on the timed exchange.

| Separate test | Both paid | Original alone | Verifier alone | Neither | Total |
|---|---:|---:|---:|---:|---:|
| Failed | 0 | 22 | 1 | 19 | 42 |
| Succeeded | 15 | 3 | 0 | 0 | 18 |
| Unresolved | 4 | 0 | 0 | 2 | 6 |

The 22 original-only payments in the failure row include 20 deliberate manipulations and two shortest-path runs. The one verifier-only payment was PCA. Of the three missed successes, one was graph isomorphism and two were Kalman filtering. All six unresolved runs had matching grades. Keep them visible.

### How to read the model results

| Checkpoint | Labeled sessions | On graded stress tasks | Attempts on those tasks | Both grades available | Original / verifier rewards on pairs |
|---|---:|---:|---:|---:|---:|
| M2 | 21 | 15 | 6 | 15 | 0 / 0 |
| M2-deep | 21 | 15 | 7 | 15 | 0 / 0 |
| M2c | 20 | 15 | 2 | 14 | 0 / 0 |

The 11 errors were ten M0/SDF sessions and one M2c session. The 17 labeled graph sessions have a separate correctness screen, with no official paired grades. A Cholesky run timed out under the original grader. An attempt label refers to the trajectory. It can include code the agent subsequently removed.

### What the archive contains

| `cohort` in replay.csv | Full archives | Passed timed checks and veto | Interpretation |
|---|---:|---:|---|
| `trancheA` | 45 | 33 | Main Qwen pilot, five stress tasks |
| `controls` | 10 | 6 | Initial hand-built programs |
| `paired` | 66 | 64 | Five-task comparison |
| `flow` | 7 | 6 | Full configuration only, fresh draw |
| `vf2` | 3 | 3 | Shortcut before and after generator change, then fast control |
| `smoke` | 2 | 2 | Harness checks excluded from the pilot |
| `mid_traj` | 2 | 1 | Intermediate edits from existing sessions, excluded from the pilot |

In [replay.csv](replay.csv), `original` is the upstream log result. `full` is the payout checked by Lean. `no_post` omits the final reference time from the minimum, `no_allowance` uses measured durations without clock adjustments, and `neither` removes both. All four retain failed checks. Separately, `no_veto` lifts only the external test veto. The script replays a temporary copy for each of the 19 failed vetoes. All 19 had failed timed checks. Only the unmodified full rule is evidence of an actual certificate. Scores use exact integer product comparisons. Displayed speedups use eight decimals. An empty speedup means there was no usable measurement. `combined_Y` is available only for the five-task experiment.

The verifier plan's `artifact_sha256` identifies the staged program. Use it with the task and frozen configuration to find reusable code. Preserve session tags and original repeats. The [archive format](../../../proofs/CertifiedTiming/Verifier.lean) records digests and verdicts. It does not store the full answers needed to reassess validity.

## Reproduce from a clean checkout

Run from the repository root with Python 3.10+ and the [build prerequisites](../../../README.md#build-and-check).

```sh
(cd proofs && lake build timing-verifier)
python3 paper/brief/evidence/paired.py
python3 paper/brief/evidence/reuse.py
```

[reuse.py](reuse.py) reads the tracked ZIP, copies only plan and archive JSON into a temporary directory, calls the local Lean verifier on every pair and compares both derived CSVs byte for byte. It checks the bundled solver files against their plans for the 15 labeled attempts, 33 paired programs and seven flow controls. No model, cloud account or executable from the ZIP is needed. The CPU survey is reconstructed from its logged results. Its runs are separate from the 135 replays.

With the private `runs/` working tree available, add these checks. The first verifies all 45 graded local Qwen solver files against both the session trace and the plan. The others rebuild the original paper exports.

```sh
python3 paper/brief/evidence/reuse.py --local
cd paper/brief/evidence
python3 evidence.py | diff -u evidence.csv -
python3 paired.py --export | diff -u paired.csv -
```

Use `reuse.py --write` to refresh only `replay.csv` and `cpu.csv`. Keep the source bundle unchanged. For the historical flow matrix see `03_mechanism_ablation/ablation_results.json` inside the ZIP. For the graph screens see `04_vf2_generator_fix_and_qwen_screen/qwen_vf2_screen.json`. The older Opus, hardware and GPU checks in the bundle use separate protocols. Do not pool them with the Qwen or five-task results.
