import CertifiedTiming.Guarantee
import Lean.Data.Json

/-!
# Offline JSON Verifier (`timing-verifier verify`)

Connects the general timing guarantee in `Guarantee.lean` to the concrete JSON files written by
the compiled native `timing-verifier run` task manager:

* `evaluation-plan.json` (`EvaluationPlan`) — committed before candidate timing.
* `run-archive.json` (`RunArchive`) — records the plan, the isolation precondition result, per-case
  protocol transcripts, the reference runs timed after the trials, the trusted checker's verdict per
  case with the trial's nonce, the digests of everything a trusted process reloaded, the resource
  envelope read at every phase boundary, and the boolean veto verdict from the unprivileged
  correctness test suite.
* `verifyArchiveJson` — the exact function executed by `timing-verifier verify`.
* `certifiedSpeedupMilli` — the continuous score `verify` prints next to the payout, proved never to
  exceed the same quantity on the true durations (`certifiedSpeedupMilli_sound`).
* `verifier_sound` — proves `verifyArchiveJson plan raw ≤ earnedReward ...`, establishing the
  end-to-end timing guarantee for the deployed binary.

The candidate's timed reply is the SHA-256 commitment to the trial's nonce followed by its encoded
output. Correctness of a case is the checker's recorded verdict for that commitment
(`EvaluationPlan.toTask`). Lean computes no digest: every digest is computed by a trusted driver
process, recorded, and compared here.
-/

namespace CertifiedTiming.Verifier
open CertifiedTiming Lean

deriving instance FromJson, ToJson for ReferenceRun

/-- One test case (or distinct-case batch) recorded in `evaluation-plan.json` after the clean
reference runs. `input` is the SHA-256 of the disclosed payload and identifies the case,
`referenceDigest` is the SHA-256 of the stored reference output, and `referenceRuns` holds the clock
readings of every reference run timed before the trials. Neither file holds an output. -/
structure TestCase where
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

/-- A reading meets a declaration iff every declared field holds exactly the declared value and was
readable. A field declared as `""` is undeclared. An unreadable field never meets a declaration:
it carries no evidence that the declared limit was in force. -/
def EnvReading.meets (declared reading : EnvReading) : Bool :=
  (declared.fields.zip reading.fields).all fun (d, r) => d == "" || (r == d && r != "unreadable")

/-- Full evaluation plan committed in `evaluation-plan.json`.
* `clockRatePpm` and `clockGranularityNs` are the interval clock model assumed for both clocks: the
  candidate clock (`CLOCK_BOOTTIME`, counts suspend) and the reference clock (`CLOCK_MONOTONIC`,
  does not).
* `rule` is `"speedup"` (geometric-mean speedup at least `speedupNum / speedupDen`) or `"deadline"`
  (every case within `deadlineNs`).
* The three timeouts and `maxRevealBytes` bound the worker's ready signal, timed reply and reveal.
* `candidateArtifact` is the SHA-256 over every entry of the artifact directory, at most
  `maxArtifactBytes` of regular files.
* `anchor` is the candidate-clock reading that anchors the schedule, taken once that digest is
  stored. With `W = settleMs` and `B = referenceBudgetMs`, both fixed before the cases are drawn, the
  cases are drawn at `anchor + W`, the reference record must be complete by `anchor + W + B`, and no
  worker starts before `anchor + 2W + B`. The instant the trials start therefore carries no
  information about the cases. The field is absent in the plan of a run refused before that reading.
* `allowTimingOnly` is the operator's explicit permission to issue a timing-only certificate: one
  for a run whose processes did not have the restricted file-system view. Without it such a run pays
  0.
* `caseRandomness` is `"manager"` when the driver drew the seed of the case generator after the
  artifact digest was recorded, and `"spec"` when the generator takes no seed.
* `checkTimeoutMs`, `vetoTimeoutMs` and `queryTimeoutMs` bound the checker, the veto tests and one
  hardware query. The post-pass is bounded by `referenceBudgetMs`.
* `childEnvironment` is the environment the manager gives every child it starts, as `NAME=value`
  entries: the trusted stages that run the reference, the workers, the checker and the veto tests
  alike. Each child also gets `HOME` and `TMPDIR`, and inherits nothing else.
