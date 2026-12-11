import CertifiedTiming.Protocol
import CertifiedTiming.Scoring

/-!
# The Timing Guarantee Theorem

Formalizes Section 3 of the paper (*Certifying time-based rewards*):

* **Reference lower bound (`L_i ≤ t_ref(i)`):**
  The reference region is the trusted harness run on one case: decode the input, prepare, run the
  reference, encode the output. The task manager runs it where the candidate cannot influence it and
  takes both clock readings inside the region (`FaithfulReference`). Under the interval clock model
  the certified lower bound is `L_i = max(0, ⌊(r_end - r_start - 2g) / (1 + ρ)⌋) ≤ t_ref(i)`
  (`reference_lower_bound_sound`).
* **Candidate upper bound (`U_i ≥ t_cand(i)`):**
  From `Protocol.lean`, enclosing the isolated worker's work between start and stop readings yields
  `U_i = ⌈(r₁ - r₀ + 2g) / (1 - ρ)⌉ ≥ t_cand(i)`.
* **Main Theorem (`timing_guarantee`):**
  For any monotone scoring rule `S`, under faithful reference and candidate observation and the
  interval clock model, the paid reward never exceeds the earned reward on true execution times:
  `P_M ≤ S(L, U) ≤ S(t_ref, t_cand)`.
* **Negative results:**
  Worker diagnostics cannot influence the payout (`worker_diagnostics_irrelevant`), and outer
  clock readings around a reference call cannot lower-bound its duration
  (`outer_readings_cannot_lower_bound_reference`).
-/

namespace CertifiedTiming

variable {α : Type}

/-! ## Reference Timing Records (`L_i`) -/

/-- Reference time for one test case: either a fixed published budget or two clock readings
taken inside a clean reference region together with its reply. -/
inductive ReferenceRecord
  | published (ticks : Nat)
  | measured (startReading endReading : Nat) (reply : Bytes)
  deriving DecidableEq, Repr

inductive ReferenceMode | published | measured
  deriving DecidableEq, Repr

def ReferenceMode.allows : ReferenceMode → ReferenceRecord → Bool
  | .published, .published _ | .measured, .measured .. => true
  | _, _ => false

/-- One scheduled test case in an evaluation manifest. -/
structure CaseSpec where
  nonce : Bytes
  reference : ReferenceRecord
  deriving DecidableEq, Repr

/-- Computes the certified reference lower bound `L_i` for a test case.
For a measured reference, checks `startReading ≤ endReading`, a complete reply, and its validity,
and returns `clock.lowerBound (endReading - startReading)`. -/
def CaseSpec.referenceLowerBound (T : Task) (clock : ClockModel) (c : CaseSpec) : Option Nat :=
  match c.reference with
  | .published ticks => some ticks
  | .measured startReading endReading reply =>
    if startReading ≤ endReading ∧ isCompleteReply reply ∧
        T.referenceValid (T.generateInput c.nonce) reply then
      some (clock.lowerBound (endReading - startReading))
    else none

/-! ## Evaluation Manifest, Evaluator, and Bundle -/

/-- The complete evaluation plan fixed by the task manager before grading candidate outputs. -/
structure EvaluationManifest where
  runId : Bytes
  policy : TimingPolicy
  checkerVersion : Bytes
  ruleId : Bytes
  referenceMode : ReferenceMode
  candidateArtifact : Bytes
  candidateClock : Bytes
  referenceArtifact : Bytes
  referenceClock : Bytes
  referenceClockModel : ClockModel
  cases : List CaseSpec
  deriving DecidableEq, Repr

/-- The verifier's registered task and monotone scoring rule. -/
structure Evaluator (α : Type) where
  taskId : Bytes
  checkerVersion : Bytes
  ruleId : Bytes
  referenceMode : ReferenceMode
  task : Task
  score : TimingPolicy → ScoringRule α

def EvaluationManifest.trialBindings (m : EvaluationManifest) : List TrialBinding :=
  m.cases.map fun c => ⟨c.nonce, m.candidateArtifact, m.candidateClock⟩

/-- The recorded evaluation bundle submitted to the offline verifier. -/
structure EvaluationBundle where
  manifest : EvaluationManifest
  trialLogs : List (List Event)
  deriving DecidableEq, Repr

