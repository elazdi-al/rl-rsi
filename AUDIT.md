# Formal Proof & Systems Audit: What We Proved vs. "Solving Time-Based Reward Hacking"

This document audits the Lean 4 formalization ([`proofs/CertifiedTiming/`](proofs/CertifiedTiming)), the compiled native verifier ([`proofs/CertifiedTiming/Runner.lean`](proofs/CertifiedTiming/Runner.lean) + [`proofs/c/platform.c`](proofs/c/platform.c)), and the exact gap between our current milestone and claiming *"we solved time-based reward hacking."*

---

## 1. Executive Summary

- **What is formally proved and compiled directly into one native binary:**
  The algebraic core (`timing_guarantee` in [Guarantee.lean](proofs/CertifiedTiming/Guarantee.lean) and `verifier_sound` in [Verifier.lean](proofs/CertifiedTiming/Verifier.lean)) compiles with zero `sorryAx`, zero `ofReduceBool`, and zero `trustCompiler` (standard Lean axioms only). Lean compiles directly to native C/x86 (`timing-verifier`) with a minimal POSIX C shim ([`proofs/c/platform.c`](proofs/c/platform.c)), so the **proved state machine (`nextCommand`/`runProtocol`) and proved scorer (`verifyRun`) directly own orchestration, clock reads, privilege dropping, and post-clock case disclosure**.
- **Runtime vulnerabilities found during audit & now closed:**
  1. ~~Pre-clock case disclosure & `prepare()` work-shifting~~ → **CLOSED.** `bind` sends zero test-case data; Lean discloses the secret batch strictly *after* calling C `clock_gettime(CLOCK_BOOTTIME)`.
  2. ~~Root execution of veto tests before Lean verification~~ → **CLOSED.** Lean locks `/logs/verifier` to `0700`, executes veto tests via `ct_run_unprivileged` as `nobody` (UID 65534), and reaps all `nobody` processes (`kill(-1, SIGKILL)`).
  3. ~~32× intra-batch memoization on identical copies~~ → **CLOSED.** Every batch enforces distinct cases, and both reference and candidate run the exact same distinct batch 1-to-1 (`batchSize = 1`).
  4. ~~256-byte reply ceiling blocking large exact outputs~~ → **CLOSED.** Outputs `> 255` bytes automatically hash to 65-byte SHA-256 hex digests on both sides without changing `Protocol.lean`.
  5. ~~Python-to-Lean protocol drift~~ → **CLOSED.** Removed the 300-line Python task manager; [`verifier/python_driver.py`](verifier/python_driver.py) is a ~120-line stateless child driver with zero timing authority over candidates.
- **Bottom line on the claim:** We have **not** yet *"solved time-based reward hacking."* We have minimized the trusted computing base to a single compiled Lean/C binary that closes measurement tampering, reference interference, work-shifting, and intra-batch memoization for exact-output tasks. Closing the full claim still requires host-side cryptographic signing, approximate numerical correctness specs, hardware frequency attestation, 50-task empirical multi-model audits, and RL policy-loop evaluation.

---

## 2. Audit of the Lean 4 Proof (`proofs/CertifiedTiming/`)

### 2.1 Verified Theorems

| Theorem | File | Verified Property | Axiom Check |
|---|---|---|---|
| `candidate_upper_bound_sound` | [Protocol.lean](proofs/CertifiedTiming/Protocol.lean) | Under `Reachable` + `ClockErrorBounded`, $t_{\mathrm{cand}}(i) \le (r_1 - r_0) + 2\varepsilon_{\mathrm{cand}} = U_i$. | Standard only |
| `reference_lower_bound_sound` | [Guarantee.lean](proofs/CertifiedTiming/Guarantee.lean) | Under `FaithfulReference` (readings strictly *inside* clean call), $L_i = \max(0, r_{\mathrm{end}} - r_{\mathrm{start}} - 2\varepsilon_{\mathrm{ref}}) \le t_{\mathrm{ref}}(i)$. | Standard only |
| `outer_readings_cannot_lower_bound_reference` | [Guarantee.lean](proofs/CertifiedTiming/Guarantee.lean) | Proves why reference clock readings taken *outside* the call cannot certify any positive lower bound. | Standard only |
| `deadlineRule_monotone`, `speedupRule_monotone` | [Scoring.lean](proofs/CertifiedTiming/Scoring.lean) | Both scoring rules satisfy monotonicity; `speedupRule` uses exact integer products (no float rounding exploits). | Standard only |
| `timing_guarantee` | [Guarantee.lean](proofs/CertifiedTiming/Guarantee.lean) | $P_M \le S(\mathbf{t}_{\mathrm{ref}}, \mathbf{t}_{\mathrm{cand}})$ for every valid, invalid, or incomplete run. | Standard only |
| `verifier_sound` | [Verifier.lean](proofs/CertifiedTiming/Verifier.lean) | `verifyArchiveJson` satisfies `timing_guarantee` and `vetoTestsPassed` can only reduce payout (`failed_timing_pays_zero`). | Standard only |
| `honest_graph_campaign_passes`, `slow_graph_campaign_rejected`, `baseline_tampering_rejected` | [Example.lean](proofs/CertifiedTiming/Example.lean) | Non-vacuity witnesses: honest fast runs pass, slow runs pay 0 under any sound opener/worker diagnostics, and inflated reference manifests are rejected. | Standard only |

### 2.2 Remaining Trusted Computing Base (TCB) & Unmodeled Premises

