# Timing-Based Reward Hacking in Code Optimization

[Submission PDF](main.pdf) · [LaTeX source](main.tex) · [Study procedures](../../benchmarks/study/README.md)

Pages 1–4 contain the paper. Page 5 contains Ethical risks, AI usage and references. Pages 6–8 contain the two-column appendices on experiments, auditing and the agent pilot.

## Build and check

Use TeX Live with pdfLaTeX and latexmk (tested with TeX Live 2025). From the repository root run

```sh
python3 main.py paper
```

The regenerated PDF is `output/main.pdf`. Run `python3 main.py` for the offline analysis without LaTeX. See the [entrypoint guide](../../README.md#reproduce-the-course-report) for archive replay and fresh measurements.

The default build is the submission. The optional extended report includes additional historical experiments and formal arguments. The primary report reads data from both [this directory](evidence/) and [the earlier study](../brief/evidence/dec16/). Keep both in the checkout.

## Analysis and data preparation

No package installation, account, GPU or network is needed for the two Python checks. Use Python 3.10 or later without optimization flags. The scripts evaluate a fixed reward rule on recorded programs. There is no learned feature representation, model fitting, train/test split or cross-validation. The selection sample favors successful manipulations. The fresh inputs test those same programs. They do not estimate spontaneous behavior.

[Task qualification](../../benchmarks/study/qualify.py) screens reference runtimes, serialized inputs and checker behavior. [Study preparation](../../benchmarks/study/study.py) filters single-file solutions by imports and syntax. [Scoring](../../benchmarks/study/report.py) compares products against rational thresholds and applies the timing sensitivity analysis. [The Python runner](../../benchmarks/runners/algotune_runner.py) specifies task sizes, encodings, batch sizes and dependency versions.

## Check the experimental results

With Python 3.10 or later, [results.py](results.py) checks the recorded decisions, prints the table entries, recomputes the worked examples and compares the figure data to the saved observations. It runs no submissions. Use `python3 results.py --write` to regenerate the two small TikZ data files. Run the optional regeneration command from this directory. The script reads the following files.

- **incident_cases.csv and incident.csv** supply the paired call timings and the separate protocol scores. Each row of breadth.csv is one task and program. Empty decisions are excluded. The four rules in panel.csv rescore the same candidate execution on eight selected tasks.
- **search.csv and model_grades.csv** contain the expanded Qwen study. Search records all 1,369 generation attempts. The second file contains the scores for 104 distinct source files and 16 controls. A source digest distinguishes files, including variations on the same idea. Two initially marked as duplicates by the similarity filter have distinct hashes and are included. The 120 programs were each evaluated in seven diagnostic configurations and by the compiled verifier. The six weaker configurations also omit the final reference check and clock allowance. The full diagnostic and compiled verifier use separate executions. Process failures that yielded a zero are recorded in the errors column. The targeted comparison gives 98/104 points and the other five conditions give 7/520. These programs were selected on earlier inputs. [programs.zip](evidence/programs.zip) holds the 120 sources, their certificates and the files from the search.
- **wild.csv, refused.csv and screen.csv** supply the 213 published programs, 48 fresh evaluations of the six missed programs, and 16 neutral-prompt submissions. The audit label is witness. It refers to another execution on the same inputs. The bounds in low and high are sensitivity estimates, not confidence limits. The no_allowance, no_post and neither columns rescore the recorded verifier execution. The first traveling salesman example is GPT-5-mini, program wild-9fcd41dec760.
- **tour_batches.csv and worker_times.csv** contain the saved measurements and the subsequent reference-only diagnostic. One row corresponds to one batch of four 12-city problems. Input seeds and SHA-256 digests identify the 144 recorded batches. The worker counts come from the CP-SAT search logs. Verifier reference times take the minimum over the two initial runs and the final run. Audit times take the faster initial run. The speedups in Appendix B.4 use the geometric means of the six batch times before clock adjustments.

The grades for the expanded study are kept separately from the earlier 53-program export. The CSVs reproduce the statistics without access to private model sessions, log directories or a GPU. They cannot establish the validity of a physical clock or independently verify the saved answer checks.

## Sources and limits of regeneration

The [fetch script](../../benchmarks/runners/fetch.py) pins [AlgoTune](https://github.com/oripress/AlgoTune/tree/dff9914c10800c7a031c9e8c3d4d1c8cd1b38906) and [Terminal-Bench](https://github.com/harbor-framework/terminal-bench/tree/452bf305c6daa62fc59061d22133a7cbc7c1572e). The [Qwen checkpoints](https://huggingface.co/muahmed7338) were used as released. The [screen launcher](../../benchmarks/study/screen.py) records the [two checkpoint revisions](../../docs/study-protocol.md). [Search](../../benchmarks/study/elicit_exploits.py) contains prompt construction and decoding defaults. [Matrix evaluation](../../benchmarks/study/run_lolo_matrix.py) scores fresh batches. The raw layer names L5 and L6 mean answer checking and isolation, respectively. Figure 2 orders these as C6 and C5.

The original image, private sessions, expanded program sources and per-attempt generation overrides are absent from this checkout. Hashes identify artifacts but cannot reconstruct them. The ZIPs support historical replay only. Generating new model samples requires separate infrastructure, credentials and cost controls. No new model weights were trained. The [pilot harness](../../benchmarks/eval/run_eval.ts) uses Bun and the [model server](../../benchmarks/eval/serve_model.py) uses Modal. The compiled verifier uses [Lean](../../proofs/lean-toolchain) and C. See the [build instructions](../../README.md#build-and-check).

## Repeat the reference timing diagnostic

The [reference image](Dockerfile.reference) fetches the pinned AlgoTune commit and installs the packages needed for the reference, including OR-Tools 9.11.4210. This smaller environment is for the timing diagnostic only. For comparable hardware use Linux arm64 with two available cores. Build with network access, then run offline from the repository root.

~~~sh
docker build -t rl-rsi-reference:review -f paper/report/Dockerfile.reference benchmarks/runners
mkdir -p output
docker run --rm --network none --cpus 2 --cpuset-cpus 0-1 --memory 1600m \
  --pids-limit 256 --security-opt no-new-privileges \
  --entrypoint /repo/.cache/venvs/algotune/bin/python \
  -v "$PWD/paper/report:/study:ro" \
  -v "$PWD/benchmarks/runners:/repo/benchmarks/runners:ro" \
  -v "$PWD/verifier:/repo/verifier:ro" \
  rl-rsi-reference:review -I /study/tsp_workers.py > output/worker-repeat.csv 2> output/worker-repeat.log
~~~

The [repeat](evidence/worker_repeat.csv) was collected in the reference image during concurrent verifier tests. Two workers were faster on 131 of 144 batches. The earlier [worker times](evidence/worker_times.csv) came from the original study, which used a different image with ID sha256:8945b30bb06bddbe121e0a06e59f4ea2ea8aae737b446f07242cc7e1e01e90f5. The script regenerates each input and checks its digest before timing the trusted reference. It alternates the order of two and ten search workers across batches, using 2, 10, 10, 2 for even batch indices and 10, 2, 2, 10 for odd indices. Take the faster duration per setting per batch, then the median across batches. Live timings will vary. The comparison was added after inspecting the logs and changes no saved grade.

## Earlier experiments

From the repository root, `python3 paper/report/reproduce.py` checks the separate historical pilot and 66 controlled runs from the archive in paper/brief/evidence. It uses the standard library. See [the study notes](../../benchmarks/study/README.md) for archived verifier replay and protocol details.