* `envelope` is the resource envelope read at the start of the reference phase.
* `declared` is the envelope the task declares (spec hook `ENVELOPE`), `""` in every undeclared
  field. -/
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
  maxArtifactBytes : Nat
  settleMs : Nat
  referenceBudgetMs : Nat
  anchor : Option Nat
  allowTimingOnly : Bool
  caseRandomness : String
  checkTimeoutMs : Nat
  vetoTimeoutMs : Nat
  queryTimeoutMs : Nat
  childEnvironment : List String
  envelope : EnvReading
  declared : EnvReading
  cases : List TestCase
  deriving FromJson, ToJson, DecidableEq

/-- The record of one trial and of the trusted checker's decision on it, in plan order.
* `nonce` is the 256-bit value the manager drew for this trial and sent with the case (64 hex
  digits).
* `commitment` is the timed reply the verdict is about (64 hex digits, or empty if there was none).
* `reveal` is `"ok"` iff the worker handed over its output within the size and time bounds.
* `accept` holds iff the nonce followed by the revealed bytes hashes to `commitment` and the bytes
  pass the spec's `check` against the stored reference output.
* `referenceAccept` holds iff the reference output passes the same `check` against itself.
* `input` and `reference` are the SHA-256 of the case payload and of the stored reference output the
  checker used. -/
structure Verdict where
  nonce : String
  commitment : String
  reveal : String
  accept : Bool
  referenceAccept : Bool
  input : String
  reference : String
  deriving FromJson, ToJson

/-- The manager's readings of the candidate clock around the reference phase: once the reference
record is complete, and when it releases the first trial. A reading that was never taken is absent. -/
structure ReferencePhase where
  done : Option Nat := none
  release : Option Nat := none
  deriving FromJson, ToJson

/-- Recorded evaluation archive written to `run-archive.json`. `isolation` is `"ok"` iff the
platform met the isolation preconditions; any other value names the missing one. `filesystemView` is
`"restricted"` iff every process that ran task code, reference or submitted, could read no process,
system or control-group state; any other value says why the view was not in force. `postReference`
holds, per case in plan order, the reference runs timed after the candidate trials. `postInputs`
holds the SHA-256 of each case payload the post-pass timed, `postManagerDigest` and
`checkManagerDigest` the SHA-256 of the driver and spec the post-pass and the checker loaded, and
`checkArtifact` the artifact digest the checker recomputed after the trials. `environment`
holds, for `n` cases, the `2n + 3` envelope readings that follow `plan.envelope`: at the end of the
reference phase, at the start and at the end of every trial, and at the start and at the end of the
post-pass. `vetoTestsPassed` is false in the archive the manager writes before the veto
tests start and holds their result in the one it writes after them. -/
structure RunArchive where
  plan : EvaluationPlan
  isolation : String
  filesystemView : String
  referencePhase : ReferencePhase
  trialEvents : List (List String)
  postReference : List (List ReferenceRun)
  postInputs : List String
  postManagerDigest : String
  checkManagerDigest : String
  checkArtifact : String
  environment : List EnvReading
  verdicts : List Verdict
  vetoTestsPassed : Bool
  deriving FromJson, ToJson

/-- A commitment or digest as the newline-terminated reply frame the protocol records. -/
def replyFrame (hex : String) : Bytes := ascii (hex ++ "\n")

/-- A SHA-256 digest or a 256-bit nonce in the form every record uses: 64 lowercase hex digits. -/
def isDigest (s : String) : Bool :=
  s.length == 64 && s.toList.all fun c => c.isDigit || ('a' ≤ c && c ≤ 'f')

/-- The task the archive certifies. A case is identified by the digest of its payload, which is also
what the transcript records as disclosed. A candidate reply is correct for a case iff the checker
recorded an accepting verdict for exactly that commitment on that case, after a complete reveal,
and the payload and reference output the checker used hash to the plan's digests. -/
def EvaluationPlan.toTask (p : EvaluationPlan) (verdicts : List Verdict) : Task where
  generateInput := id
  isCorrect x y := (p.cases.zip verdicts).any fun (c, v) =>
    ascii c.input == x && replyFrame v.commitment == y && v.reveal == "ok" && v.accept &&
      v.input == c.input && v.reference == c.referenceDigest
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
trials and its runs after them. -/
def caseSpecs : List TestCase → List (List ReferenceRun) → List CaseSpec
  | [], _ => []
  | c :: cs, post =>
    ⟨ascii c.input, ⟨c.referenceRuns, post.headD [], replyFrame c.referenceDigest⟩⟩ ::
      caseSpecs cs post.tail

