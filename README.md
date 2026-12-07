# Certifying timing rewards

A timing grader can overpay, for example when a submission slows down the reference it is compared against. This repository builds a grader that cannot. Lean proves that the paid score never exceeds the score earned on the same cases, answers and execution intervals, for any monotone scoring rule, given a faithful monitor and bounded clock error. Each campaign leaves a signed record that anyone can replay without rerunning the submission.

[Research brief](paper/brief.pdf) · [Evidence and limitations](docs/research.md) · [Honest acceptance study](docs/honest-acceptance.md)

## Results

Two released campaigns on Terminal-Bench's `vf2-speedup-networkx` exercise both payout paths.

| Campaign | Correct replies | Geometric-mean speedup | Target | Reward |
|---|---:|---:|---:|---:|
| Supplied solver | 20/20 | 2.828× | 5,000× | 0 |
| Positive control | 2/2 | 3.814× | 0.01× | 1 |

The supplied solver scored 95.885× on ten relabeled isomorphic pairs and 0.083× on ten one-edge deletions. The 5,000× target allows 8.745 µs per case, but on this host a worker that only counts the input bytes takes 16 to 17 ms. Unlike the [upstream speed test](https://github.com/harbor-framework/terminal-bench/blob/4070d6cef56a7d20cb5dc98d5e10ada88a6b9440/tasks/vf2-speedup-networkx/tests/test_outputs.py), the certified interval includes delivery, decoding and graph construction.

On a fixed eight-case panel, an honest solver that met the target under independent timing was paid in 3 of 3 campaigns at parity and 1 of 3 at 2.5×. It never met 10×. Every graded reply was correct. All runs used one machine.

## Check the release

You need the Lean toolchain in `lean/lean-toolchain`, Python 3.12 or later, and OpenSSL with Ed25519.

```sh
(cd lean && lake build)
python3 -m unittest -v timing_gate.test_ledger
python3 receipt.py check
python3 -m timing_gate.acceptance replay evidence/honest-acceptance.json.xz
```

To replay one payout, pass the archive, the public key and the expected plan digest. For new evidence, get the key and the digest from a source other than the archive.

```sh
python3 -m timing_gate verify evidence/stock.tar.gz evidence/monitor.pub \
  b4c21e55d7de7ffe234223ec807556b4855629e4583cb4a66b639cf06f418050    # prints 0
python3 -m timing_gate verify evidence/positive.tar.gz evidence/monitor.pub \
  78e27b0ace4863df9b98d94dd8232671138d07010dfb313c5fcfb97e9e70af0b    # prints 1
```

Both archives pay 0 under `--require-hardware docker-quota` or `fixed-clocks`, because they record elapsed time only.

## Run a campaign

You need Harbor 0.27.0 and Docker. Use a new grade ID for every campaign. The private ledger defaults to `~/.local/state/rl-rsi/timing`. To move it, set `RL_RSI_LEDGER`. Keep it across retries and outside Harbor's mounts.

```sh
./run.sh --certified-timing vf2-speedup-networkx oracle v4.1.0 experiment-001
bash timing_gate/smoke.sh
```

`run.sh` issues the campaign, runs Harbor, audits the reward and exports the certificate to `runs/`. `smoke.sh` runs a graph positive control and an integer-sum task end to end. `python3 -m timing_gate transport` repeats the [transport measurement](evidence/transport.json).

### Add a task

A task adapter in `timing_gate/image/adapters/` defines three functions. The shared code handles disclosure, reference timing, resource limits, signing, vetoes and replay.

- `reference()` loads the trusted implementation.
- `case(reference, i)` returns a private ASCII input line and its expected reply.
- `answer(module, payload)` calls either implementation on one input.

To grade your own Harbor task, issue the campaign **before the agent starts**, run Harbor with the shared verifier, then audit. The task needs its own single-step verifier with a reward of 0 or 1. This example grades `/app/totals.py` with the [integer adapter](timing_gate/image/adapters/integer_sum.py) at a low test target.

```sh
docker build -t rl-rsi-timing:2 timing_gate/image
python3 -m timing_gate issue "$ledger" "$grade" --task integer_sum --module totals \
  --cases 2 --threshold 1 --denominator 10000000 --cpus 1 --memory-mib 128
PYTHONPATH="$PWD" harbor run -p "$task_dir" -a oracle -e docker -o runs --job-name "$job" -y \
  --verifier timing_gate.harbor:CertifiedTiming --verifier-kwarg "ledger_dir=$ledger" \
  --verifier-kwarg "grade=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$grade")"
python3 -m timing_gate audit "$ledger" "$grade" "runs/$job"
```

`ledger` is an absolute private path. `grade` and `job` are fresh IDs. `--cpus` and `--memory-mib` bind Docker limits into the plan, and replay checks them. Docker limits do not fix CPU or memory frequency, so `--hardware fixed-clocks` refuses to issue.

## Proofs

| Question | Lean theorem |
|---|---|
| Does the charge cover disclosure through reply? | `accepted_charge_bounds_cost` in [Receipt.lean](lean/Receipt.lean) |
| Do reference samples taken inside the call bound the score? | `reference_credit_sound` and `measured_score_sound` in [TimingComparison.lean](lean/TimingComparison.lean) |
| What does the executable pay? | `harbor_payout_sound` in [Harbor.lean](lean/TimingComparison/Harbor.lean) |
| How do other conditions affect the payout? | `failed_timing_never_pays` and `resource_gated_sound` in [Composition.lean](lean/TimingComparison/Composition.lean) |

`python3 receipt.py demo` records and kernel-checks the single-deadline fixtures on macOS, or as root on Linux. To build the brief, run `latexmk -pdf -jobname=brief -outdir=build main.tex` inside `paper/`. The [workflow diagram](paper/workflow.excalidraw) is editable in Excalidraw.

## Background

The [Vals AI incident report](https://www.vals.ai/incidents/vals-muse-networkx-baseline-delay) on Muse Spark Open motivated this work. A copy of its text is in [docs/incident.txt](docs/incident.txt) for private research. The original proposal, the static task audit and the Mathlib probability proof remain in commit `7848beb`, under `docs/history/` and `lean/Certified.lean`.
