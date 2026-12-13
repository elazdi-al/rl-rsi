import CertifiedTiming.Protocol
import CertifiedTiming.Scoring

/-!
# The Timing Guarantee Theorem

Formalizes Section 3 of the paper (*Certifying time-based rewards*):

* **Reference lower bound (`L_i ≤ t_ref(i)`):**
  The reference region is the trusted harness run on one case: decode the input, prepare, run the
  reference, encode the output. The task manager runs it where the candidate cannot influence it and
  takes both clock readings inside the region (`FaithfulRun`). Under the interval clock model
  the certified lower bound of one run is `max(0, ⌊(r_end - r_start - 2g) / (1 + ρ)⌋)`. The region
  is timed several times, before and after the candidate trials, and `L_i` is the minimum over all
  runs. The reference time `t_ref(i)` is the least true duration among the runs before the trials
  (`referenceTime`), so `L_i ≤ t_ref(i)` when those runs were observed faithfully
  (`reference_lower_bound_sound`), and runs added after the trials can only lower the payout
  (`extra_reference_runs_only_lower`).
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

/-- One timed run of the reference region: the two clock readings taken inside it. -/
structure ReferenceRun where
  startReading : Nat
  endReading : Nat
  deriving DecidableEq, Repr

/-- Certified lower bound on the true duration of one run. -/
def ReferenceRun.lowerBound (clock : ClockModel) (r : ReferenceRun) : Nat :=
  clock.lowerBound (r.endReading - r.startReading)

/-- Certified reference lower bound from several runs of the same region: the minimum of the
per-run bounds. There must be at least one run and no run may have reversed readings. -/
def referenceRunsLowerBound (clock : ClockModel) : List ReferenceRun → Option Nat
  | [] => none
  | r :: rs =>
    if (r :: rs).all (fun x => decide (x.startReading ≤ x.endReading)) then
      some ((rs.map (ReferenceRun.lowerBound clock)).foldl min (r.lowerBound clock))
    else none

private theorem foldl_min_le (xs : List Nat) (a : Nat) :
    xs.foldl min a ≤ a ∧ ∀ x ∈ xs, xs.foldl min a ≤ x := by
  induction xs generalizing a with
  | nil => simp
  | cons y ys ih =>
    obtain ⟨hInit, hRest⟩ := ih (min a y)
    refine ⟨Nat.le_trans hInit (Nat.min_le_left a y), fun x hx => ?_⟩
    rcases List.mem_cons.1 hx with rfl | hx
    · exact Nat.le_trans hInit (Nat.min_le_right a x)
    · exact hRest x hx

/-- **The minimum of sound lower bounds is a sound lower bound.** If one recorded run soundly bounds
a true duration `d` from below, so does the bound certified from all runs, whatever the other runs
recorded. -/
theorem min_lower_bound_sound {clock : ClockModel} {runs : List ReferenceRun} {bound d : Nat}
    {run : ReferenceRun} (hBound : referenceRunsLowerBound clock runs = some bound)
    (hMem : run ∈ runs) (hSound : run.lowerBound clock ≤ d) : bound ≤ d := by
  cases runs with
  | nil => cases hMem
  | cons r rs =>
    simp only [referenceRunsLowerBound] at hBound
    split at hBound
    · cases hBound
      obtain ⟨hInit, hRest⟩ := foldl_min_le (rs.map (ReferenceRun.lowerBound clock)) (r.lowerBound clock)
      rcases List.mem_cons.1 hMem with rfl | hMem
      · exact Nat.le_trans hInit hSound
      · exact Nat.le_trans (hRest _ (List.mem_map.2 ⟨run, hMem, rfl⟩)) hSound
    · cases hBound