def EvaluationPlan.toManifest (p : EvaluationPlan) (post : List (List ReferenceRun)) :
    EvaluationManifest where
  runId := ascii p.runId
  policy := ⟨ascii p.schema, p.deadlineNs, p.clock⟩
  checkerVersion := ascii "commit-reveal/2"
  ruleId := p.ruleId
  candidateArtifact := ascii p.candidateArtifact
  referenceArtifact := ascii p.referenceVersion
  candidateClock := ascii p.candidateClock
  referenceClock := ascii p.referenceClock
  referenceClockModel := p.clock
  cases := caseSpecs p.cases post

def EvaluationPlan.toEvaluator (p : EvaluationPlan) (verdicts : List Verdict) : Evaluator Nat :=
  ⟨ascii "certified-timing/3", ascii "commit-reveal/2", p.ruleId, p.toTask verdicts, fun _ => p.score⟩

def RunArchive.toBundle (a : RunArchive) (p : EvaluationPlan) : EvaluationBundle :=
  ⟨a.plan.toManifest a.postReference, a.trialEvents.map fun lines =>
    runProtocol (p.toTask a.verdicts) [] (lines.map fun s => PlatformReply.parse ((ascii s).splitOn 32))⟩

/-- The certified timing score of an archive before any veto. -/
def RunArchive.timingPayout (a : RunArchive) (p : EvaluationPlan) : Nat :=
  payout 0 (p.toEvaluator a.verdicts) (p.toManifest a.postReference) (a.toBundle p)

/-- The hardware-constraint check: the archive holds its `2n + 3` envelope readings, every one equals
the plan's field by field, unreadable fields included, and every reading meets the declared envelope. -/
def RunArchive.environmentStable (a : RunArchive) (p : EvaluationPlan) : Bool :=
  a.environment.length == 2 * p.cases.length + 3 &&
    (p.envelope :: a.environment).all fun r => r == p.envelope && p.declared.meets r

/-- `environmentStable` holds exactly when no reading is missing or extra, every reading equals the
plan's, and the plan's reading and every later one meet the declaration. -/
theorem environmentStable_iff (p : EvaluationPlan) (a : RunArchive) :
    a.environmentStable p = true ↔
      a.environment.length = 2 * p.cases.length + 3 ∧ (∀ r ∈ a.environment, r = p.envelope) ∧
        ∀ r ∈ p.envelope :: a.environment, p.declared.meets r = true := by
  simp only [RunArchive.environmentStable, Bool.and_eq_true, beq_iff_eq, List.all_eq_true,
    List.mem_cons, forall_eq_or_imp, true_and]
  exact ⟨fun ⟨hLen, hPlan, hAll⟩ => ⟨hLen, fun r hr => (hAll r hr).1, hPlan, fun r hr => (hAll r hr).2⟩,
    fun ⟨hLen, hEq, hPlan, hMeets⟩ => ⟨hLen, hPlan, fun r hr => ⟨hEq r hr, hMeets r hr⟩⟩⟩

/-- Every trial has its own well-formed nonce: no commitment can be reused across trials. -/
def RunArchive.noncesFresh (a : RunArchive) : Bool :=
  a.verdicts.all (isDigest ·.nonce) && decide (a.verdicts.map (·.nonce)).Nodup

/-- Every trusted process that ran after the plan was fixed loaded what the plan commits to: the
post-pass and the checker ran the planned driver and spec, the post-pass timed the planned cases,
and the artifact directory still hashes to the planned digest after the trials. The per-case
payload and reference output of the checker are compared in `EvaluationPlan.toTask`. -/
def RunArchive.reloadsMatch (a : RunArchive) (p : EvaluationPlan) : Bool :=
  decide (a.postManagerDigest = p.managerDigest ∧ a.checkManagerDigest = p.managerDigest ∧
    a.checkArtifact = p.candidateArtifact ∧ a.postInputs = p.cases.map TestCase.input)

