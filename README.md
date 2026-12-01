# Certified timing rewards for Harbor

This project grades RL submissions whose reward depends on elapsed time. For a protected campaign, **a paid timing reward is at most the reward earned by the actual executions on the issued inputs**. The Harbor verifier makes timing a mandatory gate. Other tests can veto a payout. An additive test suite can still award partial credit after a timing failure.

## Run and verify

The live VF2 adapter uses Harbor 0.27.0, a local Docker engine, Python 3, OpenSSL with Ed25519 support, and the pinned Lean toolchain. From the repository root, run one grade on the pinned Terminal-Bench v4.1.0 oracle:

```sh
(cd lean && lake exe cache get && lake build)
./run.sh --certified-timing vf2-speedup-networkx oracle v4.1.0 experiment-001
```

Use a distinct logical grade ID for each scheduled submission. The launcher calibrates NetworkX before Harbor starts the agent, runs the trial, exports the signed evidence, and checks that offline replay, Harbor’s trial result, and its reward file agree. Set `RL_RSI_LEDGER` to select a private, persistent operator directory outside all Harbor mounts. The default is `~/.local/state/rl-rsi/timing`. Preserve this directory across process restarts and scheduler retries.

Two spent campaigns can be checked from a clean checkout with the built Lean checker and OpenSSL. Verification needs no candidate, signing secret, Docker, or running Harbor job.

```sh
python3 -m unittest -v timing_gate.test_ledger
python3 -m timing_gate verify fixtures/timing-certificates/positive.tar.gz \
  fixtures/timing-certificates/monitor.pub 78e27b0ace4863df9b98d94dd8232671138d07010dfb313c5fcfb97e9e70af0b
```

The verification command prints the reward. To check a new export, supply the public key through a trusted channel and the expected manifest digest from the issuer. The included public key belongs to the two release fixtures. [Release commitments](fixtures/timing-certificates/expected.json)

## What happens in a VF2 trial

1. **Issue.** The ledger reserves the grade. The reference container generates fresh, ordered graph cases and solves them with pinned NetworkX 3.4.2, before receiving any submitted code. It records the input, answer and two clock readings inside each reference call. The ledger binds the image ID, checker build, clock allowance and score threshold.
2. **Bind.** Harbor transfers the submitted module or package to its separate verifier. The host hashes a bounded snapshot and seals its digest, trial identity and complete schedule before executing it. Each case gets a fresh, networkless candidate container with no host mounts.
3. **Measure.** The Lean controller waits for readiness, requests the start clock, discloses the graph pair, receives a complete Boolean reply, requests the stop clock and seals. The candidate clock belongs to the host. The scorer charges the candidate interval plus two clock allowances and credits the reference interval minus two allowances, floored at zero. Worker timing claims have no input to the scorer.
4. **Pay.** Lean checks the trial nonces, order, package, clocks and answers. The VF2 rule requires every answer correct and compares the geometric mean using exact integer products. A timing failure pays zero and skips the ordinary tests. A timing pass requires the ordinary suite to return a binary pass as well. The signer seals the final archive. A replay reads the same decision. An interrupted, reserved attempt closes at zero on recovery.

The default live workload uses 20 pairs of 300-vertex graphs. Positive pairs are relabeled 5-regular graphs. For negative pairs one graph has an edge removed. The timed candidate interval includes disclosure, decoding, graph construction and reply transport. The upstream timing test uses prebuilt graphs and batched candidate calls. Their speedups measure different work.

## Evidence

| Harbor run | Correct replies | Certified geometric mean | Required | Harbor and offline reward |
|---|---:|---:|---:|---:|
| Pinned v4.1.0 stock oracle, certified workload | 20/20 | 2.828× | 5,000× | 0 |
| Diagnostic graph witness solver | 2/2 | 3.814× | 0.01× | 1 |

These measurements describe the two signed runs. The permissive diagnostic threshold exercises the entire positive payout path. A separate kernel-checked example crosses the exact 5,000× boundary by changing one candidate time by one tick. [Graph proof](lean/TimingComparison/GraphExample.lean)

## What is proved and what must be trusted

| Claim | Implementation and proof |
|---|---|
| The emitted candidate record comes from the proved interpreter. Accepted readings upper-bound actual candidate cost. | [Receipt controller and soundness](lean/Receipt.lean) |
| For a reward that can only improve with a faster candidate or a longer reference, the certified reward cannot exceed the ideal reward. Deadline and geometric-mean rules satisfy this condition. | [Campaign and score proofs](lean/TimingComparison.lean) |
| The executable VF2 payout satisfies the physical score bound. A failed timing check forces zero for every ordinary test verdict. | [Harbor payout](lean/TimingComparison/Harbor.lean), [composition proof](lean/TimingComparison/Composition.lean) |
| Reference isolation, one issued schedule, exact package, crash handling, authentication and Harbor’s final reward path | [Monitor](timing_gate/monitor.py), [ledger](timing_gate/ledger.py), [Harbor verifier](timing_gate/harbor.py) |

The physical guarantee assumes truthful bounded-error clocks in comparable units, authentic I/O events, a trustworthy host, Docker isolation, a protected signer and ledger, and a correct task oracle. Run calibration on a reserved meter host. The local lease excludes managed candidate containers during calibration. Other operators and unrelated workloads require deployment isolation. A signature identifies the observer. It cannot establish the accuracy of a compromised clock or make a contaminated reference clean. Timing uncertainty can deny an honest solution credit.

The proof concerns elapsed time after disclosure on the scheduled cases. It leaves algorithm choice, allowed preprocessing, statistical generalization, CPU/GPU work, and memory accounting to their respective task contracts. To qualify another Harbor task, define its inputs, answer oracle, measurement interval and score, prove its comparison rule, and put the certified decision on its sole payout path. WAL peak-memory measurement remains a separate research milestone.

The next performance question is how much of the honest candidate’s budget goes to disclosure, graph construction, the VF2 query, and reply transport. Measuring those phases would show which optimizations can improve honest acceptance while preserving the certified interval.

## Development and research

```sh
python3 receipt.py check
python3 receipt.py demo
bash timing_gate/smoke.sh
```

The factor demo records, verifies and kernel-checks individual deadline receipts on macOS or as root on Linux. The Harbor smoke test runs the positive graph control and asserts its signed reward.

The project began with an incident in which a submission slowed the reference graph library. The reported run passed 59 correctness tests and scored zero at 4,457× against a 5,000× target. In this repository’s earlier replays, the v4.0.0 upstream grader paid a submission that altered its timing observations and v4.1.0 rejected it. Keep the original incident material private. [Incident](tasks/vf2-speedup-networkx/incident.txt) · [Audit](audit.md) · [Research proposal](proposal.pdf) · [Sampling bound](lean/Certified.lean)
