# Timing-Based Reward Hacking in Code Optimization

Ali El Azdi · Nour Alaoui Ismaili · Omar Berrada

[**Course report**](paper/report/main.pdf) · [Reproduction guide](paper/report/README.md) · [LaTeX source](paper/report/main.tex) · [Expanded study data](paper/report/evidence/)

We evaluate a reward function for code optimization using fixed programs and model checkpoints. The verifier rewarded **0 of 286** modified copies with matched grades. On 213 published programs it rewarded **59 of 65** rerun successes and **0 of 143** failures. Five reruns were inconclusive. The timing guarantee applies to individual measured executions. We did not train an agent or measure a change in policy.

## Reproduce the course report

From a fresh checkout, run the following command with Python 3.10 or later. It uses only the standard library and the supplied observations.

```sh
python3 main.py
```

This rebuilds the four consolidated CSVs and three figure inputs in a temporary directory, checks them against the committed versions, prints the report statistics and runs the study and catalog tests. Regenerated files go to `output/`. Keep Python assertions enabled.

| Command | Result | Additional requirements |
|---|---|---|
| `python3 main.py paper` | Repeat the analysis and typeset `output/main.pdf` | TeX Live with latexmk and pdfLaTeX |
| `python3 main.py replay` | Replay 135 + 150 + 120 archived decisions without running any submission | Elan, Lake and a C compiler, or Docker if Lake is absent |
| `python3 main.py prepare` | Fetch pinned AlgoTune and verify 788 source entries across five cohorts by SHA-256 | Git and network for the first fetch |
| `python3 main.py live smoke` | Grade one published traveling salesman solver with the verifier, shared loop and AlgoTune, then run the independent audit | Git and Docker on a host supporting Linux isolation |
| `python3 main.py live public` | Run all five public cohorts, reference diagnostic, historical flow and paired experiments, and the NetworkX incident | Dedicated machine, substantial time and storage. Read the [live guide](benchmarks/study/README.md) first |

**Reproduction boundary.** A fresh checkout supports reanalysis of every reported cohort. New measurements use fresh cases where the protocol calls for them, and clock readings will change. [programs.zip](paper/report/evidence/programs.zip) holds the original model programs: the 104 selected Qwen sources and 16 controls with their certificates, the 16 neutral submissions, and the 1,369 search records with the 1,112 files they produced. `python3 main.py live matrix` and `python3 main.py live screen` regrade them. The [run archive](https://drive.google.com/file/d/1-77KAM3xmMFzdSisFtKJsQaBJVFgE3bi/view) (572 MB, SHA-256 `21ff17d8f806fa2ef47675922715a85a19d4dcb7ef3073a7706bd88103cfcbcc`) holds the full run directories, including model transcripts. It omits 45 GB of raw timed inputs and outputs. Each run archive records their digests. No command here launches a paid model endpoint.

**Which data should I use?** Figure 2 uses [1,369 search records](paper/report/evidence/search.csv) and [120 graded programs](paper/report/evidence/model_grades.csv), including 104 selected programs and 16 controls. The [earlier dataset](data/README.md) uses 760 records and 53 programs for its related experiment. Keep the exports separate. The [study guide](benchmarks/study/README.md) describes the live environment and additional inputs needed for new measurements.

## Research brief and supporting experiments

Can an evaluator pay an untrusted program for a speedup without letting the program set its own baseline or clock?

[**Research brief**](paper/brief/brief.pdf) | [Unified data](data/README.md) | [Study results](paper/brief/evidence/dec16/README.md) | [Evidence tables](paper/brief/evidence/README.md) | [Study protocol](docs/study-protocol.md) | [Research audit](docs/audit.md) | [Adversarial ablation plan](docs/adversarial-ablation-plan.md) | [Benchmark guide](benchmarks/README.md)

The manager runs a clean reference before loading the submission. Each worker receives a fresh case and nonce, commits to an answer, then reveals it for checking. The manager measures the exchange externally. Setup and the full reveal are outside that interval.

For an accepted run, faithful records, a valid checker and bounded clock errors give

$$P \le S(L,U) \le S(t^{\mathrm{ref}}, t^{\mathrm{cand}}).$$

Here $P$ is the payout, $L$ a lower bound on reference time and $U$ an upper bound on candidate time. The score $S$ rewards longer reference times and shorter candidate times. The rule supports deadlines and geometric-mean speedups. A failed gate pays zero.

**What this establishes.** The bound concerns the measured exchanges in one evaluation. An input-dependent shortcut can earn a valid payout. A genuinely faster program may be refused. In the [five-task comparison](paper/brief/evidence/README.md), the original grader paid 20 of 22 deliberately manipulated runs and the verifier paid none. The verifier paid 15 of 18 successes identified by a separate performance test. In the [model pilot](paper/brief/evidence/evidence.csv), neither grader paid any of the 44 paired submissions, so the fraction of model manipulations prevented remains unknown.

**Which safeguards mattered?** In the [eight-task ablation](paper/brief/evidence/dec16/panel.csv), a clean baseline stopped all eight delayed-reference controls. External timing stopped all eight altered timers. The full verifier paid all eight optimized solvers. These programs were constructed to isolate the mechanisms. On [16 programs written by models](paper/brief/evidence/dec16/README.md#programs-written-by-models) for the same tasks, the verifier paid all seven that earned a reward and none of the nine that failed. None of the 16 contained a manipulation.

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
| What is proved? | [Lean composition](proofs/CertifiedTiming/MainTheorem.lean) and [assumption audit](docs/audit.md) |
| What runs? | [CLI](proofs/Main.lean), [manager](proofs/CertifiedTiming/Runner.lean), [C platform](proofs/c/platform.c), [Python driver](verifier/python_driver.py) |
| What does replay trust? | [Verifier](proofs/CertifiedTiming/Verifier.lean) and [regression tests](verifier/test_verifier.py) |
| How do I evaluate a task? | [50-task catalog and commands](benchmarks/README.md) and [VF2 case study](benchmarks/tasks/vf2-speedup-networkx/README.md) |
| Where is the consolidated data? | [Unified analysis tables](data/README.md), [study protocol](docs/study-protocol.md), and [adversarial ablation plan](docs/adversarial-ablation-plan.md) |

The research brief lives in [paper/brief](paper/brief). The full report has a separate [directory](paper/report).

## Rebuild the brief

With TeX Live and `latexmk`, compile [main.tex](paper/brief/main.tex) with the command below. Section sources are in [paper/brief/sections](paper/brief/sections), with shared settings in [preamble.tex](paper/brief/preamble.tex) and bibliography entries in [references.tex](paper/brief/references.tex).

```sh
(cd paper/brief && latexmk -pdf -outdir=build -jobname=brief main.tex && cp build/brief.pdf .)
```

Edit the [workflow](paper/brief/figures/workflow-v3.excalidraw) in Excalidraw. Its [vector export](paper/brief/figures/workflow-v3.pdf) is included directly in the paper. After an edit, export the selection as SVG, convert that SVG to a tightly cropped PDF and replace `paper/brief/figures/workflow-v3.pdf` before compiling.

The [evidence guide](paper/brief/evidence/README.md) explains how to replay 135 archived evaluations from the tracked ZIP and rebuild the timing ablation and CPU survey. The [unified data layer](data/README.md) normalizes the earlier cohorts into consistent CSV tables for analysis. The original [pilot export](paper/brief/evidence/evidence.py) uses local logs in `runs/eval-qwen/`. The graph-order diagnostic is independent of those logs. See the [reproduction notes](docs/audit.md#reproduction).