/-- Pure offline certification entry point. Compares the bundle against the independently held
expected manifest, computes reference lower bounds `L` and candidate upper bounds `U`, and
evaluates `S(L, U)`. Rejects any mismatch or malformed record with `none`. -/
def evaluate (E : Evaluator α) (expected : EvaluationManifest) (bundle : EvaluationBundle) :
    Option α := do
  guard (bundle.manifest = expected ∧ expected.policy.taskId = E.taskId ∧
    expected.checkerVersion = E.checkerVersion ∧ expected.ruleId = E.ruleId ∧
    expected.referenceMode = E.referenceMode ∧
    expected.cases.all (fun c => E.referenceMode.allows c.reference) ∧ expected.cases ≠ [])
  let refBounds ← expected.cases.mapM (CaseSpec.referenceLowerBound E.task expected.referenceClockModel)
  let candResults ← checkAllTrials E.task expected.policy expected.trialBindings bundle.trialLogs
  pure (E.score expected.policy refBounds candResults)

/-- Paid reward `P_M`: invalid or incomplete runs receive the minimum reward `noPay` (0). -/
def payout (noPay : α) (E : Evaluator α) (expected : EvaluationManifest)
    (bundle : EvaluationBundle) : α :=
  (evaluate E expected bundle).getD noPay

private theorem evaluate_destructure {E : Evaluator α} {m : EvaluationManifest}
    {b : EvaluationBundle} {val : α} (h : evaluate E m b = some val) :
    (b.manifest = m ∧ m.policy.taskId = E.taskId ∧ m.checkerVersion = E.checkerVersion ∧
      m.ruleId = E.ruleId ∧ m.referenceMode = E.referenceMode ∧
      m.cases.all (fun c => E.referenceMode.allows c.reference) ∧ m.cases ≠ []) ∧
    ∃ refBounds candResults,
      m.cases.mapM (CaseSpec.referenceLowerBound E.task m.referenceClockModel) = some refBounds ∧
      checkAllTrials E.task m.policy m.trialBindings b.trialLogs = some candResults ∧
      E.score m.policy refBounds candResults = val := by
  unfold evaluate at h
  simp only [guard, Option.bind_eq_bind, Option.bind_eq_some_iff, Option.pure_def,
    Option.some.injEq] at h
  split at h
  · rename_i binds
    obtain ⟨_, _, bs, hb, ms, hm, hv⟩ := h
    exact ⟨binds, bs, ms, hb, hm, hv⟩
  · simp at h

/-- A certified run uses the evaluator's required reference mode on every case. -/
theorem binds_reference_mode {E : Evaluator α} {m : EvaluationManifest}
    {b : EvaluationBundle} {val : α} (h : evaluate E m b = some val) :
    m.referenceMode = E.referenceMode ∧
    ∀ c ∈ m.cases, E.referenceMode.allows c.reference = true := by
  obtain ⟨⟨_, _, _, _, hm, hs, _⟩, _⟩ := evaluate_destructure h
  exact ⟨hm, List.all_eq_true.mp hs⟩

private theorem checked_trial_nonce {T : Task} {π : TimingPolicy} {tb : TrialBinding}
    {es : List Event} {r : CandidateResult} (h : checkTrial T π tb es = some r) :
    es.head? = some (.issue tb.nonce) := by
  unfold checkTrial at h
  split at h
  · split at h
    · rename_i good
      simp [good.1]
    · cases h
  · cases h

/-- A certified run matches the expected manifest, has non-empty distinct nonces, and pairs
each trial log in order with its issued nonce. -/
theorem binds_evaluation_plan {E : Evaluator α} {m : EvaluationManifest}
    {b : EvaluationBundle} {val : α} (h : evaluate E m b = some val) :
    b.manifest = m ∧ m.cases ≠ [] ∧ (m.cases.map CaseSpec.nonce).Nodup ∧
      b.trialLogs.map List.head? = m.cases.map (fun c => some (Event.issue c.nonce)) := by
  obtain ⟨⟨hb, _, _, _, _, _, hne⟩, _, _, _, hc, _⟩ := evaluate_destructure h
  unfold checkAllTrials at hc
  split at hc
  · rename_i hnd
    have ordered {tbs : List TrialBinding} {logs : List (List Event)} {xs : List CandidateResult}
        (he : checkEachTrial E.task m.policy tbs logs = some xs) :
        logs.map List.head? = tbs.map (fun tb => some (Event.issue tb.nonce)) := by
      induction tbs generalizing logs xs with
      | nil => cases logs <;> simp_all [checkEachTrial]
      | cons tb tbs ih =>
        cases logs with
        | nil => simp [checkEachTrial] at he
        | cons es ess =>
          simp only [checkEachTrial, Option.bind_eq_bind, Option.bind_eq_some_iff,
            Option.pure_def, Option.some.injEq] at he
          obtain ⟨_, hu, _, hs, _⟩ := he
          simp [checked_trial_nonce hu, ih hs]
    exact ⟨hb, hne, by simpa [EvaluationManifest.trialBindings, List.map_map, Function.comp_def] using hnd,
      by simpa [EvaluationManifest.trialBindings, List.map_map, Function.comp_def] using ordered hc⟩
  · cases hc