/-- The reference phase kept the schedule the plan fixes from its anchor: the reference record was
complete by `anchor + W + B`, and the first trial was released at `anchor + 2W + B` or later. A
missing reading breaks the schedule. -/
def RunArchive.referenceWindowHeld (a : RunArchive) (p : EvaluationPlan) : Bool :=
  match p.anchor, a.referencePhase.done, a.referencePhase.release with
  | some anchor, some done, some release =>
    decide (done ≤ anchor + (p.settleMs + p.referenceBudgetMs) * 1000000 ∧
      anchor + (2 * p.settleMs + p.referenceBudgetMs) * 1000000 ≤ release)
  | _, _, _ => false

/-- The level of the certificate an archive is (decision D9): full iff every process that ran task
code had the restricted file-system view, and timing-only otherwise. A timing-only certificate
carries no guessing guarantee. -/
def RunArchive.certificateLevel (a : RunArchive) : String :=
  if a.filesystemView = "restricted" then "full" else "timing only"

/-- Conditions that can only withhold the timing reward: the correctness test suite passed, the
platform isolated the worker, the archive carries exactly the expected plan, the plan names a known
rule, case inputs are distinct, every case has a reference run timed after the trials and at least
two timed before them, the clock granularity is at least one tick, the file-system view was
restricted unless the plan allows a timing-only certificate, the resource envelope did not change
and met its declaration, every trial has a fresh nonce, every reloaded input matches the plan, and
the reference phase kept its schedule. -/
def RunArchive.admissible (a : RunArchive) (p : EvaluationPlan) : Bool :=
  decide (a.vetoTestsPassed ∧ a.isolation = "ok" ∧ a.plan = p ∧
    (p.rule = "speedup" ∨ p.rule = "deadline") ∧ (p.cases.map TestCase.input).Nodup ∧
    a.postReference.length = p.cases.length ∧ [] ∉ a.postReference ∧
    (∀ c ∈ p.cases, 2 ≤ c.referenceRuns.length) ∧ 1 ≤ p.clockGranularityNs ∧
    (p.allowTimingOnly = true ∨ a.filesystemView = "restricted")) &&
    a.environmentStable p && a.noncesFresh && a.reloadsMatch p && a.referenceWindowHeld p

/-- What every admissible archive gives the evaluation: the expected plan, distinct case inputs, a
post-pass run for every case and two runs before the trials. -/
theorem RunArchive.admissible_core {a : RunArchive} {p : EvaluationPlan} (h : a.admissible p = true) :
    a.plan = p ∧ (p.cases.map TestCase.input).Nodup ∧ [] ∉ a.postReference ∧
      ∀ c ∈ p.cases, 2 ≤ c.referenceRuns.length := by
  simp only [RunArchive.admissible, Bool.and_eq_true, decide_eq_true_eq] at h
  obtain ⟨⟨⟨⟨⟨-, -, hPlan, -, hInputs, -, hPost, hRuns, -⟩, -⟩, -⟩, -⟩, -⟩ := h
  exact ⟨hPlan, hInputs, hPost, hRuns⟩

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
          a.postReference.length = p.cases.length ∧ [] ∉ a.postReference ∧
          (∀ c ∈ p.cases, 2 ≤ c.referenceRuns.length) ∧ 1 ≤ p.clockGranularityNs ∧
          (p.allowTimingOnly = true ∨ a.filesystemView = "restricted")) &&
          a.environmentStable p && a.noncesFresh && a.reloadsMatch p &&
          a.referenceWindowHeld p) := rfl

/-- **Fail closed:** an archive recorded without isolation pays 0, whatever else it contains. -/
theorem unisolated_pays_zero (p : EvaluationPlan) (a : RunArchive) (h : a.isolation ≠ "ok") :
    verifyRun p a = 0 := by
  simp [verifyRun, withVeto, RunArchive.admissible, h]

/-- A recorded change of the resource envelope pays 0, whatever else the archive contains: a missing
or extra reading, or one reading that differs from the plan's in any field. -/
theorem changed_environment_pays_zero (p : EvaluationPlan) (a : RunArchive)
    (h : a.environment.length ≠ 2 * p.cases.length + 3 ∨ ∃ r ∈ a.environment, r ≠ p.envelope) :
    verifyRun p a = 0 := by
  have hStable : a.environmentStable p = false := by
    cases hs : a.environmentStable p with
    | false => rfl
    | true =>
      obtain ⟨hLen, hEq, _⟩ := (environmentStable_iff p a).mp hs
      exact h.elim (fun hne => absurd hLen hne) fun ⟨r, hr, hne⟩ => absurd (hEq r hr) hne
  simp [verifyRun, withVeto, RunArchive.admissible, hStable]

