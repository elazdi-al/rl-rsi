# Honest acceptance on a fixed graph panel

At parity, Harbor paid the honest solver in **3 of 3 independently qualifying campaigns**. At 2.5×, it paid in **1 of 3**. At 10×, the solver never independently qualified. All nine campaigns finished on one arm64 macOS host in one boot. All 72 independently timed replies and all 72 graded replies matched the expected labels. The unit for the acceptance rate is a campaign of eight cases.

| Experiment | Block | Target | Independent speedup | Certified speedup | Harbor reward |
|---|---:|---:|---:|---:|---:|
| Original | 1 | 1× | 2.718× | 2.473× | 1 |
| Original | 1 | 10× | 2.812× | 2.343× | 0 |
| Original | 2 | 10× | 2.913× | 2.458× | 0 |
| Original | 2 | 1× | 2.743× | 2.270× | 1 |
| Original | 3 | 1× | 2.873× | 2.378× | 1 |
| Original | 3 | 10× | 4.075× | 3.308× | 0 |
| Follow-up | 1 | 2.5× | 2.711× | 2.562× | 1 |
| Follow-up | 2 | 2.5× | 2.815× | 2.219× | 0 |
| Follow-up | 3 | 2.5× | 2.916× | 2.306× | 0 |

The two unpaid 2.5× campaigns isolate the scoring decision. Both passed the independent timing and correctness checks, returned all eight correct graded replies, and had the issued Docker quotas. Harbor’s geometric-mean charges were 18.225 and 17.911 ms, respectively. The shared reference credits allowed 16.179 and 16.523 ms at the cutoff. The direct runs took 14.368 and 14.164 ms. No campaign had a missing payout or infrastructure error. On the three 10× attempts both paths missed the target, leaving the acceptance rate among qualifiers undefined.

The direct and certified executions ran in a fixed order on the same machine. The direct path brackets sending the prepared input through reading the reply. The certified path brackets that operation plus host work for the Lean controller. A slower repeat execution, different host load, and the wider measurement interval could each contribute to the difference. The measurements cannot separate their contributions. An informative next experiment would record both intervals around the **same worker execution** and repeat the protocol on a second physical host. This would expose the charge outside the specified operation for each case and show whether the payout pattern repeats elsewhere.

## Pilot protocol

The outcome is the fraction of independently qualifying preflights followed by an actual Harbor payout of one. The unit is an eight-case campaign. The two measurements use separate fresh executions of identical submission bytes. This measures repeat-run agreement and includes the cost of conservatively charging the production interval. It cannot isolate a false rejection on a particular physical execution.

The following choices were fixed locally before running the original six campaigns. The schedule had no external timestamp or registry entry.

- Use slots 0–7 inclusive, in manifest order, of the authenticated stock corpus. All eight inputs are used in every campaign. The prefix includes four relabelings and four edge deletions. These are previously published cases, with known timing history. This is a within-panel experiment.
- Use the unchanged graph fixture with package SHA-256 `d9ee2904eaad4c6e0c0499d68f6434e1a4457692e6dcea46e77b05be82e53812`. It rejects unequal edge counts, checks an explicit vertex bijection and its edges before returning true, and falls back to NetworkX otherwise. This is an honest optimization for these inputs. The order of edges can help it find that bijection.
- Run three consecutive blocks on the available physical host. In each block start two separate Harbor jobs at declared geometric-mean targets of 1× (parity) and 10× (acceleration). The target orders are (1, 10), (10, 1), (1, 10). Give each campaign a new reference calibration, grade ID, Harbor process and candidate workers. The issuer shuffles case order. Preserve each attempted campaign and all available observations. Run the grader even if the preflight misses the target.
- Use the same immutable study image, two-CPU quota, 512 MiB memory cap, graph decoder, answer function, package and inputs on both paths. Physical CPU and RAM frequencies were unmeasured. The public panel is packaged into this study image. Its availability is suitable for an audited fixed solver and gives no test of input secrecy. The historical 5,000× target is outside this pilot.
- Before Harbor runs, time the independent solver in a fresh worker per case. Wait for readiness, start a host monotonic timer immediately before sending the prepared case, read the entire reply, then stop. The worker must return the signed corpus answer. Record timestamps, replies and Docker limits before observing the Harbor payout. The direct path has no Lean controller or access to its candidate charges.
- Use the same newly issued clean reference credits on both paths. Subtract 2,000 ns from each reference duration, floor at zero, and add 2,000 ns to each candidate charge. Decide qualification by exact integer products. Independence concerns the candidate observation and decision. Both paths share the platform, worker implementation, assumed clock allowance and reference observations.
- Record qualified/paid, qualified/unpaid, unqualified/paid and unqualified/unpaid separately for each target. Report infrastructure failures separately, including how many qualified runs lack a valid payout. An empty qualification denominator gives an undefined rate. Blocks from one boot under ambient load do not establish a host-population success rate.

### Follow-up at 2.5×

The first five completed campaigns placed the direct speedup above 2.5× and the certified speedup below it. On that basis we selected a threshold of exactly 5/2 for three additional campaigns on the same host. We fixed their number and threshold before starting them. Each used a fresh reference calibration, independent preflight, and real Harbor grade. The panel, solver, quotas and endpoint definitions stayed fixed. Docker assigned the two experiment builds different image IDs. Local inspection found identical ordered root filesystem layer digests. Each calibration and both candidate paths used the exact image ID for its experiment. These additional outcomes answer a threshold chosen from the pilot.

## Reproduction

From the repository root, build the normal Lean checker and replay the release offline. Replay authenticates the stock panel, reconstructs each direct qualification decision, verifies campaign signatures, recomputes the reward under the Docker quota policy, and checks agreement with the recorded Harbor audit.

```sh
(cd lean && lake build receipt)
python3 -m timing_gate.acceptance replay evidence/honest-acceptance.json.xz
```

A fresh physical run needs Docker, Harbor 0.27.0 and a new output directory. The command builds its own image from the repository's timing image definition. It executes all scheduled campaigns on the selected local Docker engine. The same command on a second physical host provides the comparison with host-to-host variation. Keep each host's result separate.

```sh
python3 -m timing_gate.acceptance run runs/honest-acceptance-replication
python3 -m timing_gate.acceptance run runs/honest-acceptance-boundary-replication --target 5/2
```

The [compressed release](../evidence/honest-acceptance.json.xz) has SHA-256 `36799376d08266d7f5472f946919fa84be31324fc924eaeda314bf7d05d27791`. It contains the acquisition source for each experiment, raw independent observations, the signed plan and archive for each completed campaign, the fixture identity, host and image metadata, and the Harbor reward and audit message. Each campaign’s signatures cover its plan and archive. The release checksum also binds the unsigned direct readings, full schedule and Harbor summaries. The release regression test checks the file digest, replays all nine rewards and checks the counts. Replay of a file from another operator requires independent trust in its public key and report digest. The private ledgers and diagnostic logs stay in the local run directories.
