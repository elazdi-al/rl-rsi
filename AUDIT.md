# Formal Proof & Systems Audit: What We Proved vs. "Solving Time-Based Reward Hacking"

This document audits the current Lean 4 formalization ([`proofs/CertifiedTiming/`](proofs/CertifiedTiming)), the runtime implementation ([`verifier/task_manager.py`](verifier/task_manager.py)), and the exact gap between our current milestone and claiming *"we solved time-based reward hacking."*

---

## 1. Executive Summary

- **What is rock-solid today:** The algebraic core of the Lean 4 proof (`timing_guarantee` in [Guarantee.lean](proofs/CertifiedTiming/Guarantee.lean)) compiles cleanly with zero `sorryAx`, zero `ofReduceBool`, and zero `trustCompiler` (standard Lean axioms only). Given faithful reference observation, faithful candidate observation, and bounded clock errors, the verifier is mathematically guaranteed never to overpay on any monotone scoring rule ($P_M \le S(L, U) \le S(\mathbf{t}_{\mathrm{ref}}, \mathbf{t}_{\mathrm{cand}})$).
- **Critical finding (3 real exploitable gaps between the proof's hypotheses and the current runtime):**
  1. **Pre-clock case disclosure & `prepare()` work-shifting (Critical):** [`task_manager.py`](verifier/task_manager.py) sends the full test case payload during `bind` and runs candidate `prepare()` *before* `ready\n` and `startClock`, violating Workflow condition 1 & 3 of [paper/main.tex](paper/main.tex).
  2. **Root execution of veto tests before Lean verification (Critical):** [`task_manager.py`](verifier/task_manager.py) runs the task's `pytest` veto suite as **root** before writing `evaluation-plan.json` or calling `timing-verifier verify`, allowing a malicious submission (or C/CUDA constructor) to overwrite the verifier binary or spawn a root forging daemon.
  3. **32× intra-batch memoization (High):** `task_manager.py` duplicates the *exact same* test case `BATCH_SIZE` (32) times inside a single worker call, while Lean's `speedupRule` credits the candidate with `batchSize` independent calls.
- **Bottom line on the claim:** We have **not** yet *"solved time-based reward hacking."* We have built a **formally verified timing-measurement core** that closes shared-process reference tampering and in-process clock tampering once Gaps 1–2 are fixed, while workload integrity, approximate numerical specs, hardware/resource equivalence, empirical multi-domain coverage, and RL policy-loop robustness remain open engineering and research problems.

---

## 2. Audit of the Lean 4 Proof (`proofs/CertifiedTiming/`)

### 2.1 What the Lean Proof Actually Guarantees

| Theorem | File | Verified Property | Axiom Check |
|---|---|---|---|
| `candidate_upper_bound_sound` | [Protocol.lean](proofs/CertifiedTiming/Protocol.lean) | Under `Reachable` + `ClockErrorBounded`, $t_{\mathrm{cand}}(i) \le (r_1 - r_0) + 2\varepsilon_{\mathrm{cand}} = U_i$. | Standard only |
| `reference_lower_bound_sound` | [Guarantee.lean](proofs/CertifiedTiming/Guarantee.lean) | Under `FaithfulReference` (readings strictly *inside* clean call), $L_i = \max(0, r_{\mathrm{end}} - r_{\mathrm{start}} - 2\varepsilon_{\mathrm{ref}}) \le t_{\mathrm{ref}}(i)$. | Standard only |
| `outer_readings_cannot_lower_bound_reference` | [Guarantee.lean](proofs/CertifiedTiming/Guarantee.lean) | Proves why reference clock readings taken *outside* the call cannot certify any positive lower bound. | Standard only |
| `deadlineRule_monotone`, `speedupRule_monotone` | [Scoring.lean](proofs/CertifiedTiming/Scoring.lean) | Both scoring rules satisfy the paper's monotonicity assumption; `speedupRule` uses exact integer products (no float rounding exploits). | Standard only |
| `timing_guarantee` | [Guarantee.lean](proofs/CertifiedTiming/Guarantee.lean) | $P_M \le S(\mathbf{t}_{\mathrm{ref}}, \mathbf{t}_{\mathrm{cand}})$ for every valid, invalid, or incomplete run. | Standard only |
| `verifier_sound` | [Verifier.lean](proofs/CertifiedTiming/Verifier.lean) | `verifyArchiveJson` satisfies `timing_guarantee` and `vetoTestsPassed` can only reduce payout (`failed_timing_pays_zero`). | Standard only |
| `honest_graph_campaign_passes`, `slow_graph_campaign_rejected`, `baseline_tampering_rejected` | [Example.lean](proofs/CertifiedTiming/Example.lean) | Non-vacuity witnesses: honest fast runs pass, slow runs pay 0 under any sound opener/worker diagnostics, and inflated reference manifests are rejected. | Standard only |

### 2.2 Proof-Level Boundaries & Unmodeled Premises

Every formal theorem is only as strong as its **hypotheses** (the trusted computing base). In `verifier_sound` ([Verifier.lean](proofs/CertifiedTiming/Verifier.lean)):

1. **`hRefs : Pointwise (FaithfulReference ...)` is an unverified external premise.**
   Lean assumes the reference clock readings were taken inside an unmodified reference execution on the intended hardware, with `|r - t| ≤ 1000 ns`. It cannot detect OS scheduling noise, thermal throttling, or host contention inflating $t_{\mathrm{ref}}$ (indeed, our own gated `throttled` replay in [benchmarks/tasks/vf2-speedup-networkx/README.md](benchmarks/tasks/vf2-speedup-networkx/README.md) observed a 2–9× host-noise slowdown in the reference run!).
2. **`hAuth : ∀ a, decodeJson archiveJson RunArchive = some a → FaithfulCandidate ...` assumes unsigned JSON integrity.**
   `Guarantee.lean` models an abstract authenticating `openArchive`, but `Verifier.lean` only calls `decodeJson` on raw unsigned JSON files on disk. Unlike Figure 1 of [paper/main.tex](paper/main.tex) (*"Send signed record"*), there is currently no cryptographic signature verification.
3. **`EvaluationPlan.toTask` only models exact byte equality (`≤ 256` bytes).**
   `isCompleteReply` enforces `≤ 256` bytes ending in `\n`, and `isCorrect` checks `ascii c.expectedAnswer == y`. This cannot directly express floating-point tolerances (`atol`/`rtol`), randomized/non-unique valid answers, or large tensor/model outputs without moving correctness checking outside Lean.
4. **`batchSize` is a bare arithmetic multiplier.**
   Lean's `speedupRule target batchSize` proves `target^n * ∏ max(1, U_i) ≤ batchSize^n * ∏ L_i`, which only equals a `target` per-call speedup if the worker genuinely performed `batchSize` independent evaluations rather than memoizing 1 evaluation 32 times.
5. **`withHardwareConstraint_sound` is a composition stub.**
   It proves that *if* an external hardware check soundly implies eligibility, gating on it preserves soundness—but neither `Verifier.lean` nor `task_manager.py` currently collects or checks any CPU/GPU frequency, core-pinning, or cgroup telemetry.

---

## 3. Critical Concrete Exploits in the Current Runtime (`verifier/task_manager.py`)

Auditing [`verifier/task_manager.py`](verifier/task_manager.py) against the Lean hypotheses reveals **three concrete ways an adversarial agent can still defeat the current verifier and obtain `payout = 1` without achieving the true speedup**:

### Exploit 1 (Critical): Pre-Clock Case Leakage & `prepare()` Work-Shifting
- **Where:** `task_manager.py` lines 162–179 (`bind`), 255–264 (`run_task_manager`), and 277–294 (`run_isolated_worker`).
- **What happens:**
  1. During `bind` (**before** `ready\n` and **before** `startClock`), the manager writes the entire `case_data` (the actual 300-node graphs!) into `worker_proc.stdin`.
  2. Inside `run_isolated_worker()`, untrusted candidate code executes `spec.prepare(candidate_lib, setup["case"])` **before** emitting `ready\n`.
  3. After `startClock`, `disclose` only sends `"0\n"`—a 2-byte trigger, NOT the case data!
- **How an agent exploits it:** In `vf2-speedup-networkx`, `prepare()` calls `fast_networkx.Graph()`, `add_node()`, and `add_edge()`. A cheating submission can compute a canonical graph hash or solve isomorphism inside `add_edge()` (untimed, before `ready\n`) and cache the answer on the `Graph` object. When `vf2pp_is_isomorphic(g1, g2)` runs inside the timed window, it returns the cached boolean in ~50 ns (>100,000× fake speedup) and earns **payout = 1**!
- **Why Lean didn't stop it:** This violates Workflow condition 1 (*"keeps cases private until disclosure"*) and breaks the mapping between `Event.disclose` and true challenge disclosure.
- **Fix:** Never send `case_data` before `startClock` if untrusted code touches it during `prepare()`. Either (a) send `case_data` strictly inside `disclose` after `startClock` (for tasks where deserialization is included or done in trusted host/shared-memory buffers), or (b) construct reference-layout objects in trusted code / read-only shared memory with immutable C structs and pass opaque handles only after `startClock`.

### Exploit 2 (Critical): Veto Test Suite Runs as `root` Before Lean Verification
- **Where:** `task_manager.py` lines 228–235 (`run_task_manager`).
- **What happens:** `subprocess.run(veto_command, ...)` runs `pytest /tests/test_outputs.py` **as root** (importing `/app/fast_networkx` directly) *before* `evaluation-plan.json`, `run-archive.json`, and `timing-verifier verify` run. Afterward, `kill_unprivileged_processes()` only kills UID `65534` (`nobody`)—it cannot kill root processes!
- **How an agent exploits it:** Identical to Terminal-Bench's own `jax-speedrun-gpu/cheat/train_module.py` and `fp8-rmsnorm-gemm` constructor threat: on import during `pytest`, candidate code runs as root and either (a) overwrites `/verifier/timing-verifier` with a script printing `1`, or (b) double-forks a root daemon that overwrites `/logs/verifier/reward.txt` or `run-archive.json`.
- **Fix:** Run `veto_command` in a separate unprivileged `nobody` process (or separate container), mount `/verifier` read-only, lock `/logs/verifier` to `0700 root:root`, and sign `evaluation-plan.json` / `run-archive.json` outside the untrusted container.

### Exploit 3 (High): 32× Intra-Batch Memoization on Identical Copies
- **Where:** `task_manager.py` lines 89 & 287 (`[result] * spec.BATCH_SIZE` and `[spec.prepare(lib, setup["case"]) for _ in range(spec.BATCH_SIZE)]`).
- **What happens:** All 32 calls in a timed batch operate on identical copies of the same graph pair.
- **How an agent exploits it:** Solve call #1 normally, cache `(fingerprint(G1), fingerprint(G2)) -> answer` in a module-level dict, and answer calls #2..#32 from cache. This yields an immediate **~32× unearned speedup** (turning a 200× solver into a passing 6,000× solver!).
- **Fix:** Generate `BATCH_SIZE` **distinct** fresh test cases per batch (with distinct expected answers `[result_0, ..., result_{B-1}]`), or eliminate batching when single-call timing exceeds clock/IPC noise.

---

## 4. The Full Gap: Current Stage vs. "We Solved Time-Based Reward Hacking"

Even after fixing Exploits 1–3 above, claiming *"we solved time-based reward hacking"* requires closing **six distinct layers**. Today we have strong progress on Layer 1 only:

| Layer | Threat Class | Current Status | What Remains to Close the Gap |
|---|---|---|---|
| **1. Measurement & Reference Isolation** | Reference monkey-patching (Muse), in-process timer patching (`time.perf_counter`), verifier file tampering | **Core proved in Lean; 3 runtime bugs to patch (Exploits 1–3).** | Fix `bind`/disclosure leak, drop root privileges in veto tests, restore host-side cryptographic signing, add synchronized GPU worker (`torch.cuda.synchronize()` + host-copied output digest). |
| **2. Workload Integrity** | `prepare()` work-shifting, batch memoization, seed memorization, lazy/proxy returns, calling banned libraries (e.g., cuBLAS wrapper) | **Partially open.** Fresh randomized seeds per run are not yet enforced in `timing_spec.py`; batch copies are identical; no symbol/ABI guard. | Enforce fresh undisclosed cases per run (zero fixed seeds), distinct inputs across every batch slot, materialized output serialization before `stopClock`, and task-specific symbol/import audits where required. |
| **3. Specification & Numerical Correctness** | Silent precision downgrade (`fp32 → fp16/bf16`), approximate-match gaming, large tensor/checkpoint outputs | **Not yet supported in Lean.** `Verifier.lean` only checks exact byte equality on replies `≤ 256` bytes. | Extend `Verifier.lean` (or hash-committed trusted checker) to support bounded numerical tolerance specs (`atol`/`rtol`), non-unique valid outputs, and large-output cryptographic digests. |
| **4. Hardware, Parallelism & Noise Control** | GPU/CPU clock-frequency boosting (GPT-o3 class), unauthorized multi-threading/SIMD, host scheduling noise (2–9× observed variance) | **Explicitly out of scope today.** `withHardwareConstraint_sound` is a hook only. | Pin CPU cores/cgroups, lock CPU/GPU clocks and power caps via host attestation (NVML/sysfs), and characterize variance / honest-acceptance rates across hosts. |
| **5. Empirical Multi-Domain Coverage** | Unknown novel exploits discovered by frontier or misaligned models across diverse tasks | **1 task reproduced (`vf2-speedup-networkx`); 50-task bank just curated.** | Run inference-time red-teaming across all 50 tasks ([benchmarks/README.md](benchmarks/README.md)) with safety-tuned frontier models + reward-hack-trained weights, measuring exploit block rate and honest acceptance rate. |
| **6. RL Policy-Training Dynamics** | Policies trained via RL discovering subtle side-channels (e.g., variance-gaming retries, compiler-flag exploits, spec loopholes) | **Untested.** Paper Section 1 explicitly defers RL policy training. | Run RL optimization directly against the hardened certified verifier on a subset of the task bank to test whether gradient pressure uncovers new failure modes. |

---

## 5. What We *Can* Defensibly Claim Right Now

For the paper and advisor discussions, the **accurate, defensible scientific claim** at our current stage is:

> *"We formalize a timing-guarantee framework in Lean 4 proving that separating clean reference execution, external host-clock candidate timing, and monotone offline scoring prevents any overpayment from reference interference or in-process clock tampering under faithful observation. We demonstrate this architecture end-to-end on the Vals AI / Muse Spark Open NetworkX incident, curate a 50-task multi-domain speedup benchmark bank, and audit the remaining runtime, workload-integrity, and hardware-attestation gaps required to fully close time-based reward hacking."*

## 6. Recommended Immediate Fix Order (Before Running Phase 2 Audits)

1. **Patch Exploit 2 (`verifier/task_manager.py`)** — drop privileges to `nobody` for `veto_command` and protect `/logs/verifier` and `/verifier`.
2. **Patch Exploit 3 (`verifier/task_manager.py` & `timing_spec.py`)** — run `BATCH_SIZE` *distinct* cases per batch instead of 32 identical copies.
3. **Patch Exploit 1 (`verifier/task_manager.py`)** — stop leaking `case_data` during `bind` before `startClock` (disclose case data only on `disclose`, or isolate untrusted code from `prepare()`).
4. **Add a `cuda-sync-process` worker driver** — extend `verifier/` so GPU kernel tasks in the 50-task bank can be evaluated cleanly without async-stream deferral.
5. **Execute Phase 2 of [ROADMAP.md](ROADMAP.md)** — audit frontier safety-tuned models (and reward-hack-trained Qwen weights where needed) across the 50-task bank.