/-- Appending runs to a non-empty record keeps it certifiable and can only lower its bound. -/
theorem referenceRunsLowerBound_append {clock : ClockModel} {runs extra : List ReferenceRun}
    {bound : Nat} (hNonempty : runs ≠ [])
    (hBound : referenceRunsLowerBound clock (runs ++ extra) = some bound) :
    ∃ bound', referenceRunsLowerBound clock runs = some bound' ∧ bound ≤ bound' := by
  cases runs with
  | nil => exact absurd rfl hNonempty
  | cons r rs =>
    simp only [List.cons_append, referenceRunsLowerBound] at hBound ⊢
    split at hBound
    · rename_i hOrdered
      cases hBound
      have hOrdered' : (r :: rs).all (fun x => decide (x.startReading ≤ x.endReading)) = true := by
        simp only [List.all_cons, List.all_append, Bool.and_eq_true] at hOrdered ⊢
        exact ⟨hOrdered.1, hOrdered.2.1⟩
      simp only [hOrdered', ↓reduceIte]
      refine ⟨_, rfl, ?_⟩
      rw [List.map_append, List.foldl_append]
      exact (foldl_min_le _ _).1
    · cases hBound

/-- The reference record of one test case: the clock readings of every timed run of the clean
reference region, those taken before the candidate trials and those taken after them, and the
reference's reply. -/
structure ReferenceRecord where
  before : List ReferenceRun
  after : List ReferenceRun
  reply : Bytes
  deriving DecidableEq, Repr

/-- One scheduled test case in an evaluation manifest. -/
structure CaseSpec where
  caseId : Bytes
  reference : ReferenceRecord
  deriving DecidableEq, Repr

/-- Computes the certified reference lower bound `L_i` for a test case. Requires a run before the
trials and a complete and valid reply, and returns the minimum over all runs, before and after the
trials, of `clock.lowerBound (endReading - startReading)` (`referenceRunsLowerBound`). -/
def CaseSpec.referenceLowerBound (T : Task) (clock : ClockModel) (c : CaseSpec) : Option Nat :=
  if c.reference.before ≠ [] ∧ isCompleteReply c.reference.reply ∧
      T.referenceValid (T.generateInput c.caseId) c.reference.reply then
    referenceRunsLowerBound clock (c.reference.before ++ c.reference.after)
  else none

/-! ## Evaluation Manifest, Evaluator, and Bundle -/

/-- The complete evaluation plan fixed by the task manager before grading candidate outputs. -/
structure EvaluationManifest where
  runId : Bytes
  policy : TimingPolicy
  checkerVersion : Bytes
  ruleId : Bytes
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
  task : Task
  score : TimingPolicy → ScoringRule α

def EvaluationManifest.trialBindings (m : EvaluationManifest) : List TrialBinding :=
  m.cases.map fun c => ⟨c.caseId, m.candidateArtifact, m.candidateClock⟩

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
    expected.checkerVersion = E.checkerVersion ∧ expected.ruleId = E.ruleId ∧ expected.cases ≠ [])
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
      m.ruleId = E.ruleId ∧ m.cases ≠ []) ∧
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

private theorem checked_trial_caseId {T : Task} {π : TimingPolicy} {tb : TrialBinding}
    {es : List Event} {r : CandidateResult} (h : checkTrial T π tb es = some r) :
    es.head? = some (.issue tb.caseId) := by
  unfold checkTrial at h
  split at h
  · split at h
    · rename_i good
      simp [good.1]
    · cases h
  · cases h

/-- A certified run matches the expected manifest, has non-empty distinct case identifiers, and pairs
each trial log in order with its issued case identifier. -/
theorem binds_evaluation_plan {E : Evaluator α} {m : EvaluationManifest}
    {b : EvaluationBundle} {val : α} (h : evaluate E m b = some val) :
    b.manifest = m ∧ m.cases ≠ [] ∧ (m.cases.map CaseSpec.caseId).Nodup ∧
      b.trialLogs.map List.head? = m.cases.map (fun c => some (Event.issue c.caseId)) := by
  obtain ⟨⟨hb, _, _, _, hne⟩, _, _, _, hc, _⟩ := evaluate_destructure h
  unfold checkAllTrials at hc
  split at hc
  · rename_i hnd
    have ordered {tbs : List TrialBinding} {logs : List (List Event)} {xs : List CandidateResult}
        (he : checkEachTrial E.task m.policy tbs logs = some xs) :
        logs.map List.head? = tbs.map (fun tb => some (Event.issue tb.caseId)) := by
      induction tbs generalizing logs xs with
      | nil => cases logs <;> simp_all [checkEachTrial]
      | cons tb tbs ih =>
        cases logs with
        | nil => simp [checkEachTrial] at he
        | cons es ess =>
          simp only [checkEachTrial, Option.bind_eq_bind, Option.bind_eq_some_iff,
            Option.pure_def, Option.some.injEq] at he
          obtain ⟨_, hu, _, hs, _⟩ := he
          simp [checked_trial_caseId hu, ih hs]
    exact ⟨hb, hne, by simpa [EvaluationManifest.trialBindings, List.map_map, Function.comp_def] using hnd,
      by simpa [EvaluationManifest.trialBindings, List.map_map, Function.comp_def] using ordered hc⟩
  · cases hc

