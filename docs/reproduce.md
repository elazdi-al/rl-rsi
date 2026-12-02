# Reproduce the timing results

Run the commands below from the repository root. The Lean toolchain is pinned in `lean/lean-toolchain`. The offline check requires Python 3 and OpenSSL with Ed25519 support. A live trial also requires Harbor 0.27.0 and a local Docker engine.

## Build and replay

```sh
(cd lean && lake exe cache get && lake build)
python3 -m unittest -v timing_gate.test_ledger
```

The test suite checks both signed release runs against [the recorded payouts and expected manifest hashes](../evidence/expected.json). The public key identifies the signing authority. The expected hash identifies the exact issued plan. For new evidence, obtain both through a trusted channel.

```sh
python3 -m timing_gate verify evidence/stock.tar.gz evidence/monitor.pub \
  b4c21e55d7de7ffe234223ec807556b4855629e4583cb4a66b639cf06f418050
python3 -m timing_gate verify evidence/positive.tar.gz evidence/monitor.pub \
  78e27b0ace4863df9b98d94dd8232671138d07010dfb313c5fcfb97e9e70af0b
```

The first command prints `0` and the second prints `1`. Replay checks the signatures and recomputes the grade without running either graph program.

## Run a fresh Harbor trial

```sh
./run.sh --certified-timing vf2-speedup-networkx oracle v4.1.0 experiment-001
```

Use a distinct logical grade ID for each scheduled submission. The launcher records the reference before starting the agent, runs the submitted package in fresh isolated workers, and checks the signed verdict against Harbor’s final reward. It exports the certificate under the job’s `runs/` directory. Set `RL_RSI_LEDGER` to an operator-owned, persistent directory outside all Harbor mounts. The default is `~/.local/state/rl-rsi/timing`. Preserve it across restarts and retries.

The default contract covers 20 graph pairs and a 5,000× target. The candidate receives the graph data after its clock has started. The upstream performance test uses prebuilt graphs and batches candidate calls. Keep their measurements separate when reporting results.

## Supporting checks

```sh
python3 receipt.py check
python3 receipt.py demo
bash timing_gate/smoke.sh
```

The factor checks exercise the individual deadline receipts underlying the campaign proof. The demo runs on macOS or as root on Linux. The Harbor smoke test exercises the positive payout path with a predeclared 0.01× threshold.

## Build the brief

Upload [main.tex](../paper/main.tex) to a blank Overleaf project and select pdfLaTeX. The figure is drawn in the source. For local builds, run `latexmk -pdf -jobname=brief -outdir=build main.tex` inside `paper/` and open `build/brief.pdf`. To edit the diagram in Excalidraw, open [workflow.excalidraw](../paper/workflow.excalidraw). The TeX and Excalidraw figures are independently editable.
