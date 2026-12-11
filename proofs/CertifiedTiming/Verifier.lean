import CertifiedTiming.Guarantee
import Lean.Data.Json

/-!
# Offline JSON Verifier (`timing-verifier verify`)

Connects the general timing guarantee in `Guarantee.lean` to the concrete JSON files written by
the compiled native `timing-verifier run` task manager:

* `evaluation-plan.json` (`EvaluationPlan`) — committed before candidate timing.
* `run-archive.json` (`RunArchive`) — records the plan, the isolation precondition result, per-case
  protocol transcripts, the reference runs timed after the trials, the trusted checker's verdict per
  case, the resource envelope read at every phase boundary, and the boolean veto verdict from the
  unprivileged correctness test suite.
* `verifyArchiveJson` — the exact function executed by `timing-verifier verify`.
* `certifiedSpeedupMilli` — the continuous score `verify` prints next to the payout, proved never to
  exceed the same quantity on the true durations (`certifiedSpeedupMilli_sound`).
* `verifier_sound` — proves `verifyArchiveJson plan raw ≤ earnedReward ...`, establishing the
  end-to-end timing guarantee for the deployed binary.

The candidate's timed reply is the SHA-256 commitment to its encoded output. Correctness of a case is
the checker's recorded verdict for that commitment (`EvaluationPlan.toTask`).
-/

namespace CertifiedTiming.Verifier
open CertifiedTiming Lean

deriving instance FromJson, ToJson for ReferenceRun

/-- One test case (or distinct-case batch) recorded in `evaluation-plan.json` after the clean
reference runs. `input` is the SHA-256 of the disclosed payload, `referenceDigest` the SHA-256 of
the stored reference output, and `referenceRuns` the clock readings of every reference run timed
before the trials. Neither file holds an output. -/
structure TestCase where
  nonce : String
  input : String
  referenceDigest : String
  referenceRuns : List ReferenceRun
  deriving FromJson, ToJson, DecidableEq

/-- Readings of the resource envelope that need no privilege. A field that cannot be read holds
`"unreadable"`.
* `cpuSet` is the list of CPUs the manager may run on. The reference process and every worker
  inherit it, and the worker's seccomp filter denies changing it.
* `cgroupCpuMax` and `cgroupMemoryMax` are the cgroup CPU quota and memory limit.
* `cpuFrequency` is the governor and frequency limits of every cpufreq policy, and the boost switch.
* `gpu` is the power limit and maximum clocks of every NVIDIA GPU. -/
structure EnvReading where
  cpuSet : String
  cgroupCpuMax : String
  cgroupMemoryMax : String
  cpuFrequency : String
  gpu : String
  deriving FromJson, ToJson, DecidableEq

def EnvReading.fields (e : EnvReading) : List String :=
  [e.cpuSet, e.cgroupCpuMax, e.cgroupMemoryMax, e.cpuFrequency, e.gpu]

/-- Two readings agree iff every field readable in both holds the same value. An unreadable field
carries no information and does not veto. -/
def EnvReading.agrees (a b : EnvReading) : Bool :=
  (a.fields.zip b.fields).all fun (x, y) => x == y || x == "unreadable" || y == "unreadable"

/-- Full evaluation plan committed in `evaluation-plan.json`.
* `clockRatePpm` and `clockGranularityNs` are the interval clock model assumed for both clocks: the
  candidate clock (`CLOCK_BOOTTIME`, counts suspend) and the reference clock (`CLOCK_MONOTONIC`,
  does not).
* `rule` is `"speedup"` (geometric-mean speedup at least `speedupNum / speedupDen`) or `"deadline"`
  (every case within `deadlineNs`).
* The three timeouts and `maxRevealBytes` bound the worker's ready signal, timed reply and reveal.
* `envelope` is the resource envelope read before the reference phase. -/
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
  rule : String
  speedupNum : Nat
  speedupDen : Nat
  deadlineNs : Nat
  readyTimeoutMs : Nat
  replyTimeoutMs : Nat
  revealTimeoutMs : Nat
  maxRevealBytes : Nat
  envelope : EnvReading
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
platform met the isolation preconditions; any other value names the missing one. `postReference`
holds, per case in plan order, the reference runs timed after the candidate trials. `environment`
holds the envelope read after the reference phase, after the candidate trials and after the
post-pass; with `plan.envelope`, read before the reference phase, that is one reading before and
one after each phase. -/
structure RunArchive where
  plan : EvaluationPlan
  isolation : String
  trialEvents : List (List String)
  postReference : List (List ReferenceRun)
  environment : List EnvReading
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

/-- The monotone scoring rule the plan selects. -/
def EvaluationPlan.score (p : EvaluationPlan) : ScoringRule Nat :=
  if p.rule = "deadline" then deadlineRule p.deadlineNs else speedupRule p.speedupNum p.speedupDen