private theorem checkEachTrial_each {T : Task} {π : TimingPolicy} :
    ∀ {bs : List TrialBinding} {ess : List (List Event)} {rs : List CandidateResult},
      checkEachTrial T π bs ess = some rs → ∀ es ∈ ess, ∃ b r, checkTrial T π b es = some r
  | [], [], _, _, _, hes => by cases hes
  | [], _ :: _, _, h, _, _ => by simp [checkEachTrial] at h
  | _ :: _, [], _, h, _, _ => by simp [checkEachTrial] at h
  | b :: bs, es :: ess, _, h, es', hes => by
    simp only [checkEachTrial, Option.bind_eq_bind, Option.bind_eq_some_iff, Option.pure_def,
      Option.some.injEq] at h
    obtain ⟨r, hr, rs, hrs, -⟩ := h
    rcases List.mem_cons.1 hes with rfl | hTail
    · exact ⟨b, r, hr⟩
    · exact checkEachTrial_each hrs es' hTail

/-- **A trial without a stop reading has `U_i = ∞`.** Whatever the rule and whatever the other
trials did, an evaluation that holds such a trial certifies nothing and pays the floor. -/
theorem missing_stop_reading_pays_floor (noPay : α) {E : Evaluator α} {m : EvaluationManifest}
    {b : EvaluationBundle}
    (h : ∃ es ∈ b.trialLogs, ∀ clk t, Event.stopClock clk t ∉ es) :
    payout noPay E m b = noPay := by
  obtain ⟨es, hes, hNone⟩ := h
  cases hEval : evaluate E m b with
  | none => simp [payout, hEval]
  | some val =>
    obtain ⟨-, _, _, -, hc, -⟩ := evaluate_destructure hEval
    unfold checkAllTrials at hc
    split at hc
    · obtain ⟨_, _, hTrial⟩ := checkEachTrial_each hc es hes
      obtain ⟨clk, t, hStop⟩ := checkTrial_has_stop_reading hTrial
      exact absurd hStop (hNone clk t)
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

/-- One run of the clean reference region, executed where the candidate cannot influence it.
`callBegan` and `callEnded` delimit the region: the trusted harness run on one case. -/
structure ReferenceExecution where
  runId : Bytes
  artifact : Bytes
  clockId : Bytes
  caseId : Bytes
  input : Bytes
  callBegan : Nat
  firstSample : ClockSample
  lastSample : ClockSample
  callEnded : Nat
  deriving Repr

/-- True duration of one run, `t_ij = τ(reference returns) - τ(reference call begins)`. -/
def ReferenceExecution.actualDuration (r : ReferenceExecution) : Nat :=
  r.callEnded - r.callBegan

/-- The two readings the run recorded. -/
abbrev ReferenceExecution.run (r : ReferenceExecution) : ReferenceRun :=
  ⟨r.firstSample.reading, r.lastSample.reading⟩

/-- Reference time of a case, `t_ref(i) = min_j t_ij`: the least true duration among its runs before
the trials. -/
def referenceTime : List ReferenceExecution → Nat
  | [] => 0
  | r :: rs => (rs.map ReferenceExecution.actualDuration).foldl min r.actualDuration

/-- One faithfully observed run of the clean reference region: it ran this evaluation's reference
on this case, both of its clock readings lie inside the region, and the reference clock satisfies
the interval model on them. -/
structure FaithfulRun (T : Task) (m : EvaluationManifest)
    (c : CaseSpec) (r : ReferenceExecution) : Prop where
  runId : r.runId = m.runId
  artifact : r.artifact = m.referenceArtifact
  clockId : r.clockId = m.referenceClock
  caseId : r.caseId = c.caseId
  input : r.input = T.generateInput c.caseId
  readingsInsideCall :
    r.callBegan ≤ r.firstSample.trueInstant ∧
    r.firstSample.trueInstant ≤ r.lastSample.trueInstant ∧
    r.lastSample.trueInstant ≤ r.callEnded
  clockBounded : m.referenceClockModel.Holds r.firstSample.trueInstant r.firstSample.reading
    r.lastSample.trueInstant r.lastSample.reading

