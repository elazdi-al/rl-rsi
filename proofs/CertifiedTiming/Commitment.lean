import CertifiedTiming.DistinctBounds

/-!
# Commitment binding

The trace theorem assumes a consistent oracle and trusted idleness. For the
probability argument we count uniform tuples of fresh digests. The reduction
from an adaptive oracle execution to these samples is in the brief.
-/

namespace CertifiedTiming.Commitment
open CertifiedTiming CertifiedTiming.DistinctBounds

/-! ## Deterministic Commitment-in-Interval Core -/

/-- One evaluation of the hash function `H` during an execution. -/
structure OracleQuery where
  /-- True physical instant of the query. -/
  instant : Nat
  /-- `true` if made by the adversary (agent or sandboxed process), `false` if by a trusted party. -/
  byAdversary : Bool
  /-- Input byte string passed to `H`. -/
  input : Bytes
  /-- Output digest returned by `H`. -/
  digest : Bytes
  deriving DecidableEq, Repr

/-- The trace of a single trial needed by the commitment lemma. -/
structure TrialCommit where
  nonce : Bytes
  discloseInstant : Nat
  commitSendInstant : Nat
  stopInstant : Nat
  commitment : Bytes
  revealed : Option Bytes
  deriving DecidableEq, Repr

/-- Every recorded query matches the oracle function `H`. -/
def QueriesConsistent (H : Bytes → Bytes) (queries : List OracleQuery) : Prop :=
  ∀ q ∈ queries, q.digest = H q.input

/-- **Bad event (a), early evaluation:** some party queries a string starting with trial `i`'s nonce
before its disclosure instant `τᵈ_i`. -/
def EarlyEval (trials : List TrialCommit) (queries : List OracleQuery) : Prop :=
  ∃ tr ∈ trials, ∃ q ∈ queries,
    q.input.take tr.nonce.length = tr.nonce ∧ q.instant < tr.discloseInstant

/-- **Bad event (b), collision:** two distinct queried strings share a digest. -/
def Collision (queries : List OracleQuery) : Prop :=
  ∃ q₁ ∈ queries, ∃ q₂ ∈ queries, q₁.input ≠ q₂.input ∧ q₁.digest = q₂.digest

/-- **Bad event (c), late opening:** some trial reveals `O` matching its commitment `c = H(ν ‖ O)`
although no party had queried `ν ‖ O` by the instant `c` left the worker. -/
def LateOpening (H : Bytes → Bytes) (trials : List TrialCommit) (queries : List OracleQuery) : Prop :=
  ∃ tr ∈ trials, ∃ O, tr.revealed = some O ∧ H (tr.nonce ++ O) = tr.commitment ∧
    ¬ ∃ q ∈ queries, q.input = tr.nonce ++ O ∧ q.instant ≤ tr.commitSendInstant

/-- An execution is bad if any of the three events (a)–(c) occurs. -/
def BadExecution (H : Bytes → Bytes) (trials : List TrialCommit) (queries : List OracleQuery) : Prop :=
  EarlyEval trials queries ∨ Collision queries ∨ LateOpening H trials queries

/-- **Trusted parties are idle inside the timed interval** (trace assumption):
no trusted party evaluates `H` between disclosure `τᵈ_i` and the sending of `c_i`. -/
def TrustedIdleDuringTrials (trials : List TrialCommit) (queries : List OracleQuery) : Prop :=
  ∀ tr ∈ trials, ∀ q ∈ queries,
    tr.discloseInstant ≤ q.instant → q.instant ≤ tr.commitSendInstant → q.byAdversary = true

/-- **Committed output (`Ô_i`):** `O` is the unique byte string `y` such that the adversary queried
`H(ν_i ‖ y) = c_i` by the instant `c_i` left the worker. -/
def IsCommittedOutput (tr : TrialCommit) (queries : List OracleQuery) (O : Bytes) : Prop :=
  (∃ q ∈ queries, q.byAdversary = true ∧ q.input = tr.nonce ++ O ∧
      q.digest = tr.commitment ∧ q.instant ≤ tr.commitSendInstant) ∧
  (∀ y, (∃ q ∈ queries, q.byAdversary = true ∧ q.input = tr.nonce ++ y ∧
      q.digest = tr.commitment ∧ q.instant ≤ tr.commitSendInstant) → y = O)

/-- **Lemma 11 (deterministic half):**
Outside `BadExecution`, whenever a trial reveals `O` matching `H(ν ‖ O) = c` and trusted parties
evaluate no hashes between disclosure and commit send:
1. the adversary evaluated `H(ν ‖ O)` at or after disclosure `τᵈ` and at or before
   `commitSend` (hence before `stopInstant`), so `O` existed in full inside the timed interval;
