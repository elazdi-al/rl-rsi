import CertifiedTiming.Guarantee

/-!
# Worked Graph-Isomorphism Witness

Instantiates the timing guarantee on a concrete two-case 3-vertex graph isomorphism task with a
5,000× geometric-mean speedup target:

* `honest_graph_campaign_passes` — proves both sides of the theorem are non-vacuously inhabited:
  a fast submission (500 ticks vs 3,000,000-tick reference) passes with reward 1.
* `slow_graph_campaign_rejected` — proves a slow submission (1,000 ticks, only 3,000×) receives
  reward 0 under any sound archive opener and any self-reported worker diagnostics.
* `baseline_tampering_rejected` — models a Muse-style reference inflation (doubling the reference
  time from 3,000,000 to 6,000,000 ticks) and proves the committed evaluation plan rejects it.
-/

namespace CertifiedTiming.Example
open CertifiedTiming

/-- Checks whether undirected edge `(u, v)` is present in a 3-vertex bitmask (bits 0, 1, 2 for
edges 01, 02, 12). -/
private def hasEdge (mask u v : Nat) : Bool :=
  match min u v, max u v with
  | 0, 1 => mask.testBit 0
  | 0, 2 => mask.testBit 1
  | 1, 2 => mask.testBit 2
  | _, _ => false

private def isIsomorphism (input reply : Bytes) : Bool :=
  match input, reply with
  | [src, dst], [a, b, c, 10] =>
    decide (a < 3 ∧ b < 3 ∧ c < 3 ∧ a ≠ b ∧ a ≠ c ∧ b ≠ c) &&
      hasEdge src 0 1 == hasEdge dst a b &&
      hasEdge src 0 2 == hasEdge dst a c &&
      hasEdge src 1 2 == hasEdge dst b c
  | _, _ => false

/-- Three-vertex graph isomorphism task: reply gives vertex images `[a, b, c, '\n']`. -/
def graphIsoTask : Task where
  generateInput caseId := if caseId == [1] then [5, 3] else [3, 6]
  isCorrect := isIsomorphism
  referenceValid := isIsomorphism

private def evaluator : Evaluator Nat :=
  ⟨ascii "three-vertex-iso", [1], ascii "geomean-5000", .measured, graphIsoTask,
    fun _ => speedupRule 5000 1⟩

private def replyA : Bytes := [1, 0, 2, 10]
private def replyB : Bytes := [2, 1, 0, 10]

private def makeManifest (refTicks : Nat) : EvaluationManifest where
  runId := [17]
  policy := ⟨evaluator.taskId, 1000, ⟨0, 0⟩⟩
  checkerVersion := evaluator.checkerVersion
  ruleId := evaluator.ruleId
  referenceMode := .measured
  candidateArtifact := [11]
  referenceArtifact := [12]
  candidateClock := [21]
  referenceClock := [22]
  referenceClockModel := ⟨0, 0⟩
  cases := [⟨[1], .measured [⟨0, refTicks⟩] replyA⟩, ⟨[2], .measured [⟨0, refTicks⟩] replyB⟩]

private def committedPlan := makeManifest 3000000

private def bindingFor (caseId : Bytes) : TrialBinding :=
  ⟨caseId, committedPlan.candidateArtifact, committedPlan.candidateClock⟩

private def makeBundle (ticksA ticksB : Nat) : EvaluationBundle :=
  ⟨committedPlan,
    [compliantEvents graphIsoTask (bindingFor [1]) replyA 0 ticksA,
     compliantEvents graphIsoTask (bindingFor [2]) replyB 0 ticksB]⟩

/-- Clean reference runs for both cases (10 ticks after the last inner sample are omitted from
the reference lower bound). -/
private def cleanRef (caseId reply : Bytes) : ReferenceExecution where
  runId := committedPlan.runId
  artifact := committedPlan.referenceArtifact
  clockId := committedPlan.referenceClock
  caseId := caseId
  input := graphIsoTask.generateInput caseId
  reply := reply
  callBegan := 0
  firstSample := ⟨0, 0⟩
  lastSample := ⟨3000000, 3000000⟩
  callEnded := 3000010

private def cleanRefs := [cleanRef [1] replyA, cleanRef [2] replyB]

private def expectedActuals (a b : Nat) : List CandidateResult :=
  [⟨graphIsoTask.generateInput [1], replyA, true, a⟩,
   ⟨graphIsoTask.generateInput [2], replyB, true, b⟩]

private theorem faithful_clean_refs :
    Pointwise (FaithfulReference graphIsoTask committedPlan) committedPlan.cases cleanRefs := by
  apply Pointwise.cons
  · constructor <;> first | rfl | decide | (unfold ClockModel.Holds; decide) | exact ⟨_, rfl, .head _⟩
  apply Pointwise.cons
  · constructor <;> first | rfl | decide | (unfold ClockModel.Holds; decide) | exact ⟨_, rfl, .head _⟩
  exact .nil

