# Certifying Time-Based Rewards

Can an evaluator pay an untrusted program for a speedup without letting the program set its own baseline or clock?

[**Read the research brief**](paper/brief/brief.pdf) · [Research audit](AUDIT.md) · [Next experiments](ROADMAP.md) · [Benchmark guide](benchmarks/README.md)

The manager runs a clean reference before loading the submission. Each worker receives a fresh case and nonce, commits to an answer, then reveals it for checking. The manager measures the exchange externally. Setup and the full reveal are outside that interval.

For an accepted run, faithful records, a valid checker and bounded clock errors give

$$P \le S(L,U) \le S(t^{\mathrm{ref}}, t^{\mathrm{cand}}).$$

Here $P$ is the payout, $L$ a lower bound on reference time and $U$ an upper bound on candidate time. The score $S$ rewards longer reference times and shorter candidate times. The rule supports deadlines and geometric-mean speedups. A failed gate pays zero.

**What this establishes.** The bound concerns one measured exchange. An input-dependent shortcut can earn a valid payout. A genuinely faster program may be refused. The [pilot records](paper/brief/evidence/evidence.csv) show zero certified payouts for all 45 graded stress submissions, including all 15 labeled attempts. This experiment cannot establish how much manipulation the grader prevents.

## Build and check

Use [Elan](https://github.com/leanprover/elan) for the [pinned Lean version](proofs/lean-toolchain), a C compiler and Python 3.10 or later. The isolated integration suite also needs Docker.

```sh
(cd proofs && lake build)
python3 benchmarks/validate.py
python3 -m unittest -v verifier/test_verifier.py
python3 verifier/test_verifier.py --docker
```

The native suite skips platform-specific tests where necessary. The Linux suite exercises live isolation. Run untrusted evaluations on a dedicated, disposable Linux system. The manager runs as root and cleans up processes by worker user ID. Keep live logs under private ancestors outside `/tmp`.

## Replay an archive

```sh
proofs/.lake/build/bin/timing-verifier verify evaluation-plan.json run-archive.json
```

Replay reads the supplied plan, observations and checker verdicts without running the submission. A zero payout has exit status 1. Verify the provenance of both files separately. A `full` certificate records a restricted filesystem view. The optional `timing only` mode drops the case-secrecy claim.

## Navigate the implementation

| Question | Start here |
|---|---|
| What is proved? | [Lean composition](proofs/CertifiedTiming/MainTheorem.lean) and [assumption audit](AUDIT.md) |
| What runs? | [CLI](proofs/Main.lean), [manager](proofs/CertifiedTiming/Runner.lean), [C platform](proofs/c/platform.c), [Python driver](verifier/python_driver.py) |
| What does replay trust? | [Verifier](proofs/CertifiedTiming/Verifier.lean) and [regression tests](verifier/test_verifier.py) |
| How do I evaluate a task? | [50-task catalog and commands](benchmarks/README.md) and [VF2 case study](benchmarks/tasks/vf2-speedup-networkx/README.md) |

The research brief lives in [paper/brief](paper/brief). The full report has a separate [directory](paper/report).

## Rebuild the brief

With TeX Live and `latexmk`, compile [main.tex](paper/brief/main.tex) with the command below. Section sources are in [paper/brief/sections](paper/brief/sections), with shared settings in [preamble.tex](paper/brief/preamble.tex) and bibliography entries in [references.tex](paper/brief/references.tex).

```sh
(cd paper/brief && latexmk -pdf -outdir=build -jobname=brief main.tex && cp build/brief.pdf .)
```

Edit the [workflow](paper/brief/figures/workflow-v3.excalidraw) in Excalidraw. Its [vector export](paper/brief/figures/workflow-v3.pdf) is included directly in the paper. After an edit, export the selection as SVG, convert that SVG to a tightly cropped PDF and replace `paper/brief/figures/workflow-v3.pdf` before compiling.

The [evidence script](paper/brief/evidence/evidence.py) rebuilds the pilot CSV from the local `runs/eval-qwen/` logs and archives. Those raw files are outside Git. The graph-order diagnostic is independent of those logs. See the [reproduction notes](AUDIT.md#reproduction).
