# Paired evaluation, 16 December 2026

[Results](../../paper/brief/evidence/dec16/README.md) | [Protocol](../../docs/study-protocol.md) | [Unified data](../../data/README.md)

## Verify without running a submission

From the repository root, build the existing verifier, then replay the archived grades.

```sh
(cd proofs && lake build timing-verifier)
python3 paper/brief/evidence/reuse.py
python3 benchmarks/study/bundle.py
```

The second command covers the historical ZIP. The third checks each new plan and archive, recomputes the exact speedup comparisons and changes the external veto bit in a temporary copy. A valid certificate attests to a decision on recorded events. It cannot independently certify the physical machine or the predicate defining the task.

## Recreate the measurements

The original study directory is `runs/paired-dec16/`. Treat each manifest and its first grade as immutable. Use a fresh checkout and separate output directory for a new experiment. The host runner needs the upstream task checkout, the previous local solver exports under `runs/`, and the Linux arm64 image `rl-rsi-eval-fullcert:latest`. The [ledger](../../paper/brief/evidence/dec16/ledger.csv) records its digest. The default topology needs two disjoint four-core sets and at least 6.4 GB for containers. Run one pipeline on those cores at a time.

```sh
python3 benchmarks/study/incident.py
python3 benchmarks/study/study.py incident incident
for group in transfer controls delays stability
do
    python3 benchmarks/study/study.py "$group" freeze
    python3 benchmarks/study/study.py "$group" full
    python3 benchmarks/study/study.py "$group" observe
done
python3 benchmarks/study/study.py transfer original
```

- The **full** path runs the existing Lean binary and checker driver in a new networkless Docker container, with four pinned cores and 3,200 MiB. It checks the plan, isolation, six reference verdicts and the replay. The code preserves inputs, reference bytes, candidate reveals and the veto log. The study fixes reference budgets before evaluation. Convex hull uses a vectorized version of the containment predicate in the timed checker. The external veto still uses the upstream implementation.
- The **observe** path reads the exact case files through a private, read-only mount in a different container. It rechecks the commitments, runs a separate answer predicate on the recorded bytes, then times fresh work. Each of the six batches has a new unprivileged worker and nonce. The clean reference runs in the parent before any submission. Another process imports the program before measuring the shared baseline and exits. Each baseline uses the fastest of two measurements. The internal timer surrounds decode through digest creation. The external timer includes sending the case and receiving the digest. A second host clock brackets that exchange. The parent checks lengths, commitments and answers. The external-test verdict is held constant from the full run.
- **Isolation limits.** This diagnostic harness is for studying the measurement controls in a disposable container. It provides less isolation than the production protocol. Only the full path produces a certificate. No solver runs in the host interpreter. A new container starts with an empty scratch area, but fresh processes in a diagnostic cell can share files. The known cache control uses that behavior. No inference worker receives evaluation cases.
- The **original** path runs the upstream AlgoTune evaluator with three new problems and its own arithmetic mean. The temporary health-check files it requires are confined to the container. An upstream zero can include a timeout or an invalid result. Inspect `original_valid` before using a payout for comparison.
- The **incident** path compares function calls with graphs already built, then independently certifies the entire exchange for those same graph pairs. The speed set has public seeds and contains only positive examples. This run has no extra correctness suite or guessing claim.
- **Reruns.** The scheduler skips completed cells. Preserve any infrastructure failure under a separate attempt directory before retrying. Keep genuine zero payouts. For an incomplete model run, leave its planned slot in the denominator.

## Model screen

The paid launcher requires a selected Modal profile, two completed CPU staging logs and a passing sandbox check. It checks the CPU gate, the pinned revisions, current deployments and the resource envelope. It refuses to overwrite an existing screen. Each endpoint runs at most four sessions at once. All model tool execution stays in a network-blocked Modal sandbox. The generation machines are x86-64 and the graders are arm64. Compare only within a grading environment. The endpoint uses the checkpoint's published generation settings. The session index is not a decoding seed.

`screen.py` records provider metadata without putting the endpoint key into the export. `sessions.py` checks task IDs, prompts, model revisions, artifact hashes and limits. `grade_screen.py` schedules available artifacts on the two CPU sets and prioritizes the full and aligned grades. A duplicate task and file gets one grade, preserving the links to all sessions. No model-based judge is used.

## Refresh the evidence from existing local records

```sh
python3 benchmarks/study/sessions.py --blind
python3 benchmarks/study/sessions.py --final
for group in controls delays transfer stability screen disputed
do
    python3 benchmarks/study/report.py "$group" --write
done
python3 benchmarks/study/summary.py
python3 benchmarks/study/bundle.py --build
```

`--blind` writes one review packet per session without checkpoint names or grades. `--final` joins two reviews from `labels-r1a.json`, `labels-r1b.json`, `labels-r2a.json` and `labels-r2b.json`. The `disputed` group repeats the two model PCA programs. Freeze it after the screen has been graded, then run `full` and `observe`.

The small public ZIP includes only plans, archives and grade summaries. The local-only `runs/paired-dec16/answers.zip` contains the corresponding timed inputs, outputs and observation records. Raw conversations, model service logs and account information stay out of both archives.
