import CertifiedTiming.Protocol

/-!
# Monotone Scoring Rules and Veto Composition

Formalizes the **Scoring assumption** and test-suite veto composition from Section 3 of the paper:

* A scoring rule `S : List Nat → List CandidateResult → α` is **monotone** (`IsMonotone S`) if,
  with cases and replies fixed, increasing reference times (`r ≤ r'`) or decreasing candidate
  times (`c' ≤ c`) can only increase the score: `S r c ≤ S r' c'`.
* `deadlineRule` checks a fixed per-case deadline (ignoring reference times) and is monotone.
* `speedupRule target batchSize` checks the exact integer geometric-mean speedup inequality
  `target^n * ∏ max(1, U_i) ≤ batchSize^n * ∏ L_i` and is monotone.
* `speedupMilli` is the continuous form of the same rule: the certified geometric-mean speedup in
  thousandths, the largest `s` for which `speedupRule s 1000` pays. It is monotone.
* `withVeto` attaches an external correctness test suite or hardware check so that it can only
  withhold (never inflate) the certified timing reward.
-/

namespace CertifiedTiming

/-- A scoring rule `S(r, c)` mapping reference durations `r` and candidate results `c` to a reward. -/
abbrev ScoringRule (α : Type) := List Nat → List CandidateResult → α

/-- **Scoring assumption (Paper Section 3):**
With cases, replies, and correctness fixed, larger reference times (`bs ≤ ds`) and smaller
candidate durations (`certified.UpperBounds actual`) can only increase the score. -/
def IsMonotone {α : Type} [LE α] (S : ScoringRule α) : Prop :=
  ∀ {refLow refHigh : List Nat} {certified actual : List CandidateResult},
    Pointwise (· ≤ ·) refLow refHigh →
    Pointwise CandidateResult.UpperBounds certified actual →
    S refLow certified ≤ S refHigh actual

/-! ## Deadline Scoring Rule -/

/-- Pays 1 iff there is at least one case and every case is correct within `budget` ticks. -/
def deadlineRule (budget : Nat) : ScoringRule Nat := fun _ results =>
  if results ≠ [] ∧ results.all (fun r => r.correct && decide (r.duration ≤ budget)) then 1 else 0

theorem deadlineRule_monotone (budget : Nat) : IsMonotone (deadlineRule budget) := by
  intro _ _ certified actual _ hcov
  suffices (certified ≠ [] → actual ≠ []) ∧
      (certified.all (fun r => r.correct && decide (r.duration ≤ budget)) →
        actual.all (fun r => r.correct && decide (r.duration ≤ budget))) by
    unfold deadlineRule; split <;> split <;> simp_all
  induction hcov with
  | nil => simp
  | cons hc _ ih =>
    obtain ⟨-, -, hcor, hle⟩ := hc
    refine ⟨fun _ => List.cons_ne_nil _ _, ?_⟩
    simp only [List.all_cons, Bool.and_eq_true, decide_eq_true_eq]
    exact fun ⟨⟨h₁, h₂⟩, h₃⟩ => ⟨⟨hcor ▸ h₁, by omega⟩, ih.2 h₃⟩

/-! ## Exact Geometric-Mean Speedup Scoring Rule -/

/-- Product of candidate durations with a minimum charge of 1 tick per case (`∏ max(1, U_i)`). -/
def candidateDurationProduct : List CandidateResult → Nat
  | [] => 1
  | r :: rs => max 1 r.duration * candidateDurationProduct rs

/-- Exact integer geometric-mean speedup check (Paper Section 3 & 4).
When each candidate trial batches `batchSize` calls against 1 reference call, requiring
geometric-mean per-call speedup `≥ target` is equivalent to:
  `target^n * ∏ max(1, U_i) ≤ batchSize^n * ∏ L_i`.
Pays 1 iff non-empty, lengths match, `target > 0`, all reference bounds are positive, all replies
are correct, and the integer product inequality holds. -/
def speedupRule (target batchSize : Nat) : ScoringRule Nat := fun refBounds results =>
  if results ≠ [] ∧ results.length = refBounds.length ∧ 0 < target ∧
      refBounds.all (0 < ·) ∧ results.all (·.correct) ∧
      target ^ results.length * candidateDurationProduct results ≤
        batchSize ^ results.length * refBounds.foldr (· * ·) 1 then
    1
  else
    0

private theorem reference_products_mono {refLow refHigh : List Nat}
    (h : Pointwise (· ≤ ·) refLow refHigh) :
    refLow.length = refHigh.length ∧
    (refLow.all (0 < ·) → refHigh.all (0 < ·)) ∧
    refLow.foldr (· * ·) 1 ≤ refHigh.foldr (· * ·) 1 := by
  induction h with
  | nil => simp
  | cons h _ ih =>
    refine ⟨by simp [ih.1], ?_, Nat.mul_le_mul h ih.2.2⟩
    simp only [List.all_cons, Bool.and_eq_true, decide_eq_true_eq]
    exact fun ⟨hp, hs⟩ => ⟨Nat.lt_of_lt_of_le hp h, ih.2.1 hs⟩

