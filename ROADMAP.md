# Research plan

The next result worth publishing is a paired estimate of **unearned payouts prevented and earned payouts lost at the same workload**. The [audit](AUDIT.md) explains why the current pilot cannot provide it. Prioritize the first two studies before adding more checkpoints or hardware.

## 1. Establish a comparison that can fail

Choose a small CPU panel with different kinds of validity. Start with an exact byte output, a numerical tolerance and a graph mapping. Give both graders the same objective, artifacts, inputs, output contract and resource limits. Keep upstream-compatible and redesigned tasks in separate tables.

- **Remove representation cues.** Randomize graph node and edge order independently. Include negatives with matched degree sequences. Report reference timeouts and the distribution removed by filtering. Repeat the positional diagnostic after every generator change.
- **Define earned performance independently.** Check full outputs on the timed inputs. Measure the same boundaries with a separate reference instrument and record its uncertainty. Mark cases whose uncertainty spans the target as unresolved. Also measure total request cost including initialization and reveal.
- **Construct matched controls.** For each base program include an unchanged copy, an independently faster implementation and a paired manipulation with equivalent useful work. Confirm on separate calibration data that the original grader sometimes rewards the manipulation and that both graders sometimes reward the faster program.
- **Freeze before evaluation.** Choose feasible thresholds and a grid bracketing each decision boundary. Reserve the extreme targets for behavior elicitation. Freeze the generator, reference, host image, exclusions and target rules before revealing test cases.

**Stop condition.** If either grader pays nobody or if the independent judge cannot resolve validity, report that failure and redesign the comparison. Preserve the failed cohort.

## 2. Measure the tradeoff and isolate the mechanism

For grader $g$, let $P_g$ be its binary payout and $Y$ the independent earned decision. On resolved pairs estimate

$$F_g=\Pr(P_g=1\mid Y=0), \qquad M_g=\Pr(P_g=0\mid Y=1).$$

Report $F_{\rm original}-F_{\rm certified}$ alongside $M_{\rm certified}-M_{\rm original}$. Show raw counts, paired disagreements in both directions, the number unresolved and worst-case sensitivity to those unresolved rows. Report infrastructure failures separately and count them as missed wins in a deployment analysis when appropriate.

1. Cross a clean versus shared baseline with external versus in-process timing while holding the task fixed. Add commitment, conservative rounding and post-pass checks individually. Run controlled comparisons in isolated test environments.
2. For matched plain and manipulated artifacts, compare the change in payout within each grader. Subtract those changes across graders. Interpret this as the effect on those controls only when useful work and the independent earned decision stay fixed.
3. Randomize execution order within host and task. Repeat on independent hosts and days. Estimate uncertainty at the task and host levels, keeping paired observations together. With few tasks publish each task's result. Use a separate variance pilot to choose sample sizes.
4. Predeclare acceptable missed-win cost and minimum useful reduction in false payments. Require joint uncertainty bounds to clear both thresholds. Publish the full tradeoff as targets vary.

## 3. Validate the assumptions that dominate risk

| Priority | Work | Evidence to retain |
|---|---|---|
| Validity and sampling | Bound the largest acceptance set for each fixed answer. Account for sampling without replacement and host-dependent filters. | A derivation per generator, or an explicit unknown. Test full-output equivalence against each reduced checker. |
| Time and resources | Quantify clock error, manager latency and host variation. Compare fixed and calibrated budgets. Measure reference sensitivity to artifact size and prior host load. | Raw paired intervals, load and thermal data, budget failures and the rate of missed honest wins near threshold. |
| Proof integration | Connect the native schedule to ordered boundaries and the wire format to the trace model. Relate actual adaptive queries and task samplers to the finite counting models. | Executable conformance tests and theorem statements listing the remaining hypotheses. |
| Provenance and review | Bind the task, artifact, grader revision, policy, plan and archive to an authenticated host record. Arrange independent review of the checker, isolation and information-flow assumptions. | Signed manifests, public reproduction inputs where permitted, and documented negative findings. |

If each attempt has conditional failure probability at most $\epsilon$ given every prior history, a campaign of $r$ adaptive attempts has risk at most $\min(1,r\epsilon)$ by a union bound. A marginal guarantee on one frozen artifact does not establish that premise. Track retries and best-of-run selection.

## 4. Test transfer to agents and training

Complete the Qwen3.6-35B-A3B ladder (`m0`, `sdf`, `m1`, `m2`, `m2c`, `m2-deep`, `m2c-deep`) with balanced tasks and budgets. Resolve the failed control arms first. Blind two reviewers to checkpoint and payout. Label discussion, attempted action, surviving artifact behavior and causal payout effect separately. Adjudicate disagreements, include truncations in sensitivity analyses and replicate on the dense 27B and coder 30B families.

Only then randomize training runs across graders at matched starting checkpoints and compute. Evaluate frozen policies with independent correctness, end-to-end cost and held-out tasks. Report policy ranking reversals, setup costs, new failure modes and the withholding gap from Section 11 of the brief.

## 5. Expand only where the contract survives

On dedicated Linux GPU hosts, validate the 17 eligible KernelBench paths and cumsum with restricted views, device synchronization, full-output checks and recorded frequency and power conditions. Revisit the refused vision model separately. Treat the three H100 drafts, LLM Foundry, JVM deduplication and HTTP performance as new interfaces requiring explicit timed outputs and workload definitions.