2. no party ever evaluates `H` on any other string with digest `c`;
3. `O` is the unique committed output `Ô` of the trial. -/
theorem not_bad_implies_committed_inside_interval
    {H : Bytes → Bytes} {trials : List TrialCommit} {queries : List OracleQuery}
    (hCons : QueriesConsistent H queries)
    (hIdle : TrustedIdleDuringTrials trials queries)
    (hNotBad : ¬ BadExecution H trials queries)
    {tr : TrialCommit} (hMem : tr ∈ trials) (hStop : tr.commitSendInstant ≤ tr.stopInstant)
    {O : Bytes} (hRev : tr.revealed = some O) (hHash : H (tr.nonce ++ O) = tr.commitment) :
    (∃ q ∈ queries, q.byAdversary = true ∧ q.input = tr.nonce ++ O ∧
      tr.discloseInstant ≤ q.instant ∧ q.instant ≤ tr.commitSendInstant ∧
      q.instant ≤ tr.stopInstant) ∧
    (∀ q ∈ queries, q.digest = tr.commitment → q.input = tr.nonce ++ O) ∧
    IsCommittedOutput tr queries O := by
  have hNoEarly : ¬ EarlyEval trials queries := fun h => hNotBad (.inl h)
  have hNoColl : ¬ Collision queries := fun h => hNotBad (.inr (.inl h))
  have hNoLate : ¬ LateOpening H trials queries := fun h => hNotBad (.inr (.inr h))
  have hQueried : ∃ q ∈ queries, q.input = tr.nonce ++ O ∧ q.instant ≤ tr.commitSendInstant := by
    apply Classical.byContradiction
    intro hNone
    exact hNoLate ⟨tr, hMem, O, hRev, hHash, hNone⟩
  obtain ⟨q₀, hq₀Mem, hq₀In, hq₀Le⟩ := hQueried
  have hAfter : tr.discloseInstant ≤ q₀.instant := by
    apply Nat.le_of_not_lt
    intro hLt
    have hPre : q₀.input.take tr.nonce.length = tr.nonce := by
      rw [hq₀In, List.take_left]
    exact hNoEarly ⟨tr, hMem, q₀, hq₀Mem, hPre, hLt⟩
  have hAdv : q₀.byAdversary = true := hIdle tr hMem q₀ hq₀Mem hAfter hq₀Le
  have hDig : q₀.digest = tr.commitment := by rw [hCons q₀ hq₀Mem, hq₀In, hHash]
  have hUniq : ∀ q ∈ queries, q.digest = tr.commitment → q.input = tr.nonce ++ O := by
    intro q hqMem hqDig
    apply Classical.byContradiction
    intro hNe
    exact hNoColl ⟨q, hqMem, q₀, hq₀Mem, hq₀In ▸ hNe, hqDig.trans hDig.symm⟩
  refine ⟨⟨q₀, hq₀Mem, hAdv, hq₀In, hAfter, hq₀Le, Nat.le_trans hq₀Le hStop⟩, hUniq, ?_⟩
  refine ⟨⟨q₀, hq₀Mem, hAdv, hq₀In, hDig, hq₀Le⟩, fun y hy => ?_⟩
  obtain ⟨qy, hqyMem, -, hqyIn, hqyDig, -⟩ := hy
  have hEq : tr.nonce ++ y = tr.nonce ++ O := hqyIn ▸ hUniq qy hqyMem hqyDig
  exact List.append_cancel_left hEq

/-! ## Finite Random-Oracle Counting Core -/

/-- A uniform digest space is the multiplicity-one case of the finite sampling model. -/
abbrev digestTuples {α : Type} (D : List α) := tuples D

theorem length_digestTuples {α : Type} (D : List α) (k : Nat) :
    (digestTuples D k).length = D.length ^ k := length_tuples D k

private theorem multiplicity_one {α : Type} [DecidableEq α] {D : List α} (h : D.Nodup) (a : α) :
    D.countP (fun x => decide (x = a)) ≤ 1 := by
  induction D with
  | nil => simp
  | cons x xs ih =>
    obtain ⟨hx, hxs⟩ := List.nodup_cons.1 h
    by_cases he : x = a
    · subst a
      have hz : xs.countP (fun y => decide (y = x)) = 0 :=
        List.countP_eq_zero.2 fun y hy hEq => hx ((of_decide_eq_true hEq) ▸ hy)
      simp [hz]
    · simp [he, ih hxs]

theorem countP_mem_le_length {α : Type} [DecidableEq α] (D targets : List α) (hNodup : D.Nodup) :
    D.countP (fun x => decide (x ∈ targets)) ≤ targets.length := by
  simpa using countP_mem_le_mul D targets 1 (multiplicity_one hNodup)

/-- **Event (a), early evaluation (counting form):**
When a uniform nonce is drawn from a duplicate-free space `D` of size `H` (e.g. `2^256`) after at
most `M` strings have been queried, at most `M` choices of the nonce match the prefix of any
earlier query. -/
theorem early_eval_count {α : Type} [DecidableEq α] (D prefixes : List α) (M : Nat)
    (hNodup : D.Nodup) (hLen : prefixes.length ≤ M) :
    D.countP (fun ν => decide (ν ∈ prefixes)) ≤ M :=
  Nat.le_trans (countP_mem_le_length D prefixes hNodup) hLen

