# Timing-Based Reward Hacking in Code Optimization

[Read the report](main.pdf). Run the following command from this directory with a TeX Live installation.

~~~sh
latexmk -pdf -halt-on-error -interaction=nonstopmode main.tex
~~~

The first four section files each cover one two-column page. The ethics section and references share page 5. Appendix A describes AI usage. The agent evaluation data and analysis scripts are in [the evidence directory](../brief/evidence/). The report uses its own copy of the workflow figure and supplementary text.

After editing, check that page 4 ends with the conclusion, page 5 contains ethics and references, and the first appendix starts on page 6. The technical appendices have cross-references, so check the LaTeX log when removing one.

Sections 3 through 5 are a writing outline. Appendix C retains the detailed tables and grading-time figure.

## Reproduce the reported statistics

From the repository root with Python 3.10 or newer, run

~~~sh
python3 paper/report/reproduce.py
~~~

Keep rl-rsi-cleaned-runs.zip at the repository root and the tracked CSVs and scripts under paper/brief/evidence. No installation, network access or candidate execution is required. The script checks the 66 archive hashes and labels, recalculates intervals and timing summaries, prints the agent evaluation and ablation results, and compares regenerated plot data with figures/grading.dat in a temporary directory. To update that figure data intentionally, run python3 analysis.py from paper/report.

For certificate replay see Appendix C. The statistics script reads saved decisions. It does not independently verify the recorded checker verdicts, replicate live runs or infer the qualitative categories of the 15 final submissions.