theorem EvaluationPlan.score_monotone (p : EvaluationPlan) : IsMonotone p.score := by
  by_cases h : p.rule = "deadline"
  · simp only [EvaluationPlan.score, h, ↓reduceIte]; exact deadlineRule_monotone _
  · simp only [EvaluationPlan.score, h, ↓reduceIte]; exact speedupRule_monotone _ _

def EvaluationPlan.ruleId (p : EvaluationPlan) : Bytes :=
  ascii (if p.rule = "deadline" then s!"deadline/{p.deadlineNs}"
    else s!"geomean/{p.speedupNum}/{p.speedupDen}")

/-- The manifest cases: each plan case with every reference run timed for it, the runs before the
trials followed by its runs after them. -/
def caseSpecs : List TestCase → List (List ReferenceRun) → List CaseSpec
  | [], _ => []
  | c :: cs, post =>
    ⟨ascii c.nonce, .measured (c.referenceRuns ++ post.headD []) (replyFrame c.referenceDigest)⟩ ::
      caseSpecs cs post.tail

def EvaluationPlan.toManifest (p : EvaluationPlan) (post : List (List ReferenceRun)) :
    EvaluationManifest where
  runId := ascii p.runId
  policy := ⟨ascii p.schema, p.deadlineNs, p.clock⟩
  checkerVersion := ascii "commit-reveal/1"
  ruleId := p.ruleId
  referenceMode := .measured
  candidateArtifact := ascii p.candidateArtifact
  referenceArtifact := ascii p.referenceVersion
  candidateClock := ascii p.candidateClock
  referenceClock := ascii p.referenceClock
  referenceClockModel := p.clock
  cases := caseSpecs p.cases post

def EvaluationPlan.toEvaluator (p : EvaluationPlan) (verdicts : List Verdict) : Evaluator Nat :=
  ⟨ascii "certified-timing/2", ascii "commit-reveal/1", p.ruleId, .measured,
    p.toTask verdicts, fun _ => p.score⟩

def RunArchive.toBundle (a : RunArchive) (p : EvaluationPlan) : EvaluationBundle :=
  ⟨a.plan.toManifest a.postReference, a.trialEvents.map fun lines =>
    runProtocol (p.toTask a.verdicts) [] (lines.map fun s => PlatformReply.parse ((ascii s).splitOn 32))⟩

/-- The certified timing score of an archive before any veto. -/
def RunArchive.timingPayout (a : RunArchive) (p : EvaluationPlan) : Nat :=
  payout 0 (p.toEvaluator a.verdicts) (p.toManifest a.postReference) (a.toBundle p)

/-- The hardware-constraint check: the archive holds its three envelope readings and they agree
pairwise with each other and with the plan's. -/
def RunArchive.environmentStable (a : RunArchive) (p : EvaluationPlan) : Bool :=
  let readings := p.envelope :: a.environment
  a.environment.length == 3 && readings.all fun x => readings.all x.agrees

/-- Conditions that can only withhold the timing reward: the correctness test suite passed, the
platform isolated the worker, the archive carries exactly the expected plan, the plan names a known
rule, case inputs are distinct, every case has a reference run timed after the trials, and the
resource envelope did not change. -/
def RunArchive.admissible (a : RunArchive) (p : EvaluationPlan) : Bool :=
  decide (a.vetoTestsPassed ∧ a.isolation = "ok" ∧ a.plan = p ∧
    (p.rule = "speedup" ∨ p.rule = "deadline") ∧ (p.cases.map TestCase.input).Nodup ∧
    a.postReference.length = p.cases.length ∧ [] ∉ a.postReference) && a.environmentStable p

/-- Decides the final reward (`0` or `1`): the plan's certified rule, vetoed unless the archive is
`admissible`. -/
def verifyRun (p : EvaluationPlan) (a : RunArchive) : Nat :=
  withVeto 0 (a.timingPayout p) (a.admissible p)

/-- The certified geometric-mean speedup of an archive in thousandths, under the same record checks
and vetoes as the payout: `⌊1000 · geomean(L_i / max(1, U_i))⌋`, or 0 when any check fails. -/
def certifiedSpeedupMilli (p : EvaluationPlan) (a : RunArchive) : Nat :=
  withVeto 0
    (payout 0 { p.toEvaluator a.verdicts with score := fun _ => speedupMilli }
      (p.toManifest a.postReference) (a.toBundle p))
    (a.admissible p)

def decodeJson (s : String) (α : Type) [FromJson α] : Option α :=
  (Json.parse s >>= fromJson? (α := α)).toOption

/-- Exact entry point executed by `timing-verifier verify <plan.json> <archive.json>`. -/
def verifyArchiveJson (p : EvaluationPlan) (archiveJson : String) : Nat :=
  ((decodeJson archiveJson RunArchive).map (verifyRun p)).getD 0

