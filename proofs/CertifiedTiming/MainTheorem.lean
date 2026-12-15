import CertifiedTiming.Refinement
import CertifiedTiming.Independence
import CertifiedTiming.Commitment
import CertifiedTiming.DistinctBounds

/-!
# Payout composition

These statements combine the deterministic timing, gate and envelope results.
Independence, commitment and guessing have separate models and hypotheses.
The brief explains their mathematical composition.
-/

namespace CertifiedTiming.MainTheorem
open CertifiedTiming CertifiedTiming.Verifier CertifiedTiming.Refinement
open CertifiedTiming.Independence

/-- Payout factorization, stability on the supplied stretches and a score bound
for reference and candidate executions matching the supplied traces. -/
theorem main_soundness_uniformity_factorization
    (p : EvaluationPlan) (a : RunArchive)
    (refTraces : List (List RefRunTrace)) (candRuns : List TrialRun)
    (stretches : List Stretch)
    (hRefMatch : Pointwise (fun (c : TestCase) (ts : List RefRunTrace) =>
      ts.map (·.run) = c.referenceRuns ∧
      ∀ t ∈ ts, RefExec (refRun (ascii c.input)) ⟨t.start, []⟩ t.run t.world ∧
        RefClockReadsInside t.world.trace ∧ RefClockModelOn p.clock t.world.trace)
      p.cases refTraces)
    (hCandExec : ∀ run ∈ candRuns, Exec (Runner.trial tracePlatform p run.init run.index run.testCase run.payload)
      ⟨run.start, []⟩ (run.replies, run.verdict) run.world)
    (hK2 : ∀ run ∈ candRuns, ClockReadsInside run.world.trace)
    (hK3 : ∀ run ∈ candRuns, SendsNotEarly run.world.trace)
    (hA2 : ∀ run ∈ candRuns, ClockModelOn p.clock run.world.trace)
    (hArchive : a.trialEvents = candRuns.map fun run => run.replies.map Runner.formatReplyLine)
    (hCount : candRuns.length = p.cases.length)
    (hCodec : ∀ run ∈ candRuns, ∀ r ∈ run.replies, reparse r = r ∨ reparse r = .broken)
    (hStretchesIn : StretchReadingsIn p a stretches)
    (hStretchesStable : ∀ s ∈ stretches, StretchStable p.envelope s) :
    -- (1) Factorization: payout factors through gate and five projections
    (verifyRun p a = if a.gate p then factoredPayout p a.projections else 0) ∧
    -- (2) Uniform envelope whenever paid
    (0 < verifyRun p a →
      (∀ r ∈ p.envelope :: a.environment, p.declared.meets r = true) ∧
      (∀ s ∈ stretches, ∀ t, s.startInstant ≤ t → t ≤ s.endInstant → s.configAt t = p.envelope)) ∧
    -- (3) No overpayment on true reference and candidate durations
    (∃ (refs : List (List ReferenceExecution)) (states : List ExecutionState),
      Pointwise (FaithfulReference (p.toTask a.verdicts) (p.toManifest a.postReference))
        (p.toManifest a.postReference).cases refs ∧
      (0 < verifyRun p a →
        Pointwise (fun run s => ChargesInterval run.payload run.world.trace s) candRuns states) ∧
      verifyRun p a ≤
        earnedReward 0 (p.toEvaluator a.verdicts) (p.toManifest a.postReference) refs states) := by
  refine ⟨payout_factors p a, fun hPos => envelope_uniform_of_paid hPos hStretchesIn hStretchesStable, ?_⟩
  exact full_refinement_sound p a refTraces candRuns hRefMatch hCandExec hK2 hK3 hA2
    hArchive hCount hCodec

/-- Bounds on the payout of an honest archive for faithful executions.
`S(L̲, U̅) ≤ verifyRun p a ≤ earnedReward`. -/
theorem main_honest_sandwich
    (p : EvaluationPlan) (a : RunArchive) (hs : List CaseRecord)
    (states : List ExecutionState) (refs : List (List ReferenceExecution))
    (hHonest : HonestArchive p a hs)
    (hRefs : Pointwise (FaithfulReference (p.toTask a.verdicts) (p.toManifest a.postReference))
      (p.toManifest a.postReference).cases refs)
    (hCand : FaithfulCandidate (p.toEvaluator a.verdicts) (p.toManifest a.postReference)
      (a.toBundle p) states) :
    p.score (hs.map fun w => p.clock.honestLower w.refTrue) (hs.map (·.degraded p)) ≤
      verifyRun p a ∧
    verifyRun p a ≤
      earnedReward 0 (p.toEvaluator a.verdicts) (p.toManifest a.postReference) refs states :=
  ⟨honest_archive_tight hHonest, verifyRun_sound p a states refs hRefs hCand⟩

#print axioms main_soundness_uniformity_factorization
#print axioms main_honest_sandwich

end CertifiedTiming.MainTheorem