/-- **Declared envelope (D1):** if any reading of the run, the plan's included, holds in a declared
field a value other than the declared one, or `"unreadable"`, the archive pays 0. -/
theorem unmet_declaration_pays_zero (p : EvaluationPlan) (a : RunArchive) (r : EnvReading)
    (hr : r ∈ p.envelope :: a.environment) (declared read : String)
    (hField : (declared, read) ∈ p.declared.fields.zip r.fields) (hDeclared : declared ≠ "")
    (hUnmet : read ≠ declared ∨ read = "unreadable") : verifyRun p a = 0 := by
  have hStable : a.environmentStable p = false := by
    cases hs : a.environmentStable p with
    | false => rfl
    | true =>
      have hMeets := ((environmentStable_iff p a).mp hs).2.2 r hr
      simp only [EnvReading.meets, List.all_eq_true] at hMeets
      have := hMeets _ hField
      simp [hDeclared] at this
      exact hUnmet.elim (fun hne => absurd this.1 hne) fun he => absurd he this.2
  simp [verifyRun, withVeto, RunArchive.admissible, hStable]

/-- **Nonce per trial (M1):** an archive in which two trials share a nonce, or a nonce is not 64 hex
digits, pays 0. -/
theorem reused_nonce_pays_zero (p : EvaluationPlan) (a : RunArchive)
    (h : a.noncesFresh = false) : verifyRun p a = 0 := by
  simp [verifyRun, withVeto, RunArchive.admissible, h]

/-- **Reload binding:** if the post-pass or the checker loaded a driver, spec, case or artifact whose
digest differs from the plan's, the archive pays 0. -/
theorem reload_mismatch_pays_zero (p : EvaluationPlan) (a : RunArchive)
    (h : a.reloadsMatch p = false) : verifyRun p a = 0 := by
  simp [verifyRun, withVeto, RunArchive.admissible, h]

/-- The schedule check holds exactly when the three readings exist and keep the plan's instants. -/
theorem referenceWindowHeld_iff (p : EvaluationPlan) (a : RunArchive) :
    a.referenceWindowHeld p = true ↔ ∃ anchor done release,
      p.anchor = some anchor ∧ a.referencePhase.done = some done ∧
      a.referencePhase.release = some release ∧
      done ≤ anchor + (p.settleMs + p.referenceBudgetMs) * 1000000 ∧
      anchor + (2 * p.settleMs + p.referenceBudgetMs) * 1000000 ≤ release := by
  unfold RunArchive.referenceWindowHeld
  split
  · rename_i anchor done release hAnchor hDone hRelease
    simp [hAnchor, hDone, hRelease]
  · rename_i hMissing
    constructor
    · intro h; cases h
    · rintro ⟨anchor, done, release, hAnchor, hDone, hRelease, -⟩
      exact absurd hRelease (hMissing anchor done release hAnchor hDone)

/-- **Fixed schedule of the reference phase (M2):** an archive whose reference record was completed
after `anchor + W + B`, whose first trial was released before `anchor + 2W + B`, or which lacks one
of the three readings, pays 0. -/
theorem open_reference_window_pays_zero (p : EvaluationPlan) (a : RunArchive)
    (h : a.referenceWindowHeld p = false) : verifyRun p a = 0 := by
  simp [verifyRun, withVeto, RunArchive.admissible, h]

/-- **Parameters (M7):** a plan with a case timed fewer than twice before the trials, or with a
clock granularity of 0, pays 0. -/
theorem weak_parameters_pay_zero (p : EvaluationPlan) (a : RunArchive)
    (h : (∃ c ∈ p.cases, c.referenceRuns.length < 2) ∨ p.clockGranularityNs = 0) :
    verifyRun p a = 0 := by
  have hAdmissible : a.admissible p = false := by
    cases hAdm : a.admissible p with
    | false => rfl
    | true =>
      simp only [RunArchive.admissible, Bool.and_eq_true, decide_eq_true_eq] at hAdm
      obtain ⟨⟨⟨⟨⟨-, -, -, -, -, -, -, hRuns, hGranularity, -⟩, -⟩, -⟩, -⟩, -⟩ := hAdm
      rcases h with ⟨c, hc, hFew⟩ | hZero
      · exact absurd (hRuns c hc) (by omega)
      · omega
  simp [verifyRun, withVeto, hAdmissible]

