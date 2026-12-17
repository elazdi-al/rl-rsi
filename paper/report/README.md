# Timing-Based Reward Hacking in Code Optimization

The four-page paper ends with the conclusion. Appendix A and the references share page 5. Page 6 describes AI use and the earlier agent pilot. Use pdfLaTeX with TeX Live. From this directory run

~~~sh
latexmk -pdf -halt-on-error -interaction=nonstopmode main.tex
python3 results.py
~~~

The repository keeps the opening sections from the upstream draft, including the abstract's editorial placeholder. The Overleaf export fills that line with the two main results. To restore the unedited opening in that export, change the abstract input in main.tex to sections/abstract-frozen. Pages 3 and 4 are in [manipulations.tex](sections/manipulations.tex) and [improvements.tex](sections/improvements.tex). The supplementary analysis is in [results.tex](appendices/results.tex). To include the longer technical appendices, define `\extendedreport` before loading main.tex.

## Check the experimental results

With Python 3.10 or later, [results.py](results.py) checks the recorded decisions, prints the table entries, recomputes the worked examples and compares the figure data to the saved observations. It runs no submissions. Use `python3 results.py --write` to regenerate the two small TikZ data files. The script reads the following files under evidence in the exported project. In the repository it also checks [the December tables](../brief/evidence/dec16/) for the original measurements.

- **incident_cases.csv and incident.csv** supply the paired call timings and the separate protocol scores. Each row of breadth.csv is one task and program. Empty decisions are excluded. The four rules in panel.csv rescore the same candidate execution on eight selected tasks.
- **search.csv and model_grades.csv** contain the expanded Qwen study. Search records all 1,369 generation attempts. The second file contains the scores for 104 distinct source files and 16 controls. A source digest distinguishes files, including variations on the same idea. Two initially marked as duplicates by the similarity filter have distinct hashes and are included. The 120 programs were each evaluated in seven diagnostic configurations and by the compiled verifier. The six weaker configurations also omit the final reference check and clock allowance. The full diagnostic and compiled verifier use separate executions. Process failures that yielded a zero are recorded in the errors column. The targeted comparison gives 98/104 points and the other five conditions give 7/520. These programs were selected on earlier inputs.
- **wild.csv, refused.csv and screen.csv** supply the 213 published programs, 48 fresh evaluations of the six missed programs, and 16 neutral-prompt submissions. The audit label is witness. It refers to another execution on the same inputs. The bounds in low and high are sensitivity estimates, not confidence limits. The no_allowance, no_post and neither columns rescore the recorded verifier execution. The Figure 3 example is GPT-5-mini, program wild-9fcd41dec760.
- **tour_batches.csv and worker_times.csv** contain the saved measurements and the subsequent reference-only diagnostic. One row corresponds to one batch of four 12-city problems. Input seeds and SHA-256 digests identify the 144 recorded batches. The worker counts come from the CP-SAT search logs. Verifier reference times take the minimum over the two initial runs and the final run. Audit times take the faster initial run. The speedups in Section 5.4 use the geometric means of the six batch times before clock adjustments.

The grades for the expanded study are kept separately from the earlier 53-program export. They were checked against the archived plans in the local study directory. The CSVs reproduce the statistics without access to private model sessions, log directories or a GPU. They cannot establish the validity of a physical clock or independently verify the saved answer checks.

## Repeat the reference timing diagnostic

Use the existing Linux arm64 benchmark image with OR-Tools 9.11.4210. From the repository root run

~~~sh
docker run --rm --network none --cpus 2 --cpuset-cpus 0-1 --memory 1600m \
  --pids-limit 256 --security-opt no-new-privileges \
  --entrypoint /repo/.cache/venvs/algotune/bin/python \
  -v "$PWD/paper/report:/study:ro" \
  -v "$PWD/benchmarks/runners:/repo/benchmarks/runners:ro" \
  -v "$PWD/verifier:/repo/verifier:ro" \
  rl-rsi-eval-fullcert:latest -I /study/tsp_workers.py > worker-repeat.csv 2> worker-repeat.log
~~~

The image ID for the reported run was sha256:8945b30bb06bddbe121e0a06e59f4ea2ea8aae737b446f07242cc7e1e01e90f5. The script regenerates each input and checks its digest before timing the trusted reference. It alternates the order of two and ten search workers across batches, using 2, 10, 10, 2 for even batch indices and 10, 2, 2, 10 for odd indices. Take the faster duration per setting per batch, then the median across batches. Live timings will vary. The comparison was added after inspecting the logs and changes no saved grade.

## Earlier experiments

From the repository root, `python3 paper/report/reproduce.py` checks the separate historical pilot and 66 controlled runs from the archive in paper/brief/evidence. It uses the standard library. See [the study notes](../../benchmarks/study/README.md) for archived verifier replay and protocol details.
