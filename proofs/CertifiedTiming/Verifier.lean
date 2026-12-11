import CertifiedTiming.Guarantee
import Lean.Data.Json

/-!
# Offline JSON Verifier (`timing-verifier verify`)

Connects the general timing guarantee in `Guarantee.lean` to the concrete JSON files written by
the compiled native `timing-verifier run` task manager:

* `evaluation-plan.json` (`EvaluationPlan`) — committed before candidate timing.
* `run-archive.json` (`RunArchive`) — records the plan, the isolation precondition result, per-case
  protocol transcripts, the trusted checker's verdict per case, and the boolean veto verdict from
  the unprivileged correctness test suite.
* `verifyArchiveJson` — the exact function executed by `timing-verifier verify`.
* `verifier_sound` — proves `verifyArchiveJson plan raw ≤ earnedReward ...`, establishing the
  end-to-end timing guarantee for the deployed binary.

The candidate's timed reply is the SHA-256 commitment to its encoded output. Correctness of a case is
the checker's recorded verdict for that commitment (`EvaluationPlan.toTask`).
-/

namespace CertifiedTiming.Verifier
open CertifiedTiming Lean

/-- One test case (or distinct-case batch) recorded in `evaluation-plan.json` after the clean
reference run. `input` is the SHA-256 of the disclosed payload and `referenceDigest` the SHA-256 of
the stored reference output. Neither file holds an output. -/
structure TestCase where
  nonce : String
  input : String
  referenceDigest : String
  referenceStartNs : Nat
  referenceEndNs : Nat
  deriving FromJson, ToJson, DecidableEq

/-- Full evaluation plan committed in `evaluation-plan.json`. `clockRatePpm` and
`clockGranularityNs` are the interval clock model assumed for both clocks: the candidate clock
(`CLOCK_BOOTTIME`, counts suspend) and the reference clock (`CLOCK_MONOTONIC`, does not). -/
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
  clockRatePpm : Nat
  clockGranularityNs : Nat
  speedupTarget : Nat
  batchSize : Nat
  revealTimeoutMs : Nat
  maxRevealBytes : Nat
  cases : List TestCase
  deriving FromJson, ToJson, DecidableEq

/-- The trusted checker's record for one case, in plan order.
* `commitment` is the timed reply the verdict is about (64 hex digits, or empty if there was none).
* `reveal` is `"ok"` iff the worker handed over its output within the size and time bounds.
* `accept` holds iff the revealed bytes hash to `commitment` and pass the spec's `check` against the
  stored reference output.
* `referenceAccept` holds iff the reference output passes the same `check` against itself. -/
structure Verdict where
  commitment : String
  reveal : String
  accept : Bool
  referenceAccept : Bool
  deriving FromJson, ToJson

/-- Recorded evaluation archive written to `run-archive.json`. `isolation` is `"ok"` iff the
platform met the isolation preconditions; any other value names the missing one. -/
structure RunArchive where
  plan : EvaluationPlan
  isolation : String
  trialEvents : List (List String)
  verdicts : List Verdict
  vetoTestsPassed : Bool
  deriving FromJson, ToJson

/-- A commitment or digest as the newline-terminated reply frame the protocol records. -/
def replyFrame (hex : String) : Bytes := ascii (hex ++ "\n")

/-- The task the archive certifies. A candidate reply is correct for an input iff the checker
recorded an accepting verdict for exactly that commitment on that case, after a complete reveal. -/
def EvaluationPlan.toTask (p : EvaluationPlan) (verdicts : List Verdict) : Task where
  generateInput n := ((p.cases.find? (fun c => ascii c.nonce == n)).map (ascii ·.input)).getD []
  isCorrect x y := (p.cases.zip verdicts).any fun (c, v) =>
    ascii c.input == x && replyFrame v.commitment == y && v.reveal == "ok" && v.accept
  referenceValid x y := (p.cases.zip verdicts).any fun (c, v) =>
    ascii c.input == x && replyFrame c.referenceDigest == y && v.referenceAccept

def EvaluationPlan.clock (p : EvaluationPlan) : ClockModel := ⟨p.clockRatePpm, p.clockGranularityNs⟩

def EvaluationPlan.toManifest (p : EvaluationPlan) : EvaluationManifest where
  runId := ascii p.runId
  policy := ⟨ascii p.schema, 0, p.clock⟩
  checkerVersion := ascii "commit-reveal/1"
  ruleId := ascii ("geomean/" ++ toString p.speedupTarget ++ "/" ++ toString p.batchSize)
  referenceMode := .measured
  candidateArtifact := ascii p.candidateArtifact
  referenceArtifact := ascii p.referenceVersion
  candidateClock := ascii p.candidateClock
  referenceClock := ascii p.referenceClock
  referenceClockModel := p.clock
  cases := p.cases.map fun c =>
    ⟨ascii c.nonce, .measured c.referenceStartNs c.referenceEndNs (replyFrame c.referenceDigest)⟩

def EvaluationPlan.toEvaluator (p : EvaluationPlan) (verdicts : List Verdict) : Evaluator Nat :=
  ⟨ascii "certified-timing/2", ascii "commit-reveal/1", p.toManifest.ruleId, .measured,
    p.toTask verdicts, fun _ => speedupRule p.speedupTarget p.batchSize⟩

