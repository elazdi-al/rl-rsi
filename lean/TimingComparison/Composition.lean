import TimingComparison.Harbor

namespace TimingComparison

/-- The composition rule for attaching an independently proved timing score to another
test suite. The suite can withhold the score. Its own positive reward cannot add to it. -/
def gated {α : Type} (minimum timing : α) (otherTests : Bool) : α :=
  if otherTests then timing else minimum

theorem gated_sound {α : Type} [LE α] {minimum timing actual : α} (otherTests : Bool)
    (floor : minimum ≤ actual) (meter : timing ≤ actual) :
    gated minimum timing otherTests ≤ actual := by
  cases otherTests <;> assumption

/-- A task can require both elapsed time and hardware eligibility. The hardware
observer must independently establish that its acceptance implies eligibility. -/
theorem resource_gated_sound (observed eligible : Bool) {timing actual : Nat}
    (hardware : observed = true → eligible = true) (meter : timing ≤ actual) :
    gated 0 timing observed ≤ gated 0 actual eligible := by
  cases observed <;> cases eligible <;> simp_all [gated]

/-- Relates the executable VF2 adapter to the generic composition rule even when the
other suite supplies any Boolean result or the manifest has been substituted. -/
theorem harbor_uses_gate (p : Harbor.Plan) (a : Harbor.Archive) :
    Harbor.payout p a = gated 0 (reward 0 p.grader p.manifest (a.bundle p))
      (decide (a.otherTests ∧ a.plan = p ∧ (p.cases.map Harbor.Case.input).Nodup)) := by
  simp [Harbor.payout, gated]

theorem failed_timing_never_pays (p : Harbor.Plan) (a : Harbor.Archive)
    (failed : reward 0 p.grader p.manifest (a.bundle p) = 0) : Harbor.payout p a = 0 := by
  simp [harbor_uses_gate, gated, failed]

/-- Mere membership in a suite is insufficient: a passing test contributes positive
partial credit to an additive reward even when the timing test earned zero. -/
example : (0 : Nat) < 0 + 1 := by decide

#print axioms gated_sound
#print axioms resource_gated_sound
#print axioms harbor_uses_gate
#print axioms failed_timing_never_pays
end TimingComparison