/-- **Event (b), collision (counting form):**
Among the `H^M` tuples of `M` independent uniform digests from a duplicate-free space `D` of size
`H`, the number of tuples containing a collision satisfies
`count(collision) * H ≤ M * M * H^M` (in fact `2 * count(collision) * H ≤ M * (M - 1) * H^M`). -/
theorem collision_count_tight {α : Type} [DecidableEq α] (D : List α) (hNodup : D.Nodup) (M : Nat) :
    2 * (digestTuples D M).countP (fun t => !decide t.Nodup) * D.length ≤
      M * (M - 1) * D.length ^ M := by
  simpa [digestTuples] using collision_count_multiset D 1 (multiplicity_one hNodup) M

/-- Coarser form of the collision bound matching the brief's `(Q + n)^2 / 2^256`:
`count(collision) * H ≤ M^2 * H^M`. -/
theorem collision_count {α : Type} [DecidableEq α] (D : List α) (hNodup : D.Nodup) (M : Nat) :
    (digestTuples D M).countP (fun t => !decide t.Nodup) * D.length ≤ M * M * D.length ^ M := by
  have h := collision_count_tight D hNodup M
  have h1 : M * (M - 1) ≤ 2 * (M * M) := by
    have : M - 1 ≤ M := Nat.sub_le M 1
    have := Nat.mul_le_mul_left M this
    omega
  have h2 := Nat.le_trans h (Nat.mul_le_mul_right (D.length ^ M) h1)
  have hLHS : 2 * ((digestTuples D M).countP (fun t => !decide t.Nodup) * D.length) =
      2 * (digestTuples D M).countP (fun t => !decide t.Nodup) * D.length := by ac_rfl
  have hRHS : 2 * (M * M * D.length ^ M) = 2 * (M * M) * D.length ^ M := by ac_rfl
  omega

/-- **Event (c), late opening (counting form):**
Given a fixed target commitment `c`, among the `H^M` tuples of `M` fresh uniform digests from a
duplicate-free space `D` of size `H`, at most `M * H^(M-1)` tuples contain `c`
(written without subtraction as `count(c ∈ t) * H ≤ M * H^M`). -/
theorem late_opening_count {α : Type} [DecidableEq α] (D : List α) (hNodup : D.Nodup) (c : α) (M : Nat) :
    (digestTuples D M).countP (fun t => decide (c ∈ t)) * D.length ≤ M * D.length ^ M := by
  -- Hitting the commitment is a hit on the same singleton table at every draw.
  have hit : tableHit (fun _ => [c]) = fun t => decide (c ∈ t) := by
    funext t
    induction t with
    | nil => simp [tableHit]
    | cons x xs ih => simp [tableHit, ih, eq_comm]
  have h := stored_answers_prob D 1 1 (multiplicity_one hNodup) M (fun _ => [c]) (by simp)
  simpa [digestTuples, hit] using h

/-! ## Combined Union Bound `ε_H` -/

/-- Exact numerator of the union bound of events (a), (b), and (c) over `n` trials and `Q + n`
total hash evaluations: `n(Q + n) + (Q + n)^2 + n(Q + n) = (Q + n)(Q + 3n) ≤ (Q + 2n)^2`. -/
theorem bad_execution_num_le (Q n : Nat) :
    n * (Q + n) + (Q + n) * (Q + n) + n * (Q + n) ≤ (Q + 2 * n) ^ 2 := by
  have h1 : (Q + 2 * n) ^ 2 = (Q + 2 * n) * (Q + 2 * n) := Nat.pow_two _
  rw [h1]
  simp only [Nat.mul_add, Nat.add_mul]
  have h2 : 2 * n = n + n := Nat.two_mul n
  simp only [h2, Nat.mul_add, Nat.add_mul, Nat.mul_comm n Q]
  omega

/-- **Numeric hash bound (Assumption A4):**
Whenever `Q + 2n ≤ 2^80`, the hash term satisfies `ε_H = (Q + 2n)^2 / 2^256 ≤ 2^{-96}`. -/
theorem epsilon_H_bound {Q n : Nat} (h : Q + 2 * n ≤ 2 ^ 80) :
    (Q + 2 * n) ^ 2 * 2 ^ 96 ≤ 2 ^ 256 := by
  have hsq : (Q + 2 * n) ^ 2 ≤ (2 ^ 80) ^ 2 := Nat.pow_le_pow_left h 2
  have hmul : (Q + 2 * n) ^ 2 * 2 ^ 96 ≤ (2 ^ 80) ^ 2 * 2 ^ 96 := Nat.mul_le_mul_right _ hsq
  exact Nat.le_trans hmul (by decide)

#print axioms not_bad_implies_committed_inside_interval
#print axioms early_eval_count
#print axioms collision_count_tight
#print axioms collision_count
#print axioms late_opening_count
#print axioms bad_execution_num_le
#print axioms epsilon_H_bound

end CertifiedTiming.Commitment