private theorem candidate_products_mono {certified actual : List CandidateResult}
    (h : Pointwise CandidateResult.UpperBounds certified actual) :
    actual.length = certified.length ∧
    (certified.all (·.correct) → actual.all (·.correct)) ∧
    candidateDurationProduct actual ≤ candidateDurationProduct certified := by
  induction h with
  | nil => simp
  | cons hc _ ih =>
    obtain ⟨-, -, hcor, hle⟩ := hc
    refine ⟨by simp [ih.1], by simp_all, ?_⟩
    exact Nat.mul_le_mul (by omega) ih.2.2

theorem speedupRule_monotone (target batchSize : Nat) :
    IsMonotone (speedupRule target batchSize) := by
  intro refLow refHigh certified actual href hcand
  obtain ⟨hlr, hposr, hprodr⟩ := reference_products_mono href
  obtain ⟨hlc, hcorc, hprodc⟩ := candidate_products_mono hcand
  unfold speedupRule
  split
  · rename_i hm
    obtain ⟨hne, hlen, htarget, hpos, hall, hle⟩ := hm
    have hne' : actual ≠ [] := by
      rintro rfl
      exact hne (List.eq_nil_of_length_eq_zero (by simpa using hlc.symm))
    have hlen' : actual.length = refHigh.length := hlc.trans (hlen.trans hlr)
    have hprod' :
        target ^ refHigh.length * candidateDurationProduct actual ≤
          batchSize ^ refHigh.length * refHigh.foldr (· * ·) 1 := by
      rw [← hlen', hlc]
      exact Nat.le_trans (Nat.mul_le_mul_left _ hprodc)
        (Nat.le_trans hle (Nat.mul_le_mul_left _ hprodr))
    simp [hne', hlen', htarget, hposr hpos, hcorc hall, hprod']
  · exact Nat.zero_le _

/-! ## Continuous Certified Speedup -/

/-- Bisection for the largest `s` in `[lo, hi)` satisfying a downward-closed predicate that holds at
`lo`. `fuel` bounds the number of steps; `hi - lo` always suffices. -/
def bisect (ok : Nat → Bool) : Nat → Nat → Nat → Nat
  | 0, lo, _ => lo
  | fuel + 1, lo, hi =>
    if hi ≤ lo + 1 then lo
    else if ok ((lo + hi) / 2) then bisect ok fuel ((lo + hi) / 2) hi
    else bisect ok fuel lo ((lo + hi) / 2)

private theorem bisect_ok {ok : Nat → Bool} (fuel lo hi : Nat) (h : ok lo = true) :
    ok (bisect ok fuel lo hi) = true := by
  induction fuel generalizing lo hi with
  | zero => exact h
  | succ fuel ih =>
    unfold bisect
    split
    · exact h
    · split
      · rename_i hmid; exact ih _ _ hmid
      · exact ih _ _ h

private theorem bisect_max {ok : Nat → Bool} (hClosed : ∀ a b, a ≤ b → ok b = true → ok a = true)
    (fuel lo hi s : Nat) (hFuel : hi - lo ≤ fuel) (hs : ok s = true) (hlt : s < hi) :
    s ≤ bisect ok fuel lo hi := by
  induction fuel generalizing lo hi with
  | zero => unfold bisect; omega
  | succ fuel ih =>
    unfold bisect
    split
    · omega
    · split
      · exact ih _ _ (by omega) hlt
      · rename_i hmid
        refine ih _ _ (by omega) ?_
        by_cases hge : (lo + hi) / 2 ≤ s
        · exact absurd (hClosed _ _ hge hs) hmid
        · omega

/-- Certified geometric-mean speedup in thousandths, `⌊1000 · geomean(L_i / max(1, U_i))⌋`: the
largest `s` for which `speedupRule s 1000` pays (`speedupMilli_spec`), and 0 when none does. -/
def speedupMilli : ScoringRule Nat := fun refBounds results =>
  let hi := 1000 * refBounds.foldr (· * ·) 1 + 1
  bisect (fun s => s == 0 || speedupRule s 1000 refBounds results == 1) hi 0 hi

private theorem candidateDurationProduct_pos (results : List CandidateResult) :
    1 ≤ candidateDurationProduct results := by
  induction results with
  | nil => exact Nat.le_refl _
  | cons r rs ih => exact Nat.mul_le_mul (Nat.le_max_left 1 r.duration) ih

/-- A lower target is easier: if the rule pays at `b` it pays at every positive `a ≤ b`. -/
private theorem speedupRule_target_closed {a b q : Nat} {refBounds : List Nat}
    {results : List CandidateResult} (hab : a ≤ b) (ha : 0 < a)
    (h : speedupRule b q refBounds results = 1) : speedupRule a q refBounds results = 1 := by
  unfold speedupRule at h ⊢
  split at h
  · rename_i hm
    obtain ⟨hne, hlen, -, hpos, hall, hle⟩ := hm
    have hle' := Nat.le_trans (Nat.mul_le_mul_right _ (Nat.pow_le_pow_left hab results.length)) hle
    simp only [hlen] at hle'
    simp [hne, hlen, ha, hpos, hall, hle']
  · cases h

/-- A paying target is at most `1000 · ∏ L_i` when the denominator is 1000. -/
private theorem speedupRule_target_bound {s : Nat} {refBounds : List Nat}
    {results : List CandidateResult} (h : speedupRule s 1000 refBounds results = 1) :
    s ≤ 1000 * refBounds.foldr (· * ·) 1 := by
  unfold speedupRule at h
  split at h
  · rename_i hm
    obtain ⟨hne, -, -, -, -, hle⟩ := hm
    have hn : results.length ≠ 0 := fun h0 => hne (List.eq_nil_of_length_eq_zero h0)
    apply Nat.le_of_not_lt
    intro hlt
    have h1 := Nat.pow_lt_pow_left hlt hn
    rw [Nat.mul_pow] at h1
    have h2 := Nat.mul_le_mul_left (1000 ^ results.length)
      (Nat.le_self_pow hn (refBounds.foldr (· * ·) 1))
    have h3 := Nat.mul_le_mul_left (s ^ results.length) (candidateDurationProduct_pos results)
    omega
  · cases h

/-- **Exactness of the continuous score:** `s` is at most the certified speedup in thousandths iff
`s = 0` or the exact rule pays at target `s / 1000`. -/
theorem speedupMilli_spec (refBounds : List Nat) (results : List CandidateResult) (s : Nat) :
    s ≤ speedupMilli refBounds results ↔ s = 0 ∨ speedupRule s 1000 refBounds results = 1 := by
  have hClosed : ∀ a b, a ≤ b →
      (b == 0 || speedupRule b 1000 refBounds results == 1) = true →
      (a == 0 || speedupRule a 1000 refBounds results == 1) = true := by
    intro a b hab hb
    simp only [Bool.or_eq_true, beq_iff_eq] at hb ⊢
    by_cases ha : a = 0
    · exact .inl ha
    · rcases hb with rfl | hb
      · omega
      · exact .inr (speedupRule_target_closed hab (by omega) hb)
  have hTop := bisect_ok (ok := fun s => s == 0 || speedupRule s 1000 refBounds results == 1)
    (1000 * refBounds.foldr (· * ·) 1 + 1) 0 (1000 * refBounds.foldr (· * ·) 1 + 1) rfl
  constructor
  · intro hle
    simpa using hClosed _ _ hle hTop
  · intro hs
    refine bisect_max hClosed _ _ _ s (by omega) (by simpa using hs) ?_
    rcases hs with rfl | hs
    · omega
    · have := speedupRule_target_bound hs
      omega

theorem speedupMilli_monotone : IsMonotone speedupMilli := by
  intro refLow refHigh certified actual href hcand
  rw [speedupMilli_spec]
  rcases (speedupMilli_spec refLow certified _).1 (Nat.le_refl _) with h0 | hPays
  · exact .inl h0
  · have hMono := speedupRule_monotone (speedupMilli refLow certified) 1000 href hcand
    have hBinary : speedupRule (speedupMilli refLow certified) 1000 refHigh actual ≤ 1 := by
      unfold speedupRule; split <;> omega
    exact .inr (by omega)

/-! ## Veto Composition (Other Tests and Hardware Constraints) -/

/-- Attaches an external test suite (e.g., correctness tests) as a pure veto:
it can withhold the timing reward, never add to it. -/
def withVeto {α : Type} (minimum timingScore : α) (otherTestsPassed : Bool) : α :=
  if otherTestsPassed then timingScore else minimum

theorem withVeto_sound {α : Type} [LE α] {minimum timingScore actual : α}
    (otherTestsPassed : Bool) (floor : minimum ≤ actual) (meter : timingScore ≤ actual) :
    withVeto minimum timingScore otherTestsPassed ≤ actual := by
  cases otherTestsPassed <;> assumption

/-- Composes a timing guarantee with a hardware/resource eligibility check (Paper Section 4). -/
theorem withHardwareConstraint_sound (observedEligible actuallyEligible : Bool)
    {timingScore actual : Nat}
    (hardwareSound : observedEligible = true → actuallyEligible = true)
    (meter : timingScore ≤ actual) :
    withVeto 0 timingScore observedEligible ≤ withVeto 0 actual actuallyEligible := by
  cases observedEligible <;> cases actuallyEligible <;> simp_all [withVeto]

#print axioms deadlineRule_monotone
#print axioms speedupRule_monotone
#print axioms speedupMilli_spec
#print axioms speedupMilli_monotone
#print axioms withVeto_sound
#print axioms withHardwareConstraint_sound

end CertifiedTiming