/-- **Strict certificate level (D9):** unless the plan allows a timing-only certificate, an archive
of a run whose file-system view was not restricted pays 0. -/
theorem unrestricted_view_pays_zero (p : EvaluationPlan) (a : RunArchive)
    (hStrict : p.allowTimingOnly = false) (hView : a.filesystemView ≠ "restricted") :
    verifyRun p a = 0 := by
  simp [verifyRun, withVeto, RunArchive.admissible, hStrict, hView]

/-- A paid archive of a plan that does not allow timing-only certificates is a full certificate. -/
theorem paid_strict_archive_is_full (p : EvaluationPlan) (a : RunArchive)
    (hStrict : p.allowTimingOnly = false) (hPaid : verifyRun p a ≠ 0) :
    a.certificateLevel = "full" := by
  have hView : a.filesystemView = "restricted" :=
    Decidable.byContradiction fun h => hPaid (unrestricted_view_pays_zero p a hStrict h)
  simp [RunArchive.certificateLevel, hView]

/-- **The veto can only lower the payout (M5).** The veto tests run after the timing payout is fixed
and enter the verdict through one bit, so no archive pays more than its timing payout. -/
theorem veto_only_lowers (p : EvaluationPlan) (a : RunArchive) :
    verifyRun p a ≤ a.timingPayout p := by
  unfold verifyRun withVeto
  split
  · exact Nat.le_refl _
  · exact Nat.zero_le _

/-- The timing payout is fixed by the archive the manager writes before the veto tests start: the
veto bit does not enter it. -/
theorem veto_bit_leaves_timing_payout (p : EvaluationPlan) (a : RunArchive) (bit : Bool) :
    { a with vetoTestsPassed := bit }.timingPayout p = a.timingPayout p := rfl

/-- An archive whose veto bit is unset pays 0. This is the archive on disk while the veto tests run. -/
theorem unset_veto_pays_zero (p : EvaluationPlan) (a : RunArchive)
    (h : a.vetoTestsPassed = false) : verifyRun p a = 0 := by
  simp [verifyRun, withVeto, RunArchive.admissible, h]

/-- If the timing check earns 0, passing correctness tests can never raise the final payout. -/
theorem failed_timing_pays_zero (p : EvaluationPlan) (a : RunArchive)
    (hFailed : payout 0 (p.toEvaluator a.verdicts) (p.toManifest a.postReference) (a.toBundle p) = 0) :
    verifyRun p a = 0 := by
  simp [verifyRun_uses_veto, withVeto, hFailed]

/-- **Unbounded candidate time (`U_i = ∞`):** an archive with a trial whose transcript yields no
stop reading pays 0 under either rule, whatever the other trials did. -/
theorem missing_stop_reading_pays_zero (p : EvaluationPlan) (a : RunArchive)
    (h : ∃ lines ∈ a.trialEvents, ∀ clk t, Event.stopClock clk t ∉
      runProtocol (p.toTask a.verdicts) []
        (lines.map fun s => PlatformReply.parse ((ascii s).splitOn 32))) :
    verifyRun p a = 0 := by
  obtain ⟨lines, hLines, hNone⟩ := h
  exact failed_timing_pays_zero p a
    (missing_stop_reading_pays_floor 0 ⟨_, List.mem_map.2 ⟨lines, hLines, rfl⟩, hNone⟩)

private theorem caseSpecs_extends (cs : List TestCase) (post : List (List ReferenceRun)) :
    Pointwise CaseSpec.Extends (caseSpecs cs []) (caseSpecs cs post) := by
  induction cs generalizing post with
  | nil => exact .nil
  | cons c cs ih => exact .cons ⟨rfl, rfl, rfl, post.headD [], rfl⟩ (ih _)

/-- **The post-pass can only lower the payout.** Whatever reference runs an archive records after
the trials, its timing score is at most the score of the same archive without them. -/
theorem post_pass_only_lowers (p : EvaluationPlan) (a : RunArchive) (hPlan : a.plan = p) :
    a.timingPayout p ≤ { a with postReference := [] }.timingPayout p := by
  subst hPlan
  exact extra_reference_runs_only_lower (E := a.plan.toEvaluator a.verdicts)
    (m := a.plan.toManifest []) 0 Nat.zero_le _ a.plan.score_monotone
    (caseSpecs_extends a.plan.cases a.postReference)