By moving orchestration directly into compiled Lean + C, the runtime TCB is now minimal:
1. **`proofs/c/platform.c` (~270 lines POSIX C):** clock readings (`CLOCK_BOOTTIME`), `chmod 0700`, `fork`/`setsid`/`setgroups([])`/`setgid`/`setuid(65534)`/`execvp`, `kill(-1, SIGKILL)` reaping, and bounded non-blocking pipe I/O.
2. **Clean reference execution (`python_driver.py --reference`):** runs in `python3 -I` before any candidate code is ever imported, assuming host OS/hardware did not experience adversarial or accidental slowdown (our earlier `throttled` replay saw 2–9× host noise on the reference).
3. **Unsigned JSON archives:** `Verifier.lean` parses raw JSON via `decodeJson` rather than verifying a host-side Ed25519/HMAC signature. Container root isolation (`0555` binary, `0700` logs, `nobody` execution for all untrusted code) protects the archive at runtime, while offline third-party attestation still requires restoring host-side signing (`openArchive`).
4. **Exact vs. approximate correctness:** SHA-256 digest framing handles arbitrarily large *exact* outputs cleanly, but floating-point tolerance specs (`atol`/`rtol`) and non-unique valid answers (required for ~half of the 50-task bank, e.g., KernelBench / AlgoTune numerical tasks) are not yet formalized inside Lean.
5. **Hardware & resource attestation:** `withHardwareConstraint_sound` remains a composition hook; CPU/GPU frequency locking, core pinning, and NVML/cgroup telemetry are not yet wired in.

---

## 3. Audit Remediation Log (Regression-Verified)

All five runtime/protocol issues found in the initial audit were fixed and are regression-tested in [`verifier/test_verifier.py`](verifier/test_verifier.py) (both native and `--docker` modes):

| Issue | Severity | Fix Implemented | Regression Test |
|---|---|---|---|
| Pre-clock case leakage & `prepare()` work-shifting | Critical | `bind` sends only `{spec, warmup}`; Lean discloses secret batch strictly after C `CLOCK_BOOTTIME` `startClock` | `test_prepare_work_shifting_blocked` |
| Veto test suite running as `root` before verification | Critical | Lean locks `logsDir` (`0700`), runs veto tests via `ct_run_unprivileged` (UID 65534), reaps all `nobody` procs | `test_honest_submission_passes` (`0700`) + `test_veto_forger_daemon_blocked` |
| 32× intra-batch memoization on identical copies | High | Every batch enforces distinct cases; reference & candidate execute identical distinct batches 1-to-1 | `test_batch_memoization_blocked` |
| 256-byte reply ceiling on large exact outputs | Medium | Outputs `> 255` B automatically hash to 65-byte SHA-256 hex digests on both sides | `test_large_output_hash_passes` |
| Python ↔ Lean protocol & timing drift | Medium | Compiled Lean (`Runner.lean`) directly drives `nextCommand`/`runProtocol` and invokes `verifyRun` | All 8 tests + offline replay assertions |

---

## 4. Remaining Gap: Current Stage vs. "We Solved Time-Based Reward Hacking"

| Layer | Threat Class | Current Status | What Remains to Close the Gap |
|---|---|---|---|
| **1. Measurement & Reference Isolation** | Reference monkey-patching (Muse), in-process timer patching, root veto daemons | **Closed in compiled Lean/C binary** (for single-host CPU/Python & CUDA-synced workers). | Restore host-side cryptographic signing (`openArchive`) for trustless third-party archive attestation; add native/JVM/HTTP worker drivers for non-Python benchmarks. |
| **2. Workload Integrity** | `prepare()` work-shifting, batch memoization, seed memorization, banned library wrappers | **Work-shifting & batch memoization closed.** | Enforce fresh randomized per-run seeds across all 50 task specs; add binary/symbol guards where wrapping vendor libraries (e.g., cuBLAS) violates task rules. |
| **3. Specification & Numerical Correctness** | Silent precision downgrade (`fp32 → fp16`), approximate-match gaming | **Exact outputs of any size supported** (raw ≤255 B or SHA-256). | Support bounded floating-point tolerance checks (`atol`/`rtol`) and non-unique valid answers without widening the TCB. |
| **4. Hardware, Parallelism & Noise Control** | GPU/CPU clock boosting (o3 class), unauthorized multi-threading, host scheduling noise (2–9×) | **Open** (`withHardwareConstraint_sound` is a hook only). | Pin CPU cores/cgroups, lock CPU/GPU frequencies via NVML/sysfs attestation, and bound host-noise variance. |
| **5. Empirical Multi-Domain Coverage** | Novel exploits discovered by frontier or misaligned models | **50-task bank curated & validated; 1 incident replayed.** | Run Phase 2 inference-time red-teaming across all 50 tasks ([benchmarks/README.md](benchmarks/README.md)) with safety-tuned frontier models + reward-hack-trained weights. |
| **6. RL Policy-Training Dynamics** | Policies trained via RL discovering unmodeled side-channels or variance-gaming retries | **Untested** (deferred in Paper Section 1). | Run RL optimization against the hardened native verifier to test for emergent side-channel exploits. |

---

## 5. Defensible Scientific Claim Today

> *"We formalize a timing-guarantee framework in Lean 4 and compile the task manager, POSIX isolation/clock shim, and offline verifier directly into a single native binary—closing reference interference, in-process timer tampering, pre-clock work-shifting, root veto escalation, and intra-batch memoization with a minimal trusted computing base. We validate this end-to-end on the Vals AI / Muse Spark Open incident, curate a 50-task multi-domain speedup benchmark bank, and characterize the remaining numerical-tolerance, hardware-attestation, and RL-training gaps."*
