import CertifiedTiming.Guarantee
import Lean.Data.Json

/-!
# Offline JSON Verifier (`timing-verifier verify`)

Connects the general timing guarantee in `Guarantee.lean` to the concrete JSON files written by
the compiled native `timing-verifier run` task manager:

* `evaluation-plan.json` (`EvaluationPlan`) — committed before candidate timing.
* `run-archive.json` (`RunArchive`) — records the plan, the isolation precondition result, per-case
  protocol transcripts, and the boolean veto verdict from the unprivileged correctness test suite.
* `verifyArchiveJson` — the exact function executed by `timing-verifier verify`.
* `verifier_sound` — proves `verifyArchiveJson plan raw ≤ earnedReward ...`, establishing the
  end-to-end timing guarantee for the deployed binary.
-/

namespace CertifiedTiming.Verifier
open CertifiedTiming Lean

/-- One test case (or distinct-case batch) recorded in `evaluation-plan.json` after the clean
reference run. -/
structure TestCase where
  nonce : String
  input : String
  expectedAnswer : String
  referenceStartNs : Nat
  referenceEndNs : Nat
  deriving FromJson, ToJson, DecidableEq

/-- Full evaluation plan committed in `evaluation-plan.json`. -/
structure EvaluationPlan where
  schema : String
  runId : String
  consumer : String
  candidateArtifact : String
  referenceVersion : String
  candidateClock : String
  referenceClock : String
  managerDigest : String
  verifierDigest : String
  clockErrorBound : Nat
  speedupTarget : Nat
  batchSize : Nat
  cases : List TestCase
  deriving FromJson, ToJson, DecidableEq

/-- Recorded evaluation archive written to `run-archive.json`. `isolation` is `"ok"` iff the
platform met the isolation preconditions; any other value names the missing one. -/
structure RunArchive where
  plan : EvaluationPlan
  isolation : String
  trialEvents : List (List String)
  vetoTestsPassed : Bool
  deriving FromJson, ToJson

def EvaluationPlan.toTask (p : EvaluationPlan) : Task where
  generateInput n := ((p.cases.find? (fun c => ascii c.nonce == n)).map (ascii ·.input)).getD []
  isCorrect x y := p.cases.any fun c => ascii c.input == x && ascii c.expectedAnswer == y

def EvaluationPlan.toManifest (p : EvaluationPlan) : EvaluationManifest where
  runId := ascii p.runId
  policy := ⟨ascii p.schema, 0, p.clockErrorBound⟩
  checkerVersion := ascii "exact-reply/1"
  ruleId := ascii ("geomean/" ++ toString p.speedupTarget ++ "/" ++ toString p.batchSize)
  referenceMode := .measured
  candidateArtifact := ascii p.candidateArtifact
  referenceArtifact := ascii p.referenceVersion
  candidateClock := ascii p.candidateClock
  referenceClock := ascii p.referenceClock
  referenceClockErrorBound := p.clockErrorBound
  cases := p.cases.map fun c =>
    ⟨ascii c.nonce, .measured c.referenceStartNs c.referenceEndNs (ascii c.expectedAnswer)⟩

def EvaluationPlan.toEvaluator (p : EvaluationPlan) : Evaluator Nat :=
  ⟨ascii "certified-timing/1", ascii "exact-reply/1", p.toManifest.ruleId, .measured, p.toTask,
    fun _ => speedupRule p.speedupTarget p.batchSize⟩

def RunArchive.toBundle (a : RunArchive) (p : EvaluationPlan) : EvaluationBundle :=
  ⟨a.plan.toManifest, a.trialEvents.map fun lines =>
    runProtocol p.toTask [] (lines.map fun s => PlatformReply.parse ((ascii s).splitOn 32))⟩

/-- Conditions that can only withhold the timing reward: the correctness test suite passed, the
platform isolated the worker, the archive carries exactly the expected plan, and case inputs are
distinct. -/
def RunArchive.admissible (a : RunArchive) (p : EvaluationPlan) : Bool :=
  decide (a.vetoTestsPassed ∧ a.isolation = "ok" ∧ a.plan = p ∧ (p.cases.map TestCase.input).Nodup)

/-- Decides the final reward (`0` or `1`): the certified speedup rule, vetoed unless the archive is
`admissible`. -/
def verifyRun (p : EvaluationPlan) (a : RunArchive) : Nat :=
  withVeto 0 (payout 0 p.toEvaluator p.toManifest (a.toBundle p)) (a.admissible p)

def decodeJson (s : String) (α : Type) [FromJson α] : Option α :=
  (Json.parse s >>= fromJson? (α := α)).toOption

/-- Exact entry point executed by `timing-verifier verify <plan.json> <archive.json>`. -/
def verifyArchiveJson (p : EvaluationPlan) (archiveJson : String) : Nat :=
  ((decodeJson archiveJson RunArchive).map (verifyRun p)).getD 0

/-- Shows `verifyRun` is an instance of generic veto composition (`withVeto`). -/
theorem verifyRun_uses_veto (p : EvaluationPlan) (a : RunArchive) :
    verifyRun p a =
      withVeto 0 (payout 0 p.toEvaluator p.toManifest (a.toBundle p))
        (decide (a.vetoTestsPassed ∧ a.isolation = "ok" ∧ a.plan = p ∧
          (p.cases.map TestCase.input).Nodup)) := rfl

/-- **Fail closed:** an archive recorded without isolation pays 0, whatever else it contains. -/
theorem unisolated_pays_zero (p : EvaluationPlan) (a : RunArchive) (h : a.isolation ≠ "ok") :
    verifyRun p a = 0 := by
  simp [verifyRun, withVeto, RunArchive.admissible, h]

/-- If the timing check earns 0, passing correctness tests can never raise the final payout. -/
theorem failed_timing_pays_zero (p : EvaluationPlan) (a : RunArchive)
    (hFailed : payout 0 p.toEvaluator p.toManifest (a.toBundle p) = 0) :
    verifyRun p a = 0 := by
  simp [verifyRun_uses_veto, withVeto, hFailed]

/-- **End-to-End Verifier Soundness:**
Under faithful reference and candidate observation, `verifyArchiveJson` never pays more than the
true earned speedup reward on the underlying executions. -/
theorem verifier_sound (p : EvaluationPlan) (archiveJson : String)
    (states : List ExecutionState) (refs : List ReferenceExecution)
    (hRefs : Pointwise (FaithfulReference p.toTask p.toManifest) p.toManifest.cases refs)
    (hAuth : ∀ a, decodeJson archiveJson RunArchive = some a →
      FaithfulCandidate p.toEvaluator p.toManifest (a.toBundle p) states) :
    verifyArchiveJson p archiveJson ≤ earnedReward 0 p.toEvaluator p.toManifest refs states := by
  unfold verifyArchiveJson
  cases h : decodeJson archiveJson RunArchive with
  | none => exact Nat.zero_le _
  | some a =>
    change verifyRun p a ≤ _
    unfold verifyRun withVeto
    split
    · exact timing_guarantee 0 Nat.zero_le
        (speedupRule_monotone p.speedupTarget p.batchSize) (hAuth a h) hRefs
    · exact Nat.zero_le _

#print axioms verifyRun_uses_veto
#print axioms unisolated_pays_zero
#print axioms failed_timing_pays_zero
#print axioms verifier_sound

end CertifiedTiming.Verifier
