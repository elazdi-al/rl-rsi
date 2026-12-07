# Certifying timing rewards

Given a faithful monitor and bounded clock error, a paid timing score cannot exceed the score earned on the same cases, answers and execution intervals. Lean proves this for monotone scoring rules, including deadlines and geometric-mean speedup targets. A signed campaign lets another evaluator replay the decision without running the submission.

**[Research brief](paper/brief.pdf)** · [Evidence, limitations and next experiments](docs/research.md) · [LaTeX source](paper/main.tex) · [Editable figure](paper/workflow.excalidraw)

## What the evidence shows

| Released graph campaign | Correct replies | Geometric-mean speedup | Target | Harbor reward |
|---|---:|---:|---:|---:|
| Supplied solver | 20/20 | 2.828× | 5,000× | 0 |
| Positive control | 2/2 | 3.814× | 0.01× | 1 |

The first row combines ten relabeled isomorphic pairs (95.885×) and ten one-edge deletions (0.083×). The control verifies that a passing timing decision reaches Harbor on a fixture. A byte-count control on the same 20 inputs took 16.045–17.352 ms in geometric-mean charge across three passes. The stock reference credits would allow only 8.745 µs at the target. The certified interval includes delivery, decoding, graph construction and return transport. Terminal-Bench times queries on prebuilt graphs and batches candidate calls. [Upstream speed test](https://github.com/harbor-framework/terminal-bench/blob/4070d6cef56a7d20cb5dc98d5e10ada88a6b9440/tasks/vf2-speedup-networkx/tests/test_outputs.py)

On a fixed eight-case panel, the honest solver earned a Harbor reward in **3 of 3** independently qualifying campaigns at parity and **1 of 3** at a 2.5× target selected from the pilot. All three attempts at 10× missed the independent target. Every graded reply was correct. These are repeated campaigns on one machine. [Honest acceptance study and replay instructions](docs/honest-acceptance.md)

## Reproduce

From the repository root, use the pinned Lean toolchain, Python 3.12+ and OpenSSL with Ed25519 support. The active checker builds with Lean's bundled libraries.

```sh
(cd lean && lake build)
python3 -m unittest -v timing_gate.test_ledger
python3 -m timing_gate.acceptance replay evidence/honest-acceptance.json.xz
python3 receipt.py check
```

The release test authenticates both archives and independently recomputes the answer counts and rounded speedups. To replay either payout directly, supply the public key and the digest of the expected plan. For new evidence obtain both independently of the archive.

```sh
python3 -m timing_gate verify evidence/stock.tar.gz evidence/monitor.pub \
  b4c21e55d7de7ffe234223ec807556b4855629e4583cb4a66b639cf06f418050
python3 -m timing_gate verify evidence/positive.tar.gz evidence/monitor.pub \
  78e27b0ace4863df9b98d94dd8232671138d07010dfb313c5fcfb97e9e70af0b
```

Expected payouts are `0` and `1`. Adding `--require-hardware docker-quota` or `--require-hardware fixed-clocks` yields zero for both historical archives. Their signed records contain elapsed-time evidence only. A failed authentication raises an error.

## Run a task

Fresh campaigns need Harbor 0.27.0 and Docker. Use a unique grade ID and preserve the private ledger across retries. Set `RL_RSI_LEDGER` to an operator-owned directory outside Harbor mounts, or use the default `~/.local/state/rl-rsi/timing`.

```sh
./run.sh --certified-timing vf2-speedup-networkx oracle v4.1.0 experiment-001
bash timing_gate/smoke.sh
```

To repeat the transport experiment after building the timing image, run `python3 -m timing_gate transport`. It authenticates the stock inputs, runs three complete passes through fresh workers, and prints raw timestamps. [Recorded diagnostic](evidence/transport.json)

The benchmark launcher audits Harbor's reward and exports the certificate under the job in `runs/`. The smoke script runs a graph positive control through Harbor and a second workload, integer summation, through the same Docker monitor, ledger and offline checker.

For a local Harbor task, build the image with `docker build -t rl-rsi-timing:2 timing_gate/image`. Issue the campaign **before the agent starts**, then select the shared verifier. This example assumes the task supplies a Python module named `totals` at `/app/totals.py`, a separate single-step verifier, and an ordinary reward in {0, 1}. The low target is for an integration check.

```sh
python3 -m timing_gate issue "$ledger" "$grade" --task integer_sum --module totals \
  --cases 2 --threshold 1 --denominator 10000000 --cpus 1 --memory-mib 128
PYTHONPATH="$PWD" harbor run -p "$task_dir" -a oracle -e docker -o runs --job-name "$job" -y \
  --verifier timing_gate.harbor:CertifiedTiming --verifier-kwarg "ledger_dir=$ledger" \
  --verifier-kwarg "grade=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$grade")"
python3 -m timing_gate audit "$ledger" "$grade" "runs/$job"
```

Here `ledger` is an absolute private path, `grade` and `job` are fresh IDs, and `task_dir` is the local task directory. An adapter supplies three functions. `reference()` loads the trusted implementation, `case(reference, i)` supplies a private ASCII input line and its expected reply, and `answer(module, payload)` invokes either implementation. Add an adapter to the operator's image and pass its name with `--task`. The shared module owns disclosure, reference acquisition, limits, signing, vetoes, and replay. [Graph adapter](timing_gate/image/adapters/vf2.py) · [Integer adapter](timing_gate/image/adapters/integer_sum.py)

New plans bind the requested CPU quota and memory cap. The monitor records Docker's configured values for the reference container and each candidate worker. Replay checks every observation. Physical CPU and DRAM frequency, effective bandwidth, thermal state and competing host load require additional evidence. Issuance with `--hardware fixed-clocks` refuses the campaign before grading.

## Proofs and supporting material

| Question | Entry point |
|---|---|
| Does the charge cover disclosure through reply? | [Receipt.lean](lean/Receipt.lean), `accepted_charge_bounds_cost` |
| How do inner reference samples bound the score? | [TimingComparison.lean](lean/TimingComparison.lean), `reference_credit_sound` and `measured_score_sound` |
| What does the executable pay? | [Harbor.lean](lean/TimingComparison/Harbor.lean), `harbor_payout_sound` |
| How do other conditions affect payout? | [Composition.lean](lean/TimingComparison/Composition.lean), `failed_timing_never_pays` and `resource_gated_sound` |

`python3 receipt.py demo` records and kernel-checks the individual deadline fixtures on macOS or as root on Linux. The brief builds with `latexmk -pdf -jobname=brief -outdir=build main.tex` inside `paper/`. The same source compiles with pdfLaTeX on Overleaf.

The [original proposal](docs/history/proposal.tex), [historical static audit](docs/history/audit.md), and [archived probability proof with pinned build files](docs/history/probability-proof.tar.gz) document the earlier sampling result. Extract the proof archive into an empty directory and run `lake build` there. CI fetches the three imported Mathlib modules from cache first. The [original incident transcript](docs/incident.txt) is retained for private research. [Public incident report](https://www.vals.ai/incidents/vals-muse-networkx-baseline-delay)