/-- Shows `verifyRun` is an instance of generic veto composition (`withVeto`). -/
theorem verifyRun_uses_veto (p : EvaluationPlan) (a : RunArchive) :
    verifyRun p a =
      withVeto 0 (payout 0 (p.toEvaluator a.verdicts) (p.toManifest a.postReference) (a.toBundle p))
        (decide (a.vetoTestsPassed ∧ a.isolation = "ok" ∧ a.plan = p ∧
          (p.rule = "speedup" ∨ p.rule = "deadline") ∧ (p.cases.map TestCase.input).Nodup ∧
          a.postReference.length = p.cases.length ∧ [] ∉ a.postReference) &&
          a.environmentStable p) := rfl

/-- **Fail closed:** an archive recorded without isolation pays 0, whatever else it contains. -/
theorem unisolated_pays_zero (p : EvaluationPlan) (a : RunArchive) (h : a.isolation ≠ "ok") :
    verifyRun p a = 0 := by
  simp [verifyRun, withVeto, RunArchive.admissible, h]

/-- A recorded change of the resource envelope pays 0, whatever else the archive contains. -/
theorem changed_environment_pays_zero (p : EvaluationPlan) (a : RunArchive)
    (h : a.environmentStable p = false) : verifyRun p a = 0 := by
  simp [verifyRun, withVeto, RunArchive.admissible, h]

/-- If the timing check earns 0, passing correctness tests can never raise the final payout. -/
theorem failed_timing_pays_zero (p : EvaluationPlan) (a : RunArchive)
    (hFailed : payout 0 (p.toEvaluator a.verdicts) (p.toManifest a.postReference) (a.toBundle p) = 0) :
    verifyRun p a = 0 := by
  simp [verifyRun_uses_veto, withVeto, hFailed]

private theorem caseSpecs_extends (cs : List TestCase) (post : List (List ReferenceRun))
    (hRuns : ∀ c ∈ cs, c.referenceRuns ≠ []) :
    Pointwise CaseSpec.Extends (caseSpecs cs []) (caseSpecs cs post) := by
  induction cs generalizing post with
  | nil => exact .nil
  | cons c cs ih =>
    exact .cons ⟨rfl, .inr ⟨c.referenceRuns, post.headD [], _, hRuns c (List.mem_cons_self ..),
      by simp [List.headD], rfl⟩⟩ (ih _ fun c hc => hRuns c (List.mem_cons_of_mem _ hc))

/-- **The post-pass can only lower the payout.** Whatever reference runs an archive records after
the trials, its timing score is at most the score of the same archive without them. -/
theorem post_pass_only_lowers (p : EvaluationPlan) (a : RunArchive) (hPlan : a.plan = p)
    (hRuns : ∀ c ∈ p.cases, c.referenceRuns ≠ []) :
    a.timingPayout p ≤ { a with postReference := [] }.timingPayout p := by
  subst hPlan
  exact extra_reference_runs_only_lower (E := a.plan.toEvaluator a.verdicts)
    (m := a.plan.toManifest []) 0 Nat.zero_le _ a.plan.score_monotone
    (caseSpecs_extends a.plan.cases a.postReference hRuns)

/-- Soundness of the verdict on a decoded archive: under faithful reference and candidate
observation, `verifyRun` never pays more than the reward earned under the plan's rule on the
underlying executions, with correctness read from the archive's verdict record. -/
theorem verifyRun_sound (p : EvaluationPlan) (a : RunArchive)
    (states : List ExecutionState) (refs : List ReferenceExecution)
    (hRefs : Pointwise (FaithfulReference (p.toTask a.verdicts) (p.toManifest a.postReference))
      (p.toManifest a.postReference).cases refs)
    (hCand : FaithfulCandidate (p.toEvaluator a.verdicts) (p.toManifest a.postReference)
      (a.toBundle p) states) :
    verifyRun p a ≤
      earnedReward 0 (p.toEvaluator a.verdicts) (p.toManifest a.postReference) refs states := by
  unfold verifyRun withVeto
  split
  · exact timing_guarantee 0 Nat.zero_le p.score_monotone hCand hRefs
  · exact Nat.zero_le _

