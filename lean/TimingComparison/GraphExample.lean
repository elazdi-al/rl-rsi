import TimingComparison

/-! A two-trial graph-isomorphism campaign using the VF2 speed gate. Each graph has
three vertices. Bits 0, 1 and 2 encode the undirected edges 01, 02 and 12.
The reply contains the images of vertices 0, 1 and 2 followed by a newline. -/

namespace TimingComparison.GraphExample
open Receipt

private def edge (mask u v : Nat) : Bool :=
  match min u v, max u v with
  | 0, 1 => mask.testBit 0
  | 0, 2 => mask.testBit 1
  | 1, 2 => mask.testBit 2
  | _, _ => false

def graphs : Task where
  gen nonce := if nonce == [1] then [5, 3] else [3, 6]
  correct input reply :=
    match input, reply with
    | [src, dst], [a, b, c, 10] =>
      decide (a < 3 ∧ b < 3 ∧ c < 3 ∧ a ≠ b ∧ a ≠ c ∧ b ≠ c) &&
        edge src 0 1 == edge dst a b && edge src 0 2 == edge dst a c &&
        edge src 1 2 == edge dst b c
    | _, _ => false

private def grader : Grader Nat :=
  ⟨ascii "three-vertex-iso", [1], ascii "geomean-5000", .measured, graphs, fun _ => geoPass 5000 1⟩

private def replyA : Bytes := [1, 0, 2, 10]
private def replyB : Bytes := [2, 1, 0, 10]

private def plan (baseline : Nat) : Manifest where
  campaign := [17]
  policy := ⟨grader.taskId, 1000, 0⟩
  checkerVersion := grader.checkerVersion
  ruleId := grader.ruleId
  referenceMode := .measured
  candidateArtifact := [11]
  referenceArtifact := [12]
  candidateClock := [21]
  referenceClock := [22]
  referenceAllowance := 0
  slots := [⟨[1], .measured 0 baseline replyA⟩, ⟨[2], .measured 0 baseline replyB⟩]

private def issued := plan 3000000

private def attempt (nonce : Bytes) : Attempt :=
  ⟨nonce, issued.candidateArtifact, issued.candidateClock⟩

private def submission (ticksA ticksB : Nat) : Bundle :=
  ⟨issued, [compliantLog graphs (attempt [1]) replyA 0 ticksA,
            compliantLog graphs (attempt [2]) replyB 0 ticksB]⟩

/-- Modeled protected calls on the same two inputs. The ten ticks after the last inner
sample belong to the call and are conservatively omitted from the reference credit. -/
private def reference (nonce reply : Bytes) : ReferenceRun where
  campaign := issued.campaign
  artifact := issued.referenceArtifact
  clock := issued.referenceClock
  nonce := nonce
  input := graphs.gen nonce
  reply := reply
  began := 0
  first := ⟨0, 0⟩
  last := ⟨3000000, 3000000⟩
  ended := 3000010

private def references := [reference [1] replyA, reference [2] replyB]

private def answers (a b : Nat) : List Measurement :=
  [⟨graphs.gen [1], replyA, true, a⟩, ⟨graphs.gen [2], replyB, true, b⟩]

private theorem clean_references : Pointwise (ReferenceOrigin graphs issued) issued.slots references := by
  apply Pointwise.cons
  · constructor <;> first | rfl | decide | (unfold Sample.Within; decide)
  apply Pointwise.cons
  · constructor <;> first | rfl | decide | (unfold Sample.Within; decide)
  exact .nil

/-- Every tested candidate duration is realized by an execution of the controller, with
arbitrary diagnostic messages from both workers. -/
private theorem candidate_runs (a b : Nat) (msgA msgB : Bytes) :
    ∃ ws : List World, CandidateOrigin grader issued (submission a b) ws ∧
      ws.map World.diag = [[msgA], [msgB]] ∧ ws.mapM (ideal graphs) = some (answers a b) := by
  obtain ⟨wa, hra, hlogA, hdiagA, hclkA, hidealA⟩ :=
    compliant_reachable graphs (attempt [1]) replyA msgA 0 a (by decide)
  obtain ⟨wb, hrb, hlogB, hdiagB, hclkB, hidealB⟩ :=
    compliant_reachable graphs (attempt [2]) replyB msgB 0 b (by decide)
  refine ⟨[wa, wb], ⟨?_, ?_, .cons hclkA (.cons hclkB .nil)⟩, ?_, ?_⟩
  · simp [submission, hlogA, hlogB]
  · intro w hw
    simp only [List.mem_cons, List.not_mem_nil, or_false] at hw
    rcases hw with rfl | rfl
    · exact hra
    · exact hrb
  · simp [hdiagA, hdiagB]
  · simp only [List.mapM_cons, hidealA, hidealB]
    rfl