/-! ## Faithfulness Hypotheses (Workflow Conditions 2 & 3) -/

/-- Faithfulness premise for the isolated candidate trials: the bundle's trial logs come from
reachable protocol executions whose candidate clock satisfies the interval model. -/
structure FaithfulCandidate (E : Evaluator α) (m : EvaluationManifest)
    (b : EvaluationBundle) (states : List ExecutionState) : Prop where
  logsMatch : b.trialLogs = states.map ExecutionState.events
  reachable : ∀ s ∈ states, Reachable E.task s
  clocksBounded :
    Pointwise (fun tb s => ClockIntervalBounded tb.clockId m.policy.clock s)
      m.trialBindings states

private theorem checked_candidates_upper_bound {E : Evaluator α} {m : EvaluationManifest}
    {b : EvaluationBundle} {states : List ExecutionState} {certified : List CandidateResult}
    (hCand : FaithfulCandidate E m b states)
    (hc : checkAllTrials E.task m.policy m.trialBindings b.trialLogs = some certified) :
    ∃ actuals, states.mapM (actualResult E.task) = some actuals ∧
      Pointwise CandidateResult.UpperBounds certified actuals := by
  rw [hCand.logsMatch] at hc
  unfold checkAllTrials at hc
  split at hc
  · exact checkEachTrial_upper_bounds hCand.reachable hc hCand.clocksBounded
  · cases hc

private theorem pointwise_le_refl (xs : List Nat) : Pointwise (· ≤ ·) xs xs := by
  induction xs with
  | nil => exact .nil
  | cons _ _ ih => exact .cons (Nat.le_refl _) ih

/-- When reference bounds are fixed by policy, the certified score never exceeds the score
at true candidate durations. -/
theorem committed_score_sound [LE α] {E : Evaluator α} {m : EvaluationManifest}
    {b : EvaluationBundle} {states : List ExecutionState} {val : α}
    (hMono : IsMonotone (E.score m.policy))
    (hCand : FaithfulCandidate E m b states)
    (hEval : evaluate E m b = some val) :
    ∃ refBounds actuals,
      m.cases.mapM (CaseSpec.referenceLowerBound E.task m.referenceClockModel) = some refBounds ∧
      states.mapM (actualResult E.task) = some actuals ∧
      val ≤ E.score m.policy refBounds actuals := by
  obtain ⟨_, refBounds, _, hRef, hCandCheck, rfl⟩ := evaluate_destructure hEval
  obtain ⟨actuals, hActual, hCov⟩ := checked_candidates_upper_bound hCand hCandCheck
  exact ⟨refBounds, actuals, hRef, hActual, hMono (pointwise_le_refl _) hCov⟩

/-- Deadline pass soundness: a certified deadline pass needs no reference clock assumption;
every reply was correct and completed within `m.policy.deadline` actual ticks. -/
theorem deadline_pass_sound {E : Evaluator Nat} {m : EvaluationManifest}
    {b : EvaluationBundle} {states : List ExecutionState}
    (hRule : E.score m.policy = deadlineRule m.policy.deadline)
    (hCand : FaithfulCandidate E m b states)
    (hPaid : evaluate E m b = some 1) :
    ∃ actuals, states.mapM (actualResult E.task) = some actuals ∧ actuals ≠ [] ∧
      actuals.all (fun r => r.correct && decide (r.duration ≤ m.policy.deadline)) := by
  have hMono : IsMonotone (E.score m.policy) := hRule ▸ deadlineRule_monotone _
  obtain ⟨_, actuals, _, hActual, hLe⟩ := committed_score_sound hMono hCand hPaid
  rw [hRule] at hLe
  simp only [deadlineRule] at hLe
  split at hLe
  · exact ⟨actuals, hActual, by assumption⟩
  · contradiction

