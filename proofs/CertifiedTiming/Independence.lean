import CertifiedTiming.Verifier

/-!
# Reference independence and envelope uniformity

We compare admitted artifacts at the same fixed budget and random tape.
The envelope result requires truthful endpoints and stability on every
supplied stretch. The caller must supply all relevant stretches.
-/

namespace CertifiedTiming.Independence
open CertifiedTiming CertifiedTiming.Verifier

/-! ## Reference Independence (Brief Theorem 7) -/

/-- The pre-trial reference outcome produced by Step 2: the drawn cases, the reference record,
the true reference durations `t_ref`, and whether the evaluation reached Step 3. -/
structure ReferenceOutcome (Case Rec : Type) where
  cases : List Case
  record : Rec
  refTimes : List Nat
  reachesStep3 : Bool
  deriving DecidableEq, Repr

/-- Abstract model of Steps 0–2 of the protocol parametrized by the host state and random tape. -/
structure PreTrialSystem (HostState Tape Case Rec : Type) where
  /-- Maximum admissible artifact length `a_max`. -/
  maxArtifactBytes : Nat
  /-- Whether Step 0 preconditions passed (depends only on the platform, not on the artifact). -/
  preconditionsOk : Bool
  /-- Host state reached at the end of Step 1's settle period `W`, after receiving and hashing `a`. -/
  postSettleState : Bytes → HostState
  /-- Deterministic Step 2 execution given the budget `B`, the post-settle host state, and the
  random tape of the draws and host. Reads no bytes of the submitted artifact. -/
  runStep2 : Nat → HostState → Tape → ReferenceOutcome Case Rec

/-- Step 1 admissibility predicate: artifact is non-empty and within `a_max` bytes. -/
def PreTrialSystem.admits {H T C R : Type} (sys : PreTrialSystem H T C R) (a : Bytes) : Bool :=
  decide (0 < a.length ∧ a.length ≤ sys.maxArtifactBytes)

/-- **Assumption A5(a) (Fresh and quiet host after the settle period):**
For any two admissible artifacts (at most `a_max` bytes), the post-settle host state on which
Step 2 durations and outputs depend is identical. -/
def PostSettleIndependent {H T C R : Type} (sys : PreTrialSystem H T C R) : Prop :=
  ∀ a₁ a₂, sys.admits a₁ = true → sys.admits a₂ = true →
    sys.postSettleState a₁ = sys.postSettleState a₂

/-- Outcome of Steps 0–2 on artifact `a`, budget `B`, and random tape `ω`. -/
def PreTrialSystem.outcome {H T C R : Type} (sys : PreTrialSystem H T C R)
    (a : Bytes) (B : Nat) (ω : T) : Option (ReferenceOutcome C R) :=
  if sys.preconditionsOk && sys.admits a then
    some (sys.runStep2 B (sys.postSettleState a) ω)
  else
    none

/-- **Theorem 7, pointwise form (Reference independence):**
Under A5(a), for any two artifacts admitted by Step 1, any fixed budget `B`, and any realization
`ω` of the random choices (A3), Steps 0–2 produce the exact same cases, reference record, reference
times, and step-3-reachability. -/
theorem reference_independence {H T C R : Type} {sys : PreTrialSystem H T C R}
    (hA5a : PostSettleIndependent sys) {a₁ a₂ : Bytes}
    (h₁ : sys.admits a₁ = true) (h₂ : sys.admits a₂ = true) (B : Nat) (ω : T) :
    sys.outcome a₁ B ω = sys.outcome a₂ B ω := by
  simp only [PreTrialSystem.outcome, h₁, h₂, Bool.and_true, hA5a a₁ a₂ h₁ h₂]