private theorem realize_candidate_runs (a b : Nat) (diagA diagB : Bytes) :
    ∃ states : List ExecutionState,
      FaithfulCandidate evaluator committedPlan (makeBundle a b) states ∧
      states.map ExecutionState.diagnostics = [[diagA], [diagB]] ∧
      states.mapM (actualResult graphIsoTask) = some (expectedActuals a b) := by
  obtain ⟨sa, hra, hlogA, hdiagA, hclkA, hactA⟩ :=
    compliant_trial_reachable graphIsoTask (bindingFor [1]) replyA diagA 0 a (by decide)
  obtain ⟨sb, hrb, hlogB, hdiagB, hclkB, hactB⟩ :=
    compliant_trial_reachable graphIsoTask (bindingFor [2]) replyB diagB 0 b (by decide)
  refine ⟨[sa, sb], ⟨?_, ?_, .cons hclkA.interval (.cons hclkB.interval .nil)⟩, ?_, ?_⟩
  · simp [makeBundle, hlogA, hlogB]
  · intro s hs
    simp only [List.mem_cons, List.not_mem_nil, or_false] at hs
    rcases hs with rfl | rfl
    · exact hra
    · exact hrb
  · simp [hdiagA, hdiagB]
  · simp only [List.mapM_cons, hactA, hactB]
    rfl

/-- Honest fast submission (6,000×) passes both certified and true earned rewards. -/
theorem honest_graph_campaign_passes (diagA diagB : Bytes) :
    ∃ states, FaithfulCandidate evaluator committedPlan (makeBundle 500 500) states ∧
      states.map ExecutionState.diagnostics = [[diagA], [diagB]] ∧
      payout 0 evaluator committedPlan (makeBundle 500 500) = 1 ∧
      earnedReward 0 evaluator committedPlan cleanRefs states = 1 := by
  obtain ⟨states, hCand, hDiags, _⟩ := realize_candidate_runs 500 500 diagA diagB
  have hPass : payout 0 evaluator committedPlan (makeBundle 500 500) = 1 := by decide +kernel
  have hSound :=
    timing_guarantee 0 Nat.zero_le (speedupRule_monotone 5000 1) hCand faithful_clean_refs
  rw [hPass] at hSound
  refine ⟨states, hCand, hDiags, hPass, ?_⟩
  have hBinary : earnedReward 0 evaluator committedPlan cleanRefs states ≤ 1 := by
    unfold earnedReward
    split
    · cases states.mapM (actualResult evaluator.task) <;> simp [evaluator, speedupRule]
      split <;> decide
    · decide
  omega

/-- Slow submission (3,000×) earns 0 under any sound opener and any worker self-reports. -/
theorem slow_graph_campaign_rejected (diagA diagB : Bytes) :
    ∃ states, FaithfulCandidate evaluator committedPlan (makeBundle 1000 1000) states ∧
      states.map ExecutionState.diagnostics = [[diagA], [diagB]] ∧
      earnedReward 0 evaluator committedPlan cleanRefs states = 0 ∧
      ∀ (openArchive : EvaluationManifest → Bytes → Option EvaluationBundle) (rawBytes : Bytes),
        (∀ b, openArchive committedPlan rawBytes = some b →
          FaithfulCandidate evaluator committedPlan b states) →
        verifiedArchivePayout 0 evaluator committedPlan openArchive rawBytes = 0 := by
  obtain ⟨states, hCand, hDiags, hActuals⟩ := realize_candidate_runs 1000 1000 diagA diagB
  have hZero : earnedReward 0 evaluator committedPlan cleanRefs states = 0 := by
    unfold earnedReward
    split
    · change states.mapM (actualResult evaluator.task) = some (expectedActuals 1000 1000) at hActuals
      rw [hActuals]
      decide +kernel
    · rfl
  refine ⟨states, hCand, hDiags, hZero, ?_⟩
  intro openArchive rawBytes hAuth
  have hBound := verified_archive_timing_guarantee 0 Nat.zero_le
    (speedupRule_monotone 5000 1) faithful_clean_refs openArchive rawBytes hAuth
  rw [hZero] at hBound
  exact Nat.eq_zero_of_le_zero hBound

/-- Substituting an inflated reference time (6,000,000 vs 3,000,000) would flip a naive check,
but the committed plan rejects it. -/
theorem baseline_tampering_rejected :
    evaluate evaluator committedPlan (makeBundle 1000 1000) = some 0 ∧
    evaluate evaluator (makeManifest 6000000)
      { makeBundle 1000 1000 with manifest := makeManifest 6000000 } = some 1 ∧
    evaluate evaluator committedPlan
      { makeBundle 1000 1000 with manifest := makeManifest 6000000 } = none ∧
    evaluate evaluator committedPlan (makeBundle 500 500) = some 1 := by decide +kernel

-- Exact geometric-mean boundary: sqrt((3e6/250)*(3e6/1440)) = 5000 passes; 1441 fails.
example : evaluate evaluator committedPlan (makeBundle 250 1440) = some 1 ∧
    evaluate evaluator committedPlan (makeBundle 250 1441) = some 0 := by decide +kernel