/-- Soundness of the verdict on a decoded archive: under faithful reference and candidate
observation, `verifyRun` never pays more than the reward earned under the plan's rule on the
underlying executions, with correctness read from the archive's verdict record. `refs` holds, per
case, the executions of the plan's runs before the trials, and the earned reward charges the
reference the least of their true durations. -/
theorem verifyRun_sound (p : EvaluationPlan) (a : RunArchive)
    (states : List ExecutionState) (refs : List (List ReferenceExecution))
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
hardware-constraint veto (`withHardwareConstraint_sound`). The platform assumption `hEnv` is stated
on the record itself: if `2n + 3` readings that all equal the plan's and meet the declaration imply
that the envelope really was `unchanged`, `verifyRun` pays at most the reward earned in an unchanged
envelope, and 0 otherwise. -/
theorem verifyRun_sound_in_envelope (p : EvaluationPlan) (a : RunArchive)
    (states : List ExecutionState) (refs : List (List ReferenceExecution)) (unchanged : Bool)
    (hEnv : a.environment.length = 2 * p.cases.length + 3 → (∀ r ∈ a.environment, r = p.envelope) →
      (∀ r ∈ p.envelope :: a.environment, p.declared.meets r = true) → unchanged = true)
    (hRefs : Pointwise (FaithfulReference (p.toTask a.verdicts) (p.toManifest a.postReference))
      (p.toManifest a.postReference).cases refs)
    (hCand : FaithfulCandidate (p.toEvaluator a.verdicts) (p.toManifest a.postReference)
      (a.toBundle p) states) :
    verifyRun p a ≤
      withVeto 0 (earnedReward 0 (p.toEvaluator a.verdicts) (p.toManifest a.postReference) refs states)
        unchanged :=
  withHardwareConstraint_sound (a.admissible p) unchanged
    (fun h => by
      have hStable : a.environmentStable p = true := by
        simp only [RunArchive.admissible, Bool.and_eq_true] at h; simp [h]
      obtain ⟨hLen, hEq, hMeets⟩ := (environmentStable_iff p a).mp hStable
      exact hEnv hLen hEq hMeets)
    (timing_guarantee 0 Nat.zero_le p.score_monotone hCand hRefs)

/-- **The continuous score is sound:** under faithful observation the certified speedup never
exceeds the same quantity computed on the true reference and candidate durations. -/
theorem certifiedSpeedupMilli_sound (p : EvaluationPlan) (a : RunArchive)
    (states : List ExecutionState) (refs : List (List ReferenceExecution))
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
    (states : List ExecutionState) (refs : List (List ReferenceExecution))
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

/-! ## Factorization of the Payout -/

/-- What the payout reads of an archive besides the plan, which holds the reference record: the
post-pass readings, the candidate record (the transcripts and the verdict records), the configuration
readings and the test bit. -/
structure Projections where
  postReference : List (List ReferenceRun)
  trialEvents : List (List String)
  verdicts : List Verdict
  environment : List EnvReading
  vetoTestsPassed : Bool

def RunArchive.projections (a : RunArchive) : Projections :=
  ⟨a.postReference, a.trialEvents, a.verdicts, a.environment, a.vetoTestsPassed⟩

/-- The record checks on the fields outside the projections: isolation, the plan the archive names,
the file-system view, the reloaded digests and inputs, and the schedule of the reference phase. -/
def RunArchive.gate (a : RunArchive) (p : EvaluationPlan) : Bool :=
  decide (a.isolation = "ok" ∧ a.plan = p ∧
    (p.allowTimingOnly = true ∨ a.filesystemView = "restricted")) &&
    a.reloadsMatch p && a.referenceWindowHeld p

/-- The archive that holds the given projections and, in every other field, a value that passes the
plan's record checks whenever some value does. -/
def Projections.archive (π : Projections) (p : EvaluationPlan) : RunArchive where
  plan := p
  isolation := "ok"
  filesystemView := "restricted"
  referencePhase := ⟨p.anchor, p.anchor.map (· + (2 * p.settleMs + p.referenceBudgetMs) * 1000000)⟩
  trialEvents := π.trialEvents
  postReference := π.postReference
  postInputs := p.cases.map TestCase.input
  postManagerDigest := p.managerDigest
  checkManagerDigest := p.managerDigest
  checkArtifact := p.candidateArtifact
  environment := π.environment
  verdicts := π.verdicts
  vetoTestsPassed := π.vetoTestsPassed