def RunArchive.toBundle (a : RunArchive) (p : EvaluationPlan) : EvaluationBundle :=
  ⟨a.plan.toManifest, a.trialEvents.map fun lines =>
    runProtocol (p.toTask a.verdicts) [] (lines.map fun s => PlatformReply.parse ((ascii s).splitOn 32))⟩

/-- The certified timing score of an archive before any veto. -/
def RunArchive.timingPayout (a : RunArchive) (p : EvaluationPlan) : Nat :=
  payout 0 (p.toEvaluator a.verdicts) p.toManifest (a.toBundle p)

/-- Conditions that can only withhold the timing reward: the correctness test suite passed, the
platform isolated the worker, the archive carries exactly the expected plan, and case inputs are
distinct. -/
def RunArchive.admissible (a : RunArchive) (p : EvaluationPlan) : Bool :=
  decide (a.vetoTestsPassed ∧ a.isolation = "ok" ∧ a.plan = p ∧ (p.cases.map TestCase.input).Nodup)

/-- Decides the final reward (`0` or `1`): the certified speedup rule, vetoed unless the archive is
`admissible`. -/
def verifyRun (p : EvaluationPlan) (a : RunArchive) : Nat :=
  withVeto 0 (a.timingPayout p) (a.admissible p)

def decodeJson (s : String) (α : Type) [FromJson α] : Option α :=
  (Json.parse s >>= fromJson? (α := α)).toOption

/-- Exact entry point executed by `timing-verifier verify <plan.json> <archive.json>`. -/
def verifyArchiveJson (p : EvaluationPlan) (archiveJson : String) : Nat :=
  ((decodeJson archiveJson RunArchive).map (verifyRun p)).getD 0

/-- Shows `verifyRun` is an instance of generic veto composition (`withVeto`). -/
theorem verifyRun_uses_veto (p : EvaluationPlan) (a : RunArchive) :
    verifyRun p a =
      withVeto 0 (payout 0 (p.toEvaluator a.verdicts) p.toManifest (a.toBundle p))
        (decide (a.vetoTestsPassed ∧ a.isolation = "ok" ∧ a.plan = p ∧
          (p.cases.map TestCase.input).Nodup)) := rfl

/-- **Fail closed:** an archive recorded without isolation pays 0, whatever else it contains. -/
theorem unisolated_pays_zero (p : EvaluationPlan) (a : RunArchive) (h : a.isolation ≠ "ok") :
    verifyRun p a = 0 := by
  simp [verifyRun, withVeto, RunArchive.admissible, h]

/-- If the timing check earns 0, passing correctness tests can never raise the final payout. -/
theorem failed_timing_pays_zero (p : EvaluationPlan) (a : RunArchive)
    (hFailed : payout 0 (p.toEvaluator a.verdicts) p.toManifest (a.toBundle p) = 0) :
    verifyRun p a = 0 := by
  simp [verifyRun_uses_veto, withVeto, hFailed]

/-- Soundness of the verdict on a decoded archive: under faithful reference and candidate
observation, `verifyRun` never pays more than the earned speedup reward on the underlying executions,
with correctness read from the archive's verdict record. -/
theorem verifyRun_sound (p : EvaluationPlan) (a : RunArchive)
    (states : List ExecutionState) (refs : List ReferenceExecution)
    (hRefs : Pointwise (FaithfulReference (p.toTask a.verdicts) p.toManifest) p.toManifest.cases refs)
    (hCand : FaithfulCandidate (p.toEvaluator a.verdicts) p.toManifest (a.toBundle p) states) :
    verifyRun p a ≤ earnedReward 0 (p.toEvaluator a.verdicts) p.toManifest refs states := by
  unfold verifyRun withVeto
  split
  · exact timing_guarantee 0 Nat.zero_le
      (speedupRule_monotone p.speedupTarget p.batchSize) hCand hRefs
  · exact Nat.zero_le _

/-- **End-to-End Verifier Soundness:**
`verifyArchiveJson` pays 0 on bytes that do not decode, and on a decoded archive never pays more
than the true earned speedup reward on the underlying executions. -/
theorem verifier_sound (p : EvaluationPlan) (archiveJson : String)
    (states : List ExecutionState) (refs : List ReferenceExecution)
    (hRefs : ∀ a, decodeJson archiveJson RunArchive = some a →
      Pointwise (FaithfulReference (p.toTask a.verdicts) p.toManifest) p.toManifest.cases refs)
    (hAuth : ∀ a, decodeJson archiveJson RunArchive = some a →
      FaithfulCandidate (p.toEvaluator a.verdicts) p.toManifest (a.toBundle p) states) :
    verifyArchiveJson p archiveJson ≤
      ((decodeJson archiveJson RunArchive).map fun a =>
        earnedReward 0 (p.toEvaluator a.verdicts) p.toManifest refs states).getD 0 := by
  unfold verifyArchiveJson
  cases h : decodeJson archiveJson RunArchive with
  | none => exact Nat.le_refl _
  | some a => exact verifyRun_sound p a states refs (hRefs a h) (hAuth a h)

#print axioms verifyRun_uses_veto
#print axioms unisolated_pays_zero
#print axioms failed_timing_pays_zero
#print axioms verifyRun_sound
#print axioms verifier_sound

end CertifiedTiming.Verifier