-- Missing, extra, swapped, duplicated, and wrong-artifact trials are all rejected.
private def validLogs := (makeBundle 500 500).trialLogs
private def duplicatedPlan := { committedPlan with cases := committedPlan.cases ++ committedPlan.cases }

example : evaluate evaluator committedPlan ⟨committedPlan, validLogs.take 1⟩ = none ∧
    evaluate evaluator committedPlan ⟨committedPlan, validLogs ++ validLogs⟩ = none ∧
    evaluate evaluator committedPlan ⟨committedPlan, validLogs.reverse⟩ = none ∧
    evaluate evaluator duplicatedPlan ⟨duplicatedPlan, validLogs ++ validLogs⟩ = none ∧
    evaluate evaluator committedPlan ⟨committedPlan,
      compliantEvents graphIsoTask { bindingFor [1] with candidateArtifact := [99] } replyA 0 1 ::
        validLogs.drop 1⟩ = none := by decide +kernel

-- Empty plan, substituted runId, and wrong answer are rejected or pay 0.
private def emptyPlan := { committedPlan with cases := [] }

example : evaluate evaluator emptyPlan ⟨emptyPlan, []⟩ = none ∧
    evaluate evaluator committedPlan ⟨{ committedPlan with runId := [18] }, validLogs⟩ = none ∧
    evaluate evaluator committedPlan ⟨committedPlan,
      compliantEvents graphIsoTask (bindingFor [1]) replyB 0 1 :: validLogs.drop 1⟩ =
      some 0 := by decide +kernel

-- Published deadline mode works for deadline evaluators, and is rejected by measured evaluators.
private def deadlineEvaluator : Evaluator Nat :=
  { evaluator with
    ruleId := ascii "deadline"
    referenceMode := .published
    score := fun π => deadlineRule π.deadline }

private def publishedPlan :=
  { committedPlan with
    referenceMode := .published
    ruleId := deadlineEvaluator.ruleId
    cases := [⟨[1], .published 3000000⟩, ⟨[2], .published 3000000⟩] }

private def mismatchedModePlan := { committedPlan with cases := publishedPlan.cases }

example : evaluate deadlineEvaluator publishedPlan ⟨publishedPlan, (makeBundle 1000 1000).trialLogs⟩ = some 1 ∧
    evaluate deadlineEvaluator publishedPlan ⟨publishedPlan, (makeBundle 1001 1000).trialLogs⟩ = some 0 ∧
    evaluate evaluator mismatchedModePlan ⟨mismatchedModePlan, validLogs⟩ = none := by decide +kernel

-- Reversed reference clocks and wrong reference replies are rejected; 2g is subtracted conservatively.
example : CaseSpec.referenceLowerBound graphIsoTask ⟨0, 0⟩ ⟨[1], .measured [⟨99, 10⟩] replyA⟩ = none ∧
    CaseSpec.referenceLowerBound graphIsoTask ⟨0, 0⟩ ⟨[1], .measured [⟨0, 10⟩] replyB⟩ = none ∧
    CaseSpec.referenceLowerBound graphIsoTask ⟨0, 5⟩ ⟨[1], .measured [⟨10, 20⟩] replyA⟩ = some 0 ∧
    CaseSpec.referenceLowerBound graphIsoTask ⟨0, 5⟩ ⟨[1], .measured [⟨10, 23⟩] replyA⟩ = some 3 := by decide +kernel

-- Several reference runs certify the minimum of their bounds. No run, or one reversed run, certifies
-- nothing.
example : CaseSpec.referenceLowerBound graphIsoTask ⟨0, 5⟩ ⟨[1], .measured [⟨10, 23⟩, ⟨30, 41⟩, ⟨50, 70⟩] replyA⟩ = some 1 ∧
    CaseSpec.referenceLowerBound graphIsoTask ⟨0, 5⟩ ⟨[1], .measured [] replyA⟩ = none ∧
    CaseSpec.referenceLowerBound graphIsoTask ⟨0, 5⟩ ⟨[1], .measured [⟨10, 23⟩, ⟨41, 30⟩] replyA⟩ = none := by
  decide +kernel

-- Interval clock model at 1000 ppm with 5 ticks of granularity: a measured 1,001,010 ticks certifies
-- a reference of at least 1,000,000, and a measured 998,990 ticks a candidate of at most 1,000,000.
-- One tick short on the reference or over on the candidate rounds against the submission. A rate
-- bound of 100% certifies nothing.
example : (ClockModel.mk 1000 5).lowerBound 1001010 = 1000000 ∧
    (ClockModel.mk 1000 5).lowerBound 1001009 = 999999 ∧
    (ClockModel.mk 1000 5).upperBound 998990 = 1000000 ∧
    (ClockModel.mk 1000 5).upperBound 998991 = 1000002 ∧
    checkTrial graphIsoTask ⟨[], 0, ⟨ppm, 0⟩⟩ (bindingFor [1])
      (compliantEvents graphIsoTask (bindingFor [1]) replyA 0 1) = none := by decide +kernel

#print axioms honest_graph_campaign_passes
#print axioms slow_graph_campaign_rejected
#print axioms baseline_tampering_rejected

end CertifiedTiming.Example
