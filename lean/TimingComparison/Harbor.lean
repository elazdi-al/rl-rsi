import TimingComparison
import Lean.Data.Json

namespace TimingComparison.Harbor
open Receipt Lean

structure Case where
  nonce : String
  input : String
  answer : String
  first : Nat
  last : Nat
  deriving FromJson, DecidableEq

structure Plan where
  schema : String
  campaign : String
  consumer : String
  artifact : String
  runtime : String
  clock : String
  referenceClock : String
  checkerSource : String
  checkerBuild : String
  allowance : Nat
  threshold : Nat
  denominator : Nat
  cases : List Case
  deriving FromJson, DecidableEq

structure Archive where
  plan : Plan
  trials : List (List String)
  otherTests : Bool
  deriving FromJson

def Plan.task (p : Plan) : Task where
  gen n := ((p.cases.find? (fun c => ascii c.nonce == n)).map (ascii ·.input)).getD []
  correct x y := p.cases.any fun c => ascii c.input == x && ascii c.answer == y

def Plan.manifest (p : Plan) : Manifest where
  campaign := ascii p.campaign
  policy := ⟨ascii p.schema, 0, p.allowance⟩
  checkerVersion := ascii "graph-answer/1"
  ruleId := ascii ("geomean/" ++ toString p.threshold ++ "/" ++ toString p.denominator)
  referenceMode := .measured
  candidateArtifact := ascii p.artifact
  referenceArtifact := ascii p.runtime
  candidateClock := ascii p.clock
  referenceClock := ascii p.referenceClock
  referenceAllowance := p.allowance
  slots := p.cases.map fun c => ⟨ascii c.nonce, .measured c.first c.last (ascii c.answer)⟩

def Plan.grader (p : Plan) : Grader Nat :=
  ⟨ascii "vf2-wire/1", ascii "graph-answer/1", p.manifest.ruleId, .measured, p.task,
    fun _ => geoPass p.threshold p.denominator⟩

def Archive.bundle (a : Archive) (p : Plan) : Bundle :=
  ⟨a.plan.manifest, a.trials.map fun rs =>
    drive p.task [] (rs.map fun s => Result.parse ((ascii s).splitOn 32))⟩

/-- The ordinary Harbor test verdict is a veto. The trusted job configuration supplies
the expected plan separately from the authenticated archive. -/
def payout (p : Plan) (a : Archive) : Nat :=
  if a.otherTests ∧ a.plan = p ∧ (p.cases.map Case.input).Nodup then
    reward 0 p.grader p.manifest (a.bundle p)
  else 0

def decode (s : String) (α : Type) [FromJson α] := (Json.parse s >>= fromJson? (α := α)).toOption

def gradeFiles (p : Plan) (raw : String) : Nat :=
  ((decode raw Archive).map (payout p)).getD 0

/-- The function invoked on the authenticated archive by the host plugin. An arbitrary
verdict from the other tests can only reduce the earned timing reward. -/
theorem harbor_payout_sound (p : Plan) (raw : String) (ws : List World) (rs : List ReferenceRun)
    (refs : Pointwise (ReferenceOrigin p.task p.manifest) p.manifest.slots rs)
    (auth : ∀ a, decode raw Archive = some a → CandidateOrigin p.grader p.manifest (a.bundle p) ws) :
    gradeFiles p raw ≤ idealReward 0 p.grader p.manifest rs ws := by
  unfold gradeFiles
  cases h : decode raw Archive with
  | none => exact Nat.zero_le _
  | some a =>
    change payout p a ≤ _
    unfold payout
    split
    · exact reward_le_ideal 0 Nat.zero_le (geometric_monotone p.threshold p.denominator) (auth a h) refs
    · exact Nat.zero_le _

#print axioms harbor_payout_sound
end TimingComparison.Harbor