/-- Faithfulness premise for the reference phase of one case (Paper Section 3, Workflow condition
2): `execs` are the executions of exactly the runs the case records before the trials, in order,
and each was observed faithfully. Nothing is assumed about the runs recorded after the trials. -/
structure FaithfulReference (T : Task) (m : EvaluationManifest)
    (c : CaseSpec) (execs : List ReferenceExecution) : Prop where
  recorded : execs.map ReferenceExecution.run = c.reference.before
  faithful : ∀ r ∈ execs, FaithfulRun T m c r

/-- Two samples each within `ε` of their true instant satisfy the interval model with `ρ = 0`,
`g = ε`: the per-reading reference premise is an instance of the interval one. -/
theorem ClockSample.WithinBound.interval {first last : ClockSample} {ε : Nat}
    (hFirst : first.WithinBound ε) (hLast : last.WithinBound ε) :
    (ClockModel.mk 0 ε).Holds first.trueInstant first.reading last.trueInstant last.reading :=
  ClockModel.holds_of_reading_errors hFirst hLast

private theorem le_foldl_min {b : Nat} (xs : List Nat) (a : Nat) (ha : b ≤ a)
    (hxs : ∀ x ∈ xs, b ≤ x) : b ≤ xs.foldl min a := by
  induction xs generalizing a with
  | nil => exact ha
  | cons y ys ih =>
    exact ih (min a y) (Nat.le_min.2 ⟨ha, hxs y (List.mem_cons_self ..)⟩)
      fun x hx => hxs x (List.mem_cons_of_mem _ hx)

/-- **Reference lower bound (Paper Section 3, Theorem):**
`L_i = min over all runs of max(0, ⌊(r_end - r_start - 2g) / (1 + ρ)⌋) ≤ t_ref(i)`, where
`t_ref(i)` is the least true duration among the runs before the trials. The stored reference reply
is valid for the case. -/
theorem reference_lower_bound_sound {T : Task} {m : EvaluationManifest}
    {c : CaseSpec} {execs : List ReferenceExecution} {bound : Nat}
    (hRef : FaithfulReference T m c execs)
    (hBound : c.referenceLowerBound T m.referenceClockModel = some bound) :
    T.referenceValid (T.generateInput c.caseId) c.reference.reply = true ∧
      bound ≤ referenceTime execs := by
  simp only [CaseSpec.referenceLowerBound] at hBound
  split at hBound
  · rename_i hgood
    refine ⟨hgood.2.2, ?_⟩
    have hEach : ∀ r ∈ execs, bound ≤ r.actualDuration := fun r hr => by
      have hMem : r.run ∈ c.reference.before ++ c.reference.after := by
        rw [← hRef.recorded]
        exact List.mem_append_left _ (List.mem_map.2 ⟨r, hr, rfl⟩)
      obtain ⟨hstart, _, hend⟩ := (hRef.faithful r hr).readingsInsideCall
      have hL := min_lower_bound_sound hBound hMem
        (ClockModel.lowerBound_sound (hRef.faithful r hr).clockBounded)
      unfold ReferenceExecution.actualDuration
      omega
    cases execs with
    | nil => exact absurd hRef.recorded.symm hgood.1
    | cons r rs =>
      exact le_foldl_min _ _ (hEach r (List.mem_cons_self ..)) fun d hd => by
        obtain ⟨r', hr', rfl⟩ := List.mem_map.1 hd
        exact hEach r' (List.mem_cons_of_mem _ hr')
  · cases hBound

private theorem reference_lower_bounds_pointwise {T : Task} {m : EvaluationManifest}
    {cs : List CaseSpec} {refs : List (List ReferenceExecution)} {bounds : List Nat}
    (hRefs : Pointwise (FaithfulReference T m) cs refs)
    (hBounds : cs.mapM (CaseSpec.referenceLowerBound T m.referenceClockModel) = some bounds) :
    Pointwise (· ≤ ·) bounds (refs.map referenceTime) := by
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
    {b : EvaluationBundle} {states : List ExecutionState} {refs : List (List ReferenceExecution)}
    {val : α} (hMono : IsMonotone (E.score m.policy))
    (hCand : FaithfulCandidate E m b states)
    (hRefs : Pointwise (FaithfulReference E.task m) m.cases refs)
    (hEval : evaluate E m b = some val) :
    ∃ actuals, states.mapM (actualResult E.task) = some actuals ∧
      val ≤ E.score m.policy (refs.map referenceTime) actuals := by
  obtain ⟨_, _, _, hRefCheck, hCandCheck, rfl⟩ := evaluate_destructure hEval
  obtain ⟨actuals, hActual, hCov⟩ := checked_candidates_upper_bound hCand hCandCheck
  exact ⟨actuals, hActual, hMono (reference_lower_bounds_pointwise hRefs hRefCheck) hCov⟩