/-- Both physical sides of the general theorem are inhabited. At 500 candidate ticks,
the certified and physical graph speedups both pass the 5,000× gate. -/
theorem honest_graph_campaign (msgA msgB : Bytes) :
    ∃ ws, CandidateOrigin grader issued (submission 500 500) ws ∧
      ws.map World.diag = [[msgA], [msgB]] ∧
      reward 0 grader issued (submission 500 500) = 1 ∧ idealReward 0 grader issued references ws = 1 := by
  obtain ⟨ws, origin, reports, _⟩ := candidate_runs 500 500 msgA msgB
  have pass : reward 0 grader issued (submission 500 500) = 1 := by decide +kernel
  have sound := reward_le_ideal 0 Nat.zero_le (geometric_monotone 5000 1) origin clean_references
  rw [pass] at sound
  refine ⟨ws, origin, reports, pass, ?_⟩
  have binary : idealReward 0 grader issued references ws ≤ 1 := by
    unfold idealReward
    split
    · cases ws.mapM (ideal grader.task) <;> simp [grader, geoPass]
      split <;> decide
    · decide
  omega

/-- Universal negative example. For the real 1,000-tick candidate executions, any
submitted archive and any worker timing claims receive zero through a sound opener. -/
theorem slow_graph_cannot_pass (msgA msgB : Bytes) :
    ∃ ws, CandidateOrigin grader issued (submission 1000 1000) ws ∧
      ws.map World.diag = [[msgA], [msgB]] ∧ idealReward 0 grader issued references ws = 0 ∧
      ∀ (openArchive : Manifest → Bytes → Option Bundle) (bytes : Bytes),
        (∀ b, openArchive issued bytes = some b → CandidateOrigin grader issued b ws) →
        archiveReward 0 grader issued openArchive bytes = 0 := by
  obtain ⟨ws, origin, reports, times⟩ := candidate_runs 1000 1000 msgA msgB
  have zero : idealReward 0 grader issued references ws = 0 := by
    unfold idealReward
    split
    · change ws.mapM (ideal grader.task) = some (answers 1000 1000) at times
      rw [times]
      decide +kernel
    · rfl
  refine ⟨ws, origin, reports, zero, ?_⟩
  intro openArchive bytes auth
  have bound := archive_reward_le_ideal 0 Nat.zero_le (geometric_monotone 5000 1)
    clean_references openArchive bytes auth
  rw [zero] at bound
  exact Nat.eq_zero_of_le_zero bound

/-- Raising the submitted baseline would flip a naive comparison. The issued campaign
rejects that substitution. Genuinely faster correct answers pass. -/
theorem baseline_substitution :
    certify grader issued (submission 1000 1000) = some 0 ∧
    certify grader (plan 6000000) { submission 1000 1000 with manifest := plan 6000000 } = some 1 ∧
    certify grader issued { submission 1000 1000 with manifest := plan 6000000 } = none ∧
    certify grader issued (submission 500 500) = some 1 := by decide +kernel

-- Exact boundary of the two-case geometric mean. One case is individually below 5,000×.
example : certify grader issued (submission 250 1440) = some 1 ∧
    certify grader issued (submission 250 1441) = some 0 := by decide +kernel

-- Missing, extra, swapped, duplicate and wrong-artifact receipts cannot select lucky trials.
private def records := (submission 500 500).records
private def duplicated := { issued with slots := issued.slots ++ issued.slots }

example : certify grader issued ⟨issued, records.take 1⟩ = none ∧
    certify grader issued ⟨issued, records ++ records⟩ = none ∧
    certify grader issued ⟨issued, records.reverse⟩ = none ∧
    certify grader duplicated ⟨duplicated, records ++ records⟩ = none ∧
    certify grader issued ⟨issued,
      compliantLog graphs { attempt [1] with artifact := [99] } replyA 0 1 :: records.drop 1⟩ =
      none := by decide +kernel

private def emptyPlan := { issued with slots := [] }

example : certify grader emptyPlan ⟨emptyPlan, []⟩ = none ∧
    certify grader issued ⟨{ issued with campaign := [18] }, records⟩ = none ∧
    certify grader issued ⟨issued, compliantLog graphs (attempt [1]) replyB 0 1 :: records.drop 1⟩ =
      some 0 := by decide +kernel

-- A fixed number can support a published deadline policy. A physical comparison grader
-- rejects the same source even if the number happens to equal the observed credit.
private def deadlineGrader : Grader Nat :=
  { grader with
    ruleId := ascii "deadline"
    referenceMode := .published
    score := fun π _ => allPass π.budget }
private def published :=
  { issued with
    referenceMode := .published
    ruleId := deadlineGrader.ruleId
    slots := [⟨[1], .published 3000000⟩, ⟨[2], .published 3000000⟩] }
private def wrongSource := { issued with slots := published.slots }

example : certify deadlineGrader published ⟨published, (submission 1000 1000).records⟩ = some 1 ∧
    certify deadlineGrader published ⟨published, (submission 1001 1000).records⟩ = some 0 ∧
    certify grader wrongSource ⟨wrongSource, records⟩ = none := by decide +kernel

-- A reversed reference clock or an incorrect reference answer invalidates the observation.
-- Uncertainty covering the entire reference interval earns zero credit.
example : Slot.credit graphs 0 ⟨[1], .measured 99 10 replyA⟩ = none ∧
    Slot.credit graphs 0 ⟨[1], .measured 0 10 replyB⟩ = none ∧
    Slot.credit graphs 5 ⟨[1], .measured 10 20 replyA⟩ = some 0 ∧
    Slot.credit graphs 5 ⟨[1], .measured 10 23 replyA⟩ = some 3 := by decide +kernel

#print axioms honest_graph_campaign
#print axioms slow_graph_cannot_pass
#print axioms baseline_substitution

end TimingComparison.GraphExample