/-- **Soundness inside the recorded envelope.** The environment record enters the payout through the
hardware-constraint veto (`withHardwareConstraint_sound`): if agreement of the recorded readings
implies the envelope really was `unchanged`, `verifyRun` pays at most the reward earned in an
unchanged envelope, and 0 otherwise. -/
theorem verifyRun_sound_in_envelope (p : EvaluationPlan) (a : RunArchive)
    (states : List ExecutionState) (refs : List ReferenceExecution) (unchanged : Bool)
    (hEnv : a.environmentStable p = true → unchanged = true)
    (hRefs : Pointwise (FaithfulReference (p.toTask a.verdicts) (p.toManifest a.postReference))
      (p.toManifest a.postReference).cases refs)
    (hCand : FaithfulCandidate (p.toEvaluator a.verdicts) (p.toManifest a.postReference)
      (a.toBundle p) states) :
    verifyRun p a ≤
      withVeto 0 (earnedReward 0 (p.toEvaluator a.verdicts) (p.toManifest a.postReference) refs states)
        unchanged :=
  withHardwareConstraint_sound (a.admissible p) unchanged
    (fun h => hEnv (Bool.and_eq_true_iff.1 h).2)
    (timing_guarantee 0 Nat.zero_le p.score_monotone hCand hRefs)

/-- **The continuous score is sound:** under faithful observation the certified speedup never
exceeds the same quantity computed on the true reference and candidate durations. -/
theorem certifiedSpeedupMilli_sound (p : EvaluationPlan) (a : RunArchive)
    (states : List ExecutionState) (refs : List ReferenceExecution)
    (hRefs : Pointwise (FaithfulReference (p.toTask a.verdicts) (p.toManifest a.postReference))
      (p.toManifest a.postReference).cases refs)
    (hCand : FaithfulCandidate { p.toEvaluator a.verdicts with score := fun _ => speedupMilli }
      (p.toManifest a.postReference) (a.toBundle p) states) :
    certifiedSpeedupMilli p a ≤
      earnedReward 0 { p.toEvaluator a.verdicts with score := fun _ => speedupMilli }
        (p.toManifest a.postReference) refs states := by
  unfold certifiedSpeedupMilli withVeto
  split
  · exact timing_guarantee 0 Nat.zero_le speedupMilli_monotone hCand hRefs
  · exact Nat.zero_le _

/-- **Deadline rule, end to end:** a paid deadline archive needs no reference clock assumption.
Every case was answered correctly within `deadlineNs` true ticks of its disclosure. -/
theorem deadline_archive_sound (p : EvaluationPlan) (a : RunArchive) (states : List ExecutionState)
    (hRule : p.rule = "deadline")
    (hCand : FaithfulCandidate (p.toEvaluator a.verdicts) (p.toManifest a.postReference)
      (a.toBundle p) states)
    (hPaid : verifyRun p a = 1) :
    ∃ actuals, states.mapM (actualResult (p.toTask a.verdicts)) = some actuals ∧ actuals ≠ [] ∧
      actuals.all (fun r => r.correct && decide (r.duration ≤ p.deadlineNs)) := by
  have hEval : evaluate (p.toEvaluator a.verdicts) (p.toManifest a.postReference) (a.toBundle p) =
      some 1 := by
    unfold verifyRun withVeto RunArchive.timingPayout payout at hPaid
    split at hPaid
    · cases h : evaluate (p.toEvaluator a.verdicts) (p.toManifest a.postReference) (a.toBundle p) <;>
        simp_all
    · cases hPaid
  exact deadline_pass_sound (by simp [EvaluationPlan.toEvaluator, EvaluationPlan.toManifest,
    EvaluationPlan.score, hRule]) hCand hEval

/-- **End-to-End Verifier Soundness:**
`verifyArchiveJson` pays 0 on bytes that do not decode, and on a decoded archive never pays more
than the true earned speedup reward on the underlying executions. -/
theorem verifier_sound (p : EvaluationPlan) (archiveJson : String)
    (states : List ExecutionState) (refs : List ReferenceExecution)
    (hRefs : ∀ a, decodeJson archiveJson RunArchive = some a →
      Pointwise (FaithfulReference (p.toTask a.verdicts) (p.toManifest a.postReference))
        (p.toManifest a.postReference).cases refs)
    (hAuth : ∀ a, decodeJson archiveJson RunArchive = some a →
      FaithfulCandidate (p.toEvaluator a.verdicts) (p.toManifest a.postReference) (a.toBundle p)
        states) :
    verifyArchiveJson p archiveJson ≤
      ((decodeJson archiveJson RunArchive).map fun a =>
        earnedReward 0 (p.toEvaluator a.verdicts) (p.toManifest a.postReference) refs states).getD 0 := by
  unfold verifyArchiveJson
  cases h : decodeJson archiveJson RunArchive with
  | none => exact Nat.le_refl _
  | some a => exact verifyRun_sound p a states refs (hRefs a h) (hAuth a h)

#print axioms verifyRun_uses_veto
#print axioms unisolated_pays_zero
#print axioms changed_environment_pays_zero
#print axioms failed_timing_pays_zero
#print axioms verifyRun_sound_in_envelope
#print axioms certifiedSpeedupMilli_sound
#print axioms post_pass_only_lowers
#print axioms verifyRun_sound
#print axioms deadline_archive_sound
#print axioms verifier_sound

end CertifiedTiming.Verifier