/-- A clock reading paired with the true physical instant it was taken. -/
structure ClockSample where
  trueInstant : Nat
  reading : Nat
  deriving Repr

def ClockSample.WithinBound (s : ClockSample) (ε : Nat) : Prop :=
  s.reading ≤ s.trueInstant + ε ∧ s.trueInstant ≤ s.reading + ε

/-- A clean reference execution observed where the candidate cannot influence it. `callBegan` and
`callEnded` delimit the reference region: the trusted harness run on one case. -/
structure ReferenceExecution where
  runId : Bytes
  artifact : Bytes
  clockId : Bytes
  nonce : Bytes
  input : Bytes
  reply : Bytes
  callBegan : Nat
  firstSample : ClockSample
  lastSample : ClockSample
  callEnded : Nat
  deriving Repr

/-- Actual reference duration `t_ref(i) = τ_i(reference returns) - τ_i(reference call begins)`. -/
def ReferenceExecution.actualDuration (r : ReferenceExecution) : Nat :=
  r.callEnded - r.callBegan

/-- Faithfulness premise for the clean reference (Paper Section 3, Workflow condition 2):
both clock readings lie inside the clean reference region and the reference clock satisfies the
interval model on them. -/
structure FaithfulReference (T : Task) (m : EvaluationManifest)
    (c : CaseSpec) (r : ReferenceExecution) : Prop where
  runId : r.runId = m.runId
  artifact : r.artifact = m.referenceArtifact
  clockId : r.clockId = m.referenceClock
  nonce : r.nonce = c.nonce
  input : r.input = T.generateInput c.nonce
  recorded : c.reference = .measured r.firstSample.reading r.lastSample.reading r.reply
  readingsInsideCall :
    r.callBegan ≤ r.firstSample.trueInstant ∧
    r.firstSample.trueInstant ≤ r.lastSample.trueInstant ∧
    r.lastSample.trueInstant ≤ r.callEnded
  clockBounded : m.referenceClockModel.Holds r.firstSample.trueInstant r.firstSample.reading
    r.lastSample.trueInstant r.lastSample.reading

/-- Two samples each within `ε` of their true instant satisfy the interval model with `ρ = 0`,
`g = ε`: the per-reading reference premise is an instance of the interval one. -/
theorem ClockSample.WithinBound.interval {first last : ClockSample} {ε : Nat}
    (hFirst : first.WithinBound ε) (hLast : last.WithinBound ε) :
    (ClockModel.mk 0 ε).Holds first.trueInstant first.reading last.trueInstant last.reading :=
  ClockModel.holds_of_reading_errors hFirst hLast

/-- **Reference lower bound (Paper Section 3, Theorem):**
`L_i = max(0, ⌊(r_end - r_start - 2g) / (1 + ρ)⌋) ≤ t_ref(i)`. -/
theorem reference_lower_bound_sound {T : Task} {m : EvaluationManifest}
    {c : CaseSpec} {r : ReferenceExecution} {bound : Nat}
    (hRef : FaithfulReference T m c r)
    (hBound : c.referenceLowerBound T m.referenceClockModel = some bound) :
    T.referenceValid r.input r.reply = true ∧ bound ≤ r.actualDuration := by
  simp only [CaseSpec.referenceLowerBound, hRef.recorded] at hBound
  split at hBound
  · rename_i hgood
    cases hBound
    refine ⟨hRef.input ▸ hgood.2.2, ?_⟩
    obtain ⟨hstart, _, hend⟩ := hRef.readingsInsideCall
    have hL := ClockModel.lowerBound_sound hRef.clockBounded
    unfold ReferenceExecution.actualDuration
    omega
  · cases hBound

private theorem reference_lower_bounds_pointwise {T : Task} {m : EvaluationManifest}
    {cs : List CaseSpec} {refs : List ReferenceExecution} {bounds : List Nat}
    (hRefs : Pointwise (FaithfulReference T m) cs refs)
    (hBounds : cs.mapM (CaseSpec.referenceLowerBound T m.referenceClockModel) = some bounds) :
    Pointwise (· ≤ ·) bounds (refs.map ReferenceExecution.actualDuration) := by
  induction hRefs generalizing bounds with
  | nil => cases hBounds; exact .nil
  | cons hRef _ ih =>
    simp only [List.mapM_cons, Option.bind_eq_bind, Option.bind_eq_some_iff, Option.pure_def,
      Option.some.injEq] at hBounds
    obtain ⟨_, hv, _, ht, rfl⟩ := hBounds
    exact .cons (reference_lower_bound_sound hRef hv).2 (ih ht)

