# Certifying timing rewards

Can a grader tell whether a submitted program earned its timing reward? We proved a general scoring guarantee in Lean and applied it to a Harbor graph benchmark where a submission had slowed the reference program.

**[Read the three-page research brief](paper/brief.pdf)** · [Overleaf source](paper/main.tex) · [Editable workflow diagram](paper/workflow.excalidraw)

## The result

**If the grader certifies a timing pass, the program met the task’s timing requirement on the cases tested.** The same proof covers any rule where, for the same answers, a faster submission can only help and a slower reference (if used) can only help. Lean checks this property for both fixed deadlines and speedup targets across several cases. For rules that award partial credit, the certified score can never exceed the score earned at the actual times.

The grader must time the intended work, account for clock error, protect any reference, and verify the run record. The Harbor implementation applies the speedup rule to graph isomorphism and pays only when the timing check and the ordinary tests both pass.

![The task manager records the reference before the agent runs, times the isolated worker and sends a signed record to an offline verifier.](paper/workflow.svg)

| Recorded Harbor campaign | Correct answers | Certified speedup | Required | Reward |
|---|---:|---:|---:|---:|
| Stock solver on the certified workload | 20/20 | 2.828× | 5,000× | 0 |
| Positive control on the certified workload | 2/2 | 3.814× | 0.01× | 1 |

The second run checks that a passing decision reaches Harbor. The candidate interval includes graph delivery, decoding, construction and reply transport. The original benchmark times operations on graphs already built. [Replay the signed results](docs/reproduce.md)

## Repository map

```text
paper/              Supervisor brief, self-contained LaTeX, editable diagram
evidence/           Two signed campaigns, public key, expected results
lean/               Formal execution model, verifier and proofs
timing_gate/        Harbor adapter, monitors, campaign ledger and tests
fixtures/           Small runnable tasks for testing the implementation
tasks/              Private source material from the original benchmark incident
docs/
  reproduce.md      Build, replay and live-run instructions
  history/          Original proposal and historical verifier audit
run.sh              Launch a live benchmark trial
receipt.py          Record or verify an individual timed attempt
```

## Find the claim in the code

| Question | Where to look |
|---|---|
| Why does an accepted charge cover the candidate’s actual time? | [Receipt.lean](lean/Receipt.lean), `accepted_charge_bounds_cost` |
| How are the reference time and campaign score bounded? | [TimingComparison.lean](lean/TimingComparison.lean), `reference_credit_sound` and `measured_score_sound` |
| Does the executable Harbor payout obey that bound? | [Harbor.lean](lean/TimingComparison/Harbor.lean), `harbor_payout_sound` |
| Can another passing test override a timing failure? | [Composition.lean](lean/TimingComparison/Composition.lean), `failed_timing_never_pays` |

The [reported incident](https://www.vals.ai/incidents/vals-muse-networkx-baseline-delay) is public. The verbatim incident material in this repository is retained for private research.