/-- **Theorem 7, distributional form over any finite sample space of random tapes:**
Every event `E` on the pre-trial outcome has the exact same count (hence probability) for any two
non-refused artifacts `a₁, a₂`, given the budget `B`. -/
theorem reference_distribution_independent {H T C R : Type} {sys : PreTrialSystem H T C R}
    (hA5a : PostSettleIndependent sys) {a₁ a₂ : Bytes}
    (h₁ : sys.admits a₁ = true) (h₂ : sys.admits a₂ = true) (B : Nat)
    (tapes : List T) (event : Option (ReferenceOutcome C R) → Bool) :
    tapes.countP (fun ω => event (sys.outcome a₁ B ω)) =
    tapes.countP (fun ω => event (sys.outcome a₂ B ω)) := by
  congr 1
  funext ω
  rw [reference_independence hA5a h₁ h₂ B ω]

/-- **Theorem 7, refused artifacts:**
An artifact refused by Step 1 (`admits a = false`, i.e., empty or exceeding `a_max`) produces no
reference outcome (evaluation stops before Step 2) and is paid 0 by `verifyRun` because the plan
carries no cases. -/
theorem refused_artifact_stops {H T C R : Type} {sys : PreTrialSystem H T C R} {a : Bytes}
    (hRef : sys.admits a = false) (B : Nat) (ω : T) :
    sys.outcome a B ω = none := by
  simp [PreTrialSystem.outcome, hRef]

theorem refused_plan_pays_zero (p : EvaluationPlan) (a : RunArchive) (hEmpty : p.cases = []) :
    verifyRun p a = 0 := by
  unfold verifyRun withVeto RunArchive.timingPayout payout evaluate
  split
  · simp [EvaluationPlan.toManifest, caseSpecs, hEmpty, guard, failure]
  · rfl

/-- Equal projections imply equal payout once both gates pass. Restricting the
physical channels through which the worker affects those projections is A1(b). -/
theorem adversary_three_channels (p : EvaluationPlan) (a₁ a₂ : RunArchive)
    (hGate₁ : a₁.gate p = true) (hGate₂ : a₂.gate p = true)
    (hProj : a₁.projections = a₂.projections) :
    verifyRun p a₁ = verifyRun p a₂ := by
  rw [payout_factors p a₁, payout_factors p a₂, hGate₁, hGate₂, hProj]

/-! ## Resource Envelope Uniformity (Brief Proposition 17) -/

/-- A stretch `[startInstant, endInstant]` bounded by two configuration readings `startReading` and
`endReading`, together with the true host configuration `configAt t` at every instant `t`. -/
structure Stretch where
  startInstant : Nat
  endInstant : Nat
  startReading : EnvReading
  endReading : EnvReading
  configAt : Nat → EnvReading

/-- **Assumption A5(b) + A1(b) on a stretch:**
1. Configuration readings return the true configuration in force at their instants.
2. No sandboxed process changes the configuration (A1(b)), and no setting is changed and restored
   within a stretch (A5(b)): if the start and end configurations both equal `E`, then the true
   configuration equals `E` at every instant inside `[startInstant, endInstant]`. -/
structure StretchStable (E : EnvReading) (s : Stretch) : Prop where
  truthfulStart : s.startReading = s.configAt s.startInstant
  truthfulEnd : s.endReading = s.configAt s.endInstant
  noTransientChange :
    s.configAt s.startInstant = E → s.configAt s.endInstant = E →
      ∀ t, s.startInstant ≤ t → t ≤ s.endInstant → s.configAt t = E

/-- Endpoint membership for any subset of the recorded stretches. -/
def StretchReadingsIn (p : EvaluationPlan) (a : RunArchive) (stretches : List Stretch) : Prop :=
  ∀ s ∈ stretches, s.startReading ∈ p.envelope :: a.environment ∧
    s.endReading ∈ p.envelope :: a.environment