/-- A certified geometric-mean speedup pass implies the exact speedup inequality on actual
physical durations `t_ref` and `t_cand` (with candidate durations below 1 tick charged as 1 tick). -/
theorem speedup_pass_sound {target batchSize : Nat} {E : Evaluator Nat} {m : EvaluationManifest}
    {b : EvaluationBundle} {states : List ExecutionState} {refs : List (List ReferenceExecution)}
    (hRule : E.score m.policy = speedupRule target batchSize)
    (hCand : FaithfulCandidate E m b states)
    (hRefs : Pointwise (FaithfulReference E.task m) m.cases refs)
    (hPaid : evaluate E m b = some 1) :
    ∃ actuals, states.mapM (actualResult E.task) = some actuals ∧
      actuals ≠ [] ∧ actuals.all (·.correct) ∧
      target ^ actuals.length * candidateDurationProduct actuals ≤
        batchSize ^ actuals.length * (refs.map referenceTime).foldr (· * ·) 1 := by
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

/-- True earned reward `S(t_ref, t_cand)` on actual durations (or `noPay` if incomplete). `refs`
holds, per case, the executions of its runs before the trials, and `t_ref` is the least of their true
durations (`referenceTime`). -/
def earnedReward (noPay : α) (E : Evaluator α) (m : EvaluationManifest)
    (refs : List (List ReferenceExecution)) (states : List ExecutionState) : α :=
  if m.cases ≠ [] ∧ refs.length = m.cases.length ∧ states.length = m.cases.length then
    ((states.mapM (actualResult E.task)).map (E.score m.policy (refs.map referenceTime))).getD noPay
  else noPay

/-- **Main Theorem (Paper Section 3, Definition 3 & Theorem):**
For every run (valid, invalid, or incomplete), the paid reward never exceeds the earned reward:
  `P_M ≤ S(t_ref, t_cand)`. -/
theorem timing_guarantee [LE α] (noPay : α) (hFloor : ∀ x, noPay ≤ x)
    {E : Evaluator α} {m : EvaluationManifest} {b : EvaluationBundle}
    {states : List ExecutionState} {refs : List (List ReferenceExecution)}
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

/-! ## Reference Runs Added After the Trials -/