/-! ## Main Theorem: The Timing Guarantee (`P_M ≤ S(t_ref, t_cand)`) -/

/-- On a valid evaluation bundle, the certified score `S(L, U)` never exceeds the earned score
`S(t_ref, t_cand)` on actual durations. -/
theorem certified_score_le_earned [LE α] {E : Evaluator α} {m : EvaluationManifest}
    {b : EvaluationBundle} {states : List ExecutionState} {refs : List ReferenceExecution}
    {val : α} (hMono : IsMonotone (E.score m.policy))
    (hCand : FaithfulCandidate E m b states)
    (hRefs : Pointwise (FaithfulReference E.task m) m.cases refs)
    (hEval : evaluate E m b = some val) :
    ∃ actuals, states.mapM (actualResult E.task) = some actuals ∧
      val ≤ E.score m.policy (refs.map ReferenceExecution.actualDuration) actuals := by
  obtain ⟨_, _, _, hRefCheck, hCandCheck, rfl⟩ := evaluate_destructure hEval
  obtain ⟨actuals, hActual, hCov⟩ := checked_candidates_upper_bound hCand hCandCheck
  exact ⟨actuals, hActual, hMono (reference_lower_bounds_pointwise hRefs hRefCheck) hCov⟩

/-- A certified geometric-mean speedup pass implies the exact speedup inequality on actual
physical durations `t_ref` and `t_cand` (with candidate durations below 1 tick charged as 1 tick). -/
theorem speedup_pass_sound {target batchSize : Nat} {E : Evaluator Nat} {m : EvaluationManifest}
    {b : EvaluationBundle} {states : List ExecutionState} {refs : List ReferenceExecution}
    (hRule : E.score m.policy = speedupRule target batchSize)
    (hCand : FaithfulCandidate E m b states)
    (hRefs : Pointwise (FaithfulReference E.task m) m.cases refs)
    (hPaid : evaluate E m b = some 1) :
    ∃ actuals, states.mapM (actualResult E.task) = some actuals ∧
      actuals ≠ [] ∧ actuals.all (·.correct) ∧
      target ^ actuals.length * candidateDurationProduct actuals ≤
        batchSize ^ actuals.length * (refs.map ReferenceExecution.actualDuration).foldr (· * ·) 1 := by
  have hMono : IsMonotone (E.score m.policy) := hRule ▸ speedupRule_monotone target batchSize
  obtain ⟨actuals, hActual, hLe⟩ := certified_score_le_earned hMono hCand hRefs hPaid
  rw [hRule] at hLe
  unfold speedupRule at hLe
  split at hLe
  · rename_i h
    exact ⟨actuals, hActual, h.1, h.2.2.2.2⟩
  · contradiction

private theorem pointwise_length_eq {β γ : Type} {R : β → γ → Prop} {xs : List β} {ys : List γ}
    (h : Pointwise R xs ys) : xs.length = ys.length := by
  induction h with
  | nil => rfl
  | cons _ _ ih => simp [ih]

/-- True earned reward `S(t_ref, t_cand)` on actual durations (or `noPay` if incomplete). -/
def earnedReward (noPay : α) (E : Evaluator α) (m : EvaluationManifest)
    (refs : List ReferenceExecution) (states : List ExecutionState) : α :=
  if m.cases ≠ [] ∧ refs.length = m.cases.length ∧ states.length = m.cases.length then
    ((states.mapM (actualResult E.task)).map
      (E.score m.policy (refs.map ReferenceExecution.actualDuration))).getD noPay
  else noPay

/-- **Main Theorem (Paper Section 3, Definition 3 & Theorem):**
For every run (valid, invalid, or incomplete), the paid reward never exceeds the earned reward:
  `P_M ≤ S(t_ref, t_cand)`. -/