/-- **Brief Proposition 17 (Envelope uniformity):**
Assume A1(b) and A5(b) on every stretch of the evaluation (`StretchStable p.envelope`).
If the verifier pays a positive reward (`0 < verifyRun p a`), then:
1. every recorded boundary reading meets the task's declared envelope `p.declared`;
2. the true configuration equals `p.envelope` throughout each supplied stretch. -/
theorem envelope_uniform_of_paid {p : EvaluationPlan} {a : RunArchive}
    {stretches : List Stretch}
    (hPaid : 0 < verifyRun p a)
    (hIn : StretchReadingsIn p a stretches)
    (hStable : ∀ s ∈ stretches, StretchStable p.envelope s) :
    (∀ r ∈ p.envelope :: a.environment, p.declared.meets r = true) ∧
    (∀ s ∈ stretches, ∀ t, s.startInstant ≤ t → t ≤ s.endInstant → s.configAt t = p.envelope) := by
  have hAdm : a.admissible p = true := by
    unfold verifyRun withVeto at hPaid
    cases h : a.admissible p
    · simp [h] at hPaid
    · rfl
  have hEnv : a.environmentStable p = true := by
    simp only [RunArchive.admissible, Bool.and_eq_true] at hAdm
    exact hAdm.1.1.1.2
  obtain ⟨-, hAllEq, hAllMeets⟩ := (environmentStable_iff p a).mp hEnv
  have hMemEq : ∀ r ∈ p.envelope :: a.environment, r = p.envelope := by
    intro r hr
    rcases List.mem_cons.1 hr with rfl | hr
    · rfl
    · exact hAllEq r hr
  refine ⟨hAllMeets, fun s hs t hLo hHi => ?_⟩
  obtain ⟨hStartMem, hEndMem⟩ := hIn s hs
  have hSt := hStable s hs
  have hS : s.configAt s.startInstant = p.envelope := hSt.truthfulStart.symm.trans (hMemEq _ hStartMem)
  have hE : s.configAt s.endInstant = p.envelope := hSt.truthfulEnd.symm.trans (hMemEq _ hEndMem)
  exact hSt.noTransientChange hS hE t hLo hHi

/-- Pair readings in archive order: pre-trial reference, each trial, post-pass.
Faithfully associating these pairs with physical intervals remains a platform obligation. -/
def boundaries (stretches : List Stretch) : List EnvReading :=
  stretches.flatMap fun s => [s.startReading, s.endReading]

private theorem boundaries_length (ss : List Stretch) :
    (boundaries ss).length = 2 * ss.length := by
  induction ss with
  | nil => rfl
  | cons s ss ih =>
    simp [boundaries] at ih ⊢
    omega

/-- With exact pairing, a paid archive has one stretch per trial and two reference
stretches. Membership alone would also allow an empty list of stretches. -/
theorem schedule_uniform_of_paid {p : EvaluationPlan} {a : RunArchive} {ss : List Stretch}
    (hPaid : 0 < verifyRun p a)
    (hPairs : boundaries ss = p.envelope :: a.environment)
    (hStable : ∀ s ∈ ss, StretchStable p.envelope s) :
    ss.length = p.cases.length + 2 ∧
    (∀ r ∈ p.envelope :: a.environment, p.declared.meets r = true) ∧
    (∀ s ∈ ss, ∀ t, s.startInstant ≤ t → t ≤ s.endInstant → s.configAt t = p.envelope) := by
  have hIn : StretchReadingsIn p a ss := by
    intro s hs
    rw [← hPairs]
    exact ⟨List.mem_flatMap.mpr ⟨s, hs, by simp⟩, List.mem_flatMap.mpr ⟨s, hs, by simp⟩⟩
  refine ⟨?_, envelope_uniform_of_paid hPaid hIn hStable⟩
  have len := congrArg List.length hPairs
  rw [boundaries_length, List.length_cons] at len
  apply Classical.byContradiction
  intro bad
  have h := changed_environment_pays_zero p a (Or.inl (by omega))
  omega

#print axioms reference_independence
#print axioms reference_distribution_independent
#print axioms refused_artifact_stops
#print axioms refused_plan_pays_zero
#print axioms adversary_three_channels
#print axioms envelope_uniform_of_paid
#print axioms schedule_uniform_of_paid

end CertifiedTiming.Independence