/-- The payout as a function of the plan and the projections alone. -/
def factoredPayout (p : EvaluationPlan) (π : Projections) : Nat :=
  verifyRun p (π.archive p)

/-- **Factorization.** The payout of an archive is a function of the plan and of the projections
when the fields outside them pass their record checks, and it is 0 otherwise. -/
theorem payout_factors (p : EvaluationPlan) (a : RunArchive) :
    verifyRun p a = if a.gate p then factoredPayout p a.projections else 0 := by
  unfold factoredPayout verifyRun withVeto
  by_cases hGate : a.gate p = true
  · simp only [hGate, ↓reduceIte]
    simp only [RunArchive.gate, Bool.and_eq_true, decide_eq_true_eq] at hGate
    obtain ⟨⟨⟨hIso, hPlan, hView⟩, hReload⟩, hWindow⟩ := hGate
    have hWindow' : (a.projections.archive p).referenceWindowHeld p = true := by
      unfold RunArchive.referenceWindowHeld at hWindow ⊢
      cases hAnchor : p.anchor with
      | none => simp [hAnchor] at hWindow
      | some anchor => simp [Projections.archive, hAnchor]
    have hReload' : (a.projections.archive p).reloadsMatch p = true := by
      simp [RunArchive.reloadsMatch, Projections.archive]
    have hAdmissible : (a.projections.archive p).admissible p = a.admissible p := by
      rw [Bool.eq_iff_iff]
      unfold RunArchive.admissible
      rw [hWindow', hReload', hWindow, hReload]
      simp [hIso, hPlan, hView, Projections.archive, RunArchive.projections,
        RunArchive.environmentStable, RunArchive.noncesFresh]
      intros
      exact decide_eq_true_iff
    have hPayout : (a.projections.archive p).timingPayout p = a.timingPayout p := by
      simp [RunArchive.timingPayout, RunArchive.toBundle, Projections.archive, RunArchive.projections,
        hPlan]
    rw [hAdmissible, hPayout]
  · have hAdmissible : a.admissible p = false := by
      rw [Bool.eq_false_iff]
      intro h
      apply hGate
      simp only [RunArchive.admissible, Bool.and_eq_true, decide_eq_true_eq] at h
      obtain ⟨⟨⟨⟨⟨-, hIso, hPlan, -, -, -, -, -, -, hView⟩, -⟩, -⟩, hReload⟩, hWindow⟩ := h
      simp [RunArchive.gate, hIso, hPlan, hView, hReload, hWindow]
    simp [hGate, hAdmissible]

/-- **Fields outside the projections cannot raise the payout.** -/
theorem outside_fields_only_lower (p : EvaluationPlan) (a : RunArchive) :
    verifyRun p a ≤ factoredPayout p a.projections := by
  rw [payout_factors]
  split
  · exact Nat.le_refl _
  · exact Nat.zero_le _

#print axioms payout_factors
#print axioms outside_fields_only_lower
#print axioms verifyRun_uses_veto
#print axioms unisolated_pays_zero
#print axioms environmentStable_iff
#print axioms changed_environment_pays_zero
#print axioms unmet_declaration_pays_zero
#print axioms reused_nonce_pays_zero
#print axioms reload_mismatch_pays_zero
#print axioms open_reference_window_pays_zero
#print axioms weak_parameters_pay_zero
#print axioms referenceWindowHeld_iff
#print axioms unrestricted_view_pays_zero
#print axioms paid_strict_archive_is_full
#print axioms missing_stop_reading_pays_zero
#print axioms veto_only_lowers
#print axioms veto_bit_leaves_timing_payout
#print axioms unset_veto_pays_zero
#print axioms failed_timing_pays_zero
#print axioms verifyRun_sound_in_envelope
#print axioms certifiedSpeedupMilli_sound
#print axioms post_pass_only_lowers
#print axioms verifyRun_sound
#print axioms deadline_archive_sound
#print axioms verifier_sound

end CertifiedTiming.Verifier