theorem timing_guarantee [LE α] (noPay : α) (hFloor : ∀ x, noPay ≤ x)
    {E : Evaluator α} {m : EvaluationManifest} {b : EvaluationBundle}
    {states : List ExecutionState} {refs : List ReferenceExecution}
    (hMono : IsMonotone (E.score m.policy))
    (hCand : FaithfulCandidate E m b states)
    (hRefs : Pointwise (FaithfulReference E.task m) m.cases refs) :
    payout noPay E m b ≤ earnedReward noPay E m refs states := by
  cases h : evaluate E m b with
  | none => simpa [payout, h] using hFloor (earnedReward noPay E m refs states)
  | some val =>
    obtain ⟨_, hActual, hLe⟩ := certified_score_le_earned hMono hCand hRefs h
    have hNonempty := (binds_evaluation_plan h).2.1
    have hRefLen := (pointwise_length_eq hRefs).symm
    have hCandLen : states.length = m.cases.length := by
      simpa [EvaluationManifest.trialBindings] using (pointwise_length_eq hCand.clocksBounded).symm
    simpa [payout, earnedReward, h, hNonempty, hRefLen, hCandLen, hActual] using hLe

/-- Byte-facing offline verifier: authenticates raw archive bytes via `openArchive` against the
expected manifest before evaluating. -/
def verifiedArchivePayout (noPay : α) (E : Evaluator α) (m : EvaluationManifest)
    (openArchive : EvaluationManifest → Bytes → Option EvaluationBundle) (rawBytes : Bytes) : α :=
  ((openArchive m rawBytes).bind (evaluate E m)).getD noPay

/-- End-to-end timing guarantee over raw archive bytes: no provenance assumption is needed for
bytes rejected by `openArchive`. -/
theorem verified_archive_timing_guarantee [LE α] (noPay : α) (hFloor : ∀ x, noPay ≤ x)
    {E : Evaluator α} {m : EvaluationManifest}
    {states : List ExecutionState} {refs : List ReferenceExecution}
    (hMono : IsMonotone (E.score m.policy))
    (hRefs : Pointwise (FaithfulReference E.task m) m.cases refs)
    (openArchive : EvaluationManifest → Bytes → Option EvaluationBundle) (rawBytes : Bytes)
    (hAuth : ∀ b, openArchive m rawBytes = some b → FaithfulCandidate E m b states) :
    verifiedArchivePayout noPay E m openArchive rawBytes ≤ earnedReward noPay E m refs states := by
  cases h : openArchive m rawBytes with
  | none => simpa [verifiedArchivePayout, h] using hFloor (earnedReward noPay E m refs states)
  | some b =>
    simpa [verifiedArchivePayout, payout, h] using
      timing_guarantee noPay hFloor hMono (hAuth b h) hRefs

/-! ## Security Sanity Checks -/

/-- Self-reported timings or arbitrary diagnostics emitted by isolated workers are invisible to
the offline verifier. -/
theorem worker_diagnostics_irrelevant (E : Evaluator α) (m : EvaluationManifest)
    (states : List ExecutionState) (diag : ExecutionState → Bytes) :
    evaluate E m ⟨m, states.map (fun s => (s.applyWorker (.emitDiagnostic (diag s))).events)⟩ =
      evaluate E m ⟨m, states.map ExecutionState.events⟩ := rfl

/-- Outer clock readings around a reference call cannot certify any positive reference lower
bound: even with an exact clock, the call inside could have taken 0 ticks. This explains why
Workflow condition 2 requires reference readings to be taken *inside* the call. -/
theorem outer_readings_cannot_lower_bound_reference (startReading stopReading credit : Nat)
    (hOrder : startReading ≤ stopReading) (hPos : 0 < credit) :
    ∃ callBegan callEnded : Nat,
      startReading ≤ callBegan ∧ callBegan ≤ callEnded ∧ callEnded ≤ stopReading ∧
      callEnded - callBegan < credit :=
  ⟨startReading, startReading, Nat.le_refl _, Nat.le_refl _, hOrder, by omega⟩

#print axioms binds_evaluation_plan
#print axioms binds_reference_mode
#print axioms ClockSample.WithinBound.interval
#print axioms reference_lower_bound_sound
#print axioms committed_score_sound
#print axioms deadline_pass_sound
#print axioms certified_score_le_earned
#print axioms speedup_pass_sound
#print axioms timing_guarantee
#print axioms verified_archive_timing_guarantee
#print axioms worker_diagnostics_irrelevant
#print axioms outer_readings_cannot_lower_bound_reference

end CertifiedTiming