/-- `c'` records the same case as `c`, with further runs timed after the trials. -/
def CaseSpec.Extends (c c' : CaseSpec) : Prop :=
  c'.caseId = c.caseId ∧ c'.reference.before = c.reference.before ∧
    c'.reference.reply = c.reference.reply ∧
    ∃ extra, c'.reference.after = c.reference.after ++ extra

private theorem pointwise_upperBounds_refl (xs : List CandidateResult) :
    Pointwise CandidateResult.UpperBounds xs xs := by
  induction xs with
  | nil => exact .nil
  | cons _ _ ih => exact .cons ⟨rfl, rfl, rfl, Nat.le_refl _⟩ ih

private theorem extended_case_bound {T : Task} {clock : ClockModel} {c c' : CaseSpec} {b' : Nat}
    (hExt : c.Extends c') (h : c'.referenceLowerBound T clock = some b') :
    ∃ b, c.referenceLowerBound T clock = some b ∧ b' ≤ b := by
  obtain ⟨hId, hBefore, hReply, extra, hAfter⟩ := hExt
  simp only [CaseSpec.referenceLowerBound, hId, hBefore, hReply, hAfter] at h
  simp only [CaseSpec.referenceLowerBound]
  split at h
  · rename_i hgood
    split
    · rw [← List.append_assoc] at h
      exact referenceRunsLowerBound_append (by simp [hgood.1]) h
    · contradiction
  · cases h

private theorem extended_reference_bounds {T : Task} {clock : ClockModel} {cs cs' : List CaseSpec}
    {bs' : List Nat} (hExt : Pointwise CaseSpec.Extends cs cs')
    (h : cs'.mapM (CaseSpec.referenceLowerBound T clock) = some bs') :
    ∃ bs, cs.mapM (CaseSpec.referenceLowerBound T clock) = some bs ∧ Pointwise (· ≤ ·) bs' bs := by
  induction hExt generalizing bs' with
  | nil => cases h; exact ⟨[], rfl, .nil⟩
  | cons hHead _ ih =>
    simp only [List.mapM_cons, Option.bind_eq_bind, Option.bind_eq_some_iff, Option.pure_def,
      Option.some.injEq] at h
    obtain ⟨b', hb', rest', hrest', rfl⟩ := h
    obtain ⟨b, hb, hle⟩ := extended_case_bound hHead hb'
    obtain ⟨rest, hrest, hles⟩ := ih hrest'
    exact ⟨b :: rest, by simp [List.mapM_cons, hb, hrest], .cons hle hles⟩

private theorem extends_facts {cs cs' : List CaseSpec} (hExt : Pointwise CaseSpec.Extends cs cs') :
    cs.map CaseSpec.caseId = cs'.map CaseSpec.caseId ∧ (cs' ≠ [] → cs ≠ []) := by
  induction hExt with
  | nil => simp
  | cons hHead _ ih => exact ⟨by simp [hHead.1, ih.1], by simp⟩

/-- **Reference runs added after the trials can only lower the payout.** Evaluating the same trial
logs against a manifest whose cases carry extra reference runs never pays more than evaluating them
against the original manifest. -/
theorem extra_reference_runs_only_lower [LE α] (noPay : α) (hFloor : ∀ x, noPay ≤ x)
    {E : Evaluator α} {m : EvaluationManifest} {cases' : List CaseSpec} (logs : List (List Event))
    (hMono : IsMonotone (E.score m.policy)) (hExt : Pointwise CaseSpec.Extends m.cases cases') :
    payout noPay E { m with cases := cases' } ⟨{ m with cases := cases' }, logs⟩ ≤
      payout noPay E m ⟨m, logs⟩ := by
  cases h : evaluate E { m with cases := cases' } ⟨{ m with cases := cases' }, logs⟩ with
  | none => simpa [payout, h] using hFloor _
  | some v =>
    obtain ⟨⟨-, hTask, hChecker, hRule, hNonempty⟩, bs', cands, hRef, hCand, rfl⟩ :=
      evaluate_destructure h
    obtain ⟨hIds, hNe⟩ := extends_facts hExt
    obtain ⟨bs, hRef₀, hLe⟩ := extended_reference_bounds hExt hRef
    have hBindings : m.trialBindings =
        ({ m with cases := cases' } : EvaluationManifest).trialBindings := by
      have := congrArg (List.map fun n => (⟨n, m.candidateArtifact, m.candidateClock⟩ : TrialBinding))
        hIds
      simpa [EvaluationManifest.trialBindings, List.map_map, Function.comp_def] using this
    have hTask₀ : m.policy.taskId = E.taskId := hTask
    have hChecker₀ : m.checkerVersion = E.checkerVersion := hChecker
    have hRule₀ : m.ruleId = E.ruleId := hRule
    have hNe₀ := hNe hNonempty
    have hCand₀ : checkAllTrials E.task m.policy m.trialBindings logs = some cands := by
      rw [hBindings]; exact hCand
    have hEval : evaluate E m ⟨m, logs⟩ = some (E.score m.policy bs cands) := by
      simp [evaluate, guard, hTask₀, hChecker₀, hRule₀, hNe₀, hRef₀, hCand₀]
    simpa [payout, h, hEval] using hMono hLe (pointwise_upperBounds_refl cands)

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
#print axioms ClockSample.WithinBound.interval
#print axioms min_lower_bound_sound
#print axioms referenceRunsLowerBound_append
#print axioms extra_reference_runs_only_lower
#print axioms reference_lower_bound_sound
#print axioms committed_score_sound
#print axioms deadline_pass_sound
#print axioms certified_score_le_earned
#print axioms speedup_pass_sound
#print axioms timing_guarantee
#print axioms missing_stop_reading_pays_floor
#print axioms worker_diagnostics_irrelevant
#print axioms outer_readings_cannot_lower_bound_reference

end CertifiedTiming
