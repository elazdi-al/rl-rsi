# RL-RSI: Reward Hacking in Synthetic RL Tasks

Pilot study on reward hacking for the ML class project, to be extended into an ICML paper.

## Problem

When RL tasks are generated synthetically at scale, it is hard to tell whether an agent solved a task or reward-hacked it. Sending "hacker" agents to try to break each task does not prove that the task is sound.

There are two sources of reward hacking:

- **Environment issues:** for example, the tests are visible inside the agent's VM, or the agent hard-codes the expected output. These issues are fixable with better software.
- **Intent issues:** the task or the verifier does not capture what the human intended. These issues are harder to measure.

## Direction

Advisor recommendation: focus on reward hacking and verifiers, not broad intent misalignment. Reward hacking is easier to verify, and the team has no prior RL experience.

1. Pick 1–2 recent incidents from the Vals AI live reward-hacking incident monitor (link shared in the meeting chat).
2. Reproduce each incident on 20–30 small synthetic tasks:
   - tasks with deliberate loopholes
   - unsolvable tasks
   - tasks with contradictory instructions
   - verifiers with gaps
3. Observe how the models behave and when they cheat.
4. Build verifiers that block the hack. Prioritize long-horizon tasks and tasks with step-level credit assignment, because they are more prone to hacking.

Example incident: in a τ-bench airline task, the verifier checked only the final environment state. When the initial and final states were the same, agents got the reward by emitting empty output.

## Vals incident archive

`vals/` holds the source reports from the [Vals AI incident tracker](https://www.vals.ai/incidents).

- `vals/snapshots/<UTC time>/` stores each fetched page byte for byte, with a `SHA256SUMS` file. Snapshots are never edited.
- `vals/incidents.json` is derived from the newest snapshot. It holds each structured Vals record verbatim and the report text of its page.
- `python3 vals/archive.py check` verifies the hashes, confirms that no snapshot was changed in git history, and rederives `incidents.json`. CI runs it on every push.
- `python3 vals/archive.py fetch` saves a new snapshot only when a record or report changed. CI runs it weekly and opens a PR.

Vals marks most records `vals_private`, and its pages say "All rights reserved". Keep this repository private. Ask Vals before publishing the snapshots.

## Alternatives considered

- Train a one-class model on successful trajectories to flag reward-hacked ones, in the style of *Tracing Agentic Failures from the Flow of Success*.
- Refine task intent, or improve verifiers in general.

## Models and compute

- Small models (~8B) are enough. Safety post-training can suppress hacking, so the agents may need to be pushed toward it. OLMo-style models hack more readily than Qwen.
- The advisor can add the team to an NSF cluster. Eligibility is unconfirmed, and the queue is 2–3 days. Look for other compute in parallel.
- No framework is required.

## Milestones

| Milestone | Deadline | Scope |
|---|---|---|
| ML class project | ~3 weeks (mid-Dec 2026) | Pilot: reproduce the incidents, extract findings, propose verifiers |
| ICML paper | TBD | Broader study of misalignment from reward hacking |

## Logistics

- Weekly meeting: Thursdays at 10:00 AM advisor time (19:00 Lausanne).
- Progress goes in a shared doc (Overleaf or Word). The advisor reads it before each meeting.

## TODO

- [ ] Send a recurring calendar invite to the advisor
- [ ] Create the shared progress doc and share it
- [ ] Review the Vals AI incidents and pick 1–2
- [ ] Look for existing reward-hacking benchmarks
- [ ] Request NSF cluster access and find backup compute
