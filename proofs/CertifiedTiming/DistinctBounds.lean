import CertifiedTiming.Bounds

/-!
# Guessing under rejection sampling

Finite counts extend the independent draws in Bounds to admissible draws, blind
sub-answers, prepared fallbacks, stored tables and finite leakage. The distribution
and validity hypotheses must be established separately for each task.
-/

namespace CertifiedTiming.DistinctBounds
open CertifiedTiming

/-- Union bound on `List.countP`: if `r x` implies `p x ∨ q x`, then `countP r ≤ countP p + countP q`. -/
private theorem countP_le_add_of_imp {γ : Type} (l : List γ) (r p q : γ → Bool)
    (h : ∀ x ∈ l, r x = true → p x = true ∨ q x = true) :
    l.countP r ≤ l.countP p + l.countP q := by
  induction l with
  | nil => simp
  | cons x xs ih =>
    have ih := ih fun y hy => h y (List.mem_cons_of_mem _ hy)
    simp only [List.countP_cons]
    cases hr : r x
    · simp only [Bool.false_eq_true, ↓reduceIte, Nat.add_zero]; omega
    · rcases h x (List.mem_cons_self ..) hr with hp | hq
      · simp only [↓reduceIte, hp]; omega
      · simp only [↓reduceIte, hq]; omega

/-! ## Lemma 13: Conditioning on Admissible Draws -/

/-- Exact integer numerator of `∑_{t=0}^{R-1} χ^t = (1 - χ^R) / (1 - χ)` scaled by `T^{R-1}`,
where `T` is the total number of draws and `A` is the number of admissible draws (`χ = (T - A)/T`). -/
def retryWeight (T A : Nat) : Nat → Nat
  | 0 => 0
  | R + 1 => T ^ R + (T - A) * retryWeight T A R

/-- **Exact retry identity (Lemma 13):**
With `T` total draws and `A ≤ T` admissible draws, `retryWeight T A R * A + (T - A)^R = T^R`.
Dividing by `T^R` says `(1 - χ) · ∑_{t=0}^{R-1} χ^t + χ^R = 1`, so Step 2 fails to find an
admissible draw in `R` attempts with exact probability `χ^R`. -/
theorem retry_sum_identity {T A : Nat} (hAT : A ≤ T) (R : Nat) :
    retryWeight T A R * A + (T - A) ^ R = T ^ R := by
  induction R with
  | zero => simp [retryWeight]
  | succ R ih =>
    calc retryWeight T A (R + 1) * A + (T - A) ^ (R + 1)
        = (T ^ R + (T - A) * retryWeight T A R) * A + (T - A) ^ R * (T - A) := by
            simp only [retryWeight, Nat.pow_succ]
      _ = T ^ R * A + ((T - A) * (retryWeight T A R * A) + (T - A) * (T - A) ^ R) := by
            rw [Nat.add_mul, Nat.add_assoc, Nat.mul_assoc, Nat.mul_comm ((T - A) ^ R) (T - A)]
      _ = T ^ R * A + (T - A) * (retryWeight T A R * A + (T - A) ^ R) := by
            rw [← Nat.mul_add]
      _ = T ^ R * A + (T - A) * T ^ R := by rw [ih]
      _ = T ^ R * (A + (T - A)) := by rw [Nat.mul_comm (T - A) (T ^ R), ← Nat.mul_add]
      _ = T ^ R * T := by rw [Nat.add_sub_of_le hAT]
      _ = T ^ (R + 1) := by rw [Nat.pow_succ]

theorem retryWeight_mul_le {T A : Nat} (hAT : A ≤ T) (R : Nat) :
    retryWeight T A R * A ≤ T ^ R := by
  have := retry_sum_identity hAT R
  omega

/-- **Lemma 13 (Conditioning):**
Over a finite draw space `draws` of size `T` with `A = draws.countP adm` admissible draws, the
numerator of `Pr[admissible draw found in R attempts ∧ E]` is
`retryWeight T A R * draws.countP (fun d => adm d && E d)` (divided by `T^R`). Multiplying by
`A` (so `A / T = 1 - χ`) gives at most `draws.countP E * T^R`, i.e.,
`Pr[found in R attempts ∧ E] ≤ Pr[E] / (1 - χ)`. -/
theorem conditioning_retry_bound {γ : Type} (draws : List γ) (adm E : γ → Bool) (R : Nat) :
    retryWeight draws.length (draws.countP adm) R *
        draws.countP (fun d => adm d && E d) * draws.countP adm ≤
      draws.countP E * draws.length ^ R := by
  have hSub : draws.countP (fun d => adm d && E d) ≤ draws.countP E :=
    List.countP_mono_left fun d _ h => by simp_all
  have hWeight := retryWeight_mul_le (List.countP_le_length (p := adm) (l := draws)) R
  calc retryWeight draws.length (draws.countP adm) R *
          draws.countP (fun d => adm d && E d) * draws.countP adm
      = draws.countP (fun d => adm d && E d) *
          (retryWeight draws.length (draws.countP adm) R * draws.countP adm) := by ac_rfl
    _ ≤ draws.countP E * draws.length ^ R := Nat.mul_le_mul hSub hWeight

/-- Composes any unconditioned probability bound `countP E * D_den ≤ D_num * T` with Lemma 13:
dividing by `T^R * A * D_den` reads `Pr[found in R attempts ∧ E] ≤ (D_num / D_den) / (1 - χ)`. -/
theorem conditioning_compose {γ : Type} (draws : List γ) (adm E : γ → Bool)
    (R D_num D_den : Nat) (hUncond : draws.countP E * D_den ≤ D_num * draws.length) :
    retryWeight draws.length (draws.countP adm) R *
        draws.countP (fun d => adm d && E d) * draws.countP adm * D_den ≤
      D_num * draws.length ^ (R + 1) := by
  calc retryWeight draws.length (draws.countP adm) R *
          draws.countP (fun d => adm d && E d) * draws.countP adm * D_den
      ≤ draws.countP E * draws.length ^ R * D_den :=
        Nat.mul_le_mul_right D_den (conditioning_retry_bound draws adm E R)
    _ = draws.countP E * D_den * draws.length ^ R := by ac_rfl
    _ ≤ D_num * draws.length * draws.length ^ R := Nat.mul_le_mul_right _ hUncond
    _ = D_num * draws.length ^ (R + 1) := by rw [Nat.pow_succ]; ac_rfl

/-- Concrete arithmetic check from the brief: `δ ≤ 2^{-20}` and `χ ≤ 1/100` give
`δ / (1 - χ) = (100/99) · 2^{-20} < 10^{-6}` and `χ^{16} ≤ 10^{-32}`. -/
theorem one_in_a_million_check :
    100 * 10 ^ 6 < 99 * 2 ^ 20 ∧ (100 : Nat) ^ 16 = 10 ^ 32 := by decide

/-! ## Min-Entropy Collision Probability Bound (`χ ≤ C(n,2) · 2^{-η} + n · C(b,2) · 2^{-η/b}`) -/

/-- In a multiset `cases` where no element occurs more than `K_max` times, at most `t.length * K_max`
occurrences belong to `t`. -/
theorem countP_mem_le_mul {α : Type} [DecidableEq α] (cases t : List α) (K_max : Nat)
    (hMax : ∀ a, cases.countP (fun x => decide (x = a)) ≤ K_max) :
    cases.countP (fun x => decide (x ∈ t)) ≤ t.length * K_max := by
  induction t with
  | nil => simp
  | cons a ts ih =>
    have hSplit : cases.countP (fun x => decide (x ∈ a :: ts)) ≤
        cases.countP (fun x => decide (x = a)) + cases.countP (fun x => decide (x ∈ ts)) :=
      countP_le_add_of_imp cases _ _ _ fun x _ hx => by
        rcases List.mem_cons.1 (of_decide_eq_true hx) with rfl | hxt
        · exact .inl (decide_eq_true rfl)
        · exact .inr (decide_eq_true hxt)
    have h1 := hMax a
    simp only [List.length_cons, Nat.add_mul, Nat.one_mul]
    omega

/-- **Multiset collision bound (`χ ≤ C(n,2) · 2^{-η}`):**
For any finite multiset `cases` of size `N` with max multiplicity `K_max` (`2^{-η} = K_max / N`),
`2 * (tuples cases n).countP (¬Nodup) * N ≤ n * (n - 1) * K_max * N^n`. -/
theorem collision_count_multiset {α : Type} [DecidableEq α] (cases : List α) (K_max : Nat)
    (hMax : ∀ a, cases.countP (fun x => decide (x = a)) ≤ K_max) (n : Nat) :
    2 * (tuples cases n).countP (fun t => !decide t.Nodup) * cases.length ≤
      n * (n - 1) * K_max * cases.length ^ n := by
  induction n with
  | zero => simp [tuples]
  | succ k ih =>
    have hStep : (tuples cases (k + 1)).countP (fun t => !decide t.Nodup) ≤
        k * K_max * cases.length ^ k +
        cases.length * (tuples cases k).countP (fun t => !decide t.Nodup) := by
      have hSplit : ∀ (xs : List α) (ts : List (List α)),
          (xs.flatMap fun x => ts.map (x :: ·)).countP (fun t => !decide t.Nodup) ≤
            (xs.flatMap fun x => ts.map (x :: ·)).countP
              (fun t => match t with | a :: r => decide (a ∈ r) | [] => false) +
            (xs.flatMap fun x => ts.map (x :: ·)).countP
              (fun t => match t with | _ :: r => !decide r.Nodup | [] => false) := by
        intro xs ts
        refine countP_le_add_of_imp _ _ _ _ fun t _ ht => ?_
        cases t with
        | nil => simp at ht
        | cons a r =>
          simp only [Bool.not_eq_true', decide_eq_false_iff_not, List.nodup_cons] at ht
          by_cases har : a ∈ r
          · exact .inl (decide_eq_true har)
          · exact .inr (by simp [show ¬r.Nodup from fun hr => ht ⟨har, hr⟩])
      have hHit : ∀ (ts : List (List α)), (∀ t ∈ ts, t.length = k) →
          (cases.flatMap fun x => ts.map (x :: ·)).countP
            (fun t => match t with | a :: r => decide (a ∈ r) | [] => false) ≤
          k * K_max * ts.length := by
        intro ts hLen
        induction ts with
        | nil =>
          have : ∀ xs : List α, (xs.flatMap fun x => ([] : List (List α)).map (x :: ·)) = [] := by
            intro xs; induction xs <;> simp [*]
          simp
        | cons t ts iht =>
          have hCons : ∀ xs : List α,
              (xs.flatMap fun x => (t :: ts).map (x :: ·)).countP
                (fun u => match u with | a :: r => decide (a ∈ r) | [] => false) =
              xs.countP (fun x => decide (x ∈ t)) +
              (xs.flatMap fun x => ts.map (x :: ·)).countP
                (fun u => match u with | a :: r => decide (a ∈ r) | [] => false) := by
            intro xs
            induction xs with
            | nil => simp
            | cons x xs ihx =>
              rw [List.flatMap_cons, List.flatMap_cons, List.countP_append, List.countP_append, ihx]
              simp only [List.map_cons, List.countP_cons]
              omega
          rw [hCons cases]
          have h1 : cases.countP (fun x => decide (x ∈ t)) ≤ k * K_max := by
            have := countP_mem_le_mul cases t K_max hMax
            rwa [hLen t (List.mem_cons_self ..)] at this
          have h2 := iht fun u hu => hLen u (List.mem_cons_of_mem _ hu)
          simp only [List.length_cons, Nat.mul_add, Nat.mul_one]
          omega
      have hTail : ∀ (xs : List α) (ts : List (List α)),
          (xs.flatMap fun x => ts.map (x :: ·)).countP
            (fun t => match t with | _ :: r => !decide r.Nodup | [] => false) =
          xs.length * ts.countP (fun t => !decide t.Nodup) := by
        intro xs ts
        induction xs with
        | nil => simp
        | cons x xs ihx =>
          simp only [List.flatMap_cons, List.countP_append, List.countP_map, List.length_cons,
            Nat.add_mul, Nat.one_mul]
          have hEq : ((fun t : List α => match t with | _ :: r => !decide r.Nodup | [] => false) ∘ (x :: ·)) =
              fun t => !decide t.Nodup := rfl
          rw [hEq, ihx]
          omega
      rw [tuples]
      have s1 := hSplit cases (tuples cases k)
      have s2 := hHit (tuples cases k) (fun t ht => length_of_mem_tuples ht)
      rw [length_tuples] at s2
      have s3 := hTail cases (tuples cases k)
      omega
    have hMul := Nat.mul_le_mul_left 2 (Nat.mul_le_mul_right cases.length hStep)
    calc 2 * (tuples cases (k + 1)).countP (fun t => !decide t.Nodup) * cases.length
        = 2 * ((tuples cases (k + 1)).countP (fun t => !decide t.Nodup) * cases.length) := by ac_rfl
      _ ≤ 2 * ((k * K_max * cases.length ^ k +
            cases.length * (tuples cases k).countP (fun t => !decide t.Nodup)) * cases.length) := hMul
      _ = 2 * k * K_max * cases.length ^ (k + 1) +
            cases.length * (2 * (tuples cases k).countP (fun t => !decide t.Nodup) * cases.length) := by
          rw [Nat.pow_succ, Nat.add_mul, Nat.mul_add]
          congr 1 <;> ac_rfl
      _ ≤ 2 * k * K_max * cases.length ^ (k + 1) +
            cases.length * (k * (k - 1) * K_max * cases.length ^ k) :=
          Nat.add_le_add_left (Nat.mul_le_mul_left _ ih) _
      _ = (2 * k + k * (k - 1)) * K_max * cases.length ^ (k + 1) := by
          rw [Nat.pow_succ, Nat.add_mul, Nat.add_mul]
          congr 1; ac_rfl
      _ = (k + 1) * k * K_max * cases.length ^ (k + 1) := by
          cases k with
          | zero => simp
          | succ m =>
            have : 2 * (m + 1) + (m + 1) * m = (m + 1 + 1) * (m + 1) := by
              rw [Nat.mul_comm (m + 1) m, ← Nat.add_mul, Nat.add_comm 2 m]
            simpa [Nat.add_sub_cancel] using congrArg (· * K_max * cases.length ^ (m + 2)) this

/-- Number of `n`-tuples containing an element that fails a predicate `ok` is at most
`n * count(!ok) * N^(n-1)` (written without subtraction as `count * N ≤ n * count(!ok) * N^n`). -/
theorem any_bad_count {α : Type} (cases : List α) (ok : α → Bool) (n : Nat) :
    (tuples cases n).countP (fun t => !t.all ok) * cases.length ≤
      n * cases.countP (fun x => !ok x) * cases.length ^ n := by
  induction n with
  | zero => simp [tuples]
  | succ k ih =>
    have hStep : (tuples cases (k + 1)).countP (fun t => !t.all ok) ≤
        cases.countP (fun x => !ok x) * cases.length ^ k +
        cases.length * (tuples cases k).countP (fun t => !t.all ok) := by
      rw [tuples]
      have hSub : ∀ (xs : List α) (ts : List (List α)),
          (xs.flatMap fun x => ts.map (x :: ·)).countP (fun t => !t.all ok) ≤
            xs.countP (fun x => !ok x) * ts.length + xs.length * ts.countP (fun t => !t.all ok) := by
        intro xs ts
        induction xs with
        | nil => simp
        | cons x xs ihx =>
          simp only [List.flatMap_cons, List.countP_append, List.countP_map, List.countP_cons,
            List.length_cons, Nat.add_mul, Nat.one_mul]
          have hEq0 : ((fun t : List α => !t.all ok) ∘ (x :: ·)) = fun t => !(ok x && t.all ok) := rfl
          rw [hEq0]
          cases hok : ok x
          · simp only [Bool.false_and, Bool.not_false, ↓reduceIte, Nat.one_mul]
            have hAll : ts.countP (fun _ => true) = ts.length :=
              List.countP_eq_length.2 (fun _ _ => rfl)
            rw [hAll]
            omega
          · simp only [Bool.true_and, Bool.not_true, Bool.false_eq_true, ↓reduceIte, Nat.add_zero,
              Nat.zero_mul]
            omega
      have := hSub cases (tuples cases k)
      rwa [length_tuples] at this
    calc (tuples cases (k + 1)).countP (fun t => !t.all ok) * cases.length
        ≤ (cases.countP (fun x => !ok x) * cases.length ^ k +
            cases.length * (tuples cases k).countP (fun t => !t.all ok)) * cases.length :=
          Nat.mul_le_mul_right _ hStep
      _ = cases.countP (fun x => !ok x) * cases.length ^ (k + 1) +
            cases.length * ((tuples cases k).countP (fun t => !t.all ok) * cases.length) := by
          rw [Nat.pow_succ, Nat.add_mul]; congr 1 <;> ac_rfl
      _ ≤ cases.countP (fun x => !ok x) * cases.length ^ (k + 1) +
            cases.length * (k * cases.countP (fun x => !ok x) * cases.length ^ k) :=
          Nat.add_le_add_left (Nat.mul_le_mul_left _ ih) _
      _ = (1 + k) * cases.countP (fun x => !ok x) * cases.length ^ (k + 1) := by
          rw [Nat.add_mul, Nat.add_mul, Nat.one_mul, Nat.pow_succ]
          congr 1; ac_rfl
      _ = (k + 1) * cases.countP (fun x => !ok x) * cases.length ^ (k + 1) := by
          rw [Nat.add_comm 1 k]

/-- Max multiplicity of a `b`-tuple case is at most `K₀ ^ b`. -/
theorem tuple_max_mult {α : Type} [DecidableEq α] (subCases : List α) (K₀ : Nat)
    (hMax : ∀ a, subCases.countP (fun x => decide (x = a)) ≤ K₀) (b : Nat) :
    ∀ x, (tuples subCases b).countP (fun y => decide (y = x)) ≤ K₀ ^ b := by
  induction b with
  | zero =>
    intro x
    simp only [tuples, Nat.pow_zero, List.countP_cons, List.countP_nil]
    split <;> omega
  | succ k ih =>
    intro x
    cases x with
    | nil =>
      rw [tuples]
      have hZero : ∀ xs : List α,
          (xs.flatMap fun a => (tuples subCases k).map (a :: ·)).countP (fun y => decide (y = [])) = 0 := by
        intro xs
        induction xs with
        | nil => rfl
        | cons a xs ihx =>
          simp only [List.flatMap_cons, List.countP_append, List.countP_map, ihx, Nat.add_zero]
          have hF : ((fun y : List α => decide (y = [])) ∘ (a :: ·)) = fun _ => false := by
            funext t; simp
          rw [hF]
          simp
      rw [hZero]; exact Nat.zero_le _
    | cons a r =>
      rw [tuples]
      have hEq : ∀ xs : List α,
          (xs.flatMap fun u => (tuples subCases k).map (u :: ·)).countP (fun y => decide (y = a :: r)) =
            xs.countP (fun u => decide (u = a)) * (tuples subCases k).countP (fun y => decide (y = r)) := by
        intro xs
        induction xs with
        | nil => simp
        | cons u xs ihx =>
          simp only [List.flatMap_cons, List.countP_append, List.countP_map, List.countP_cons, ihx]
          by_cases hua : u = a
          · subst hua
            have hF : ((fun y : List α => decide (y = u :: r)) ∘ (u :: ·)) =
                fun y => decide (y = r) := by
              funext t; simp
            rw [hF]
            simp only [decide_true, ↓reduceIte, Nat.add_mul, Nat.one_mul, Nat.add_comm]
          · have hF : ((fun y : List α => decide (y = a :: r)) ∘ (u :: ·)) = fun _ => false := by
              funext t; simp [hua]
            simp [hF, hua]
      rw [hEq, Nat.pow_succ, Nat.mul_comm (K₀ ^ k)]
      exact Nat.mul_le_mul (hMax a) (ih r)

/-- **Batched collision bound:**
When each case is a `b`-tuple of sub-cases from `subCases` (size `N₀`, max multiplicity `K₀`,
so `2^{-η/b} = K₀/N₀` and `2^{-η} = (K₀/N₀)^b`), a draw of `n` cases is admissible iff the `n`
cases are pairwise distinct and the `b` sub-cases within each case are pairwise distinct.
The non-admissible fraction `χ` satisfies `χ ≤ C(n,2)·2^{-η} + n·C(b,2)·2^{-η/b}`, stated here
in exact `Nat` arithmetic (valid for `b ≥ 1`). -/
theorem batched_collision_bound {α : Type} [DecidableEq α] (subCases : List α) (K₀ : Nat)
    (hMax : ∀ a, subCases.countP (fun x => decide (x = a)) ≤ K₀) (n b : Nat) (hb : 1 ≤ b) :
    let cases := tuples subCases b
    let adm : List (List α) → Bool := fun d => decide d.Nodup && d.all (fun c => decide c.Nodup)
    2 * (tuples cases n).countP (fun d => !adm d) * cases.length ≤
      (n * (n - 1) * K₀ ^ b + n * (b * (b - 1)) * K₀ * subCases.length ^ (b - 1)) *
        cases.length ^ n := by
  intro cases adm
  have hUnion : (tuples cases n).countP (fun d => !adm d) ≤
      (tuples cases n).countP (fun d => !decide d.Nodup) +
      (tuples cases n).countP (fun d => !d.all (fun c => decide c.Nodup)) :=
    countP_le_add_of_imp _ _ _ _ fun d _ hd => by
      simp only [adm, Bool.not_and, Bool.or_eq_true] at hd
      exact hd
  have h1 := collision_count_multiset cases (K₀ ^ b) (tuple_max_mult subCases K₀ hMax b) n
  have h2a := any_bad_count cases (fun c => decide c.Nodup) n
  have h2b := collision_count_multiset subCases K₀ hMax b
  have hLenCases : cases.length = subCases.length ^ b := length_tuples subCases b
  have hPowSplit : subCases.length ^ b = subCases.length ^ (b - 1) * subCases.length := by
    rw [← Nat.pow_succ]; congr 1; omega
  have h2 : 2 * (tuples cases n).countP (fun d => !d.all (fun c => decide c.Nodup)) * cases.length ≤
      n * (b * (b - 1)) * K₀ * subCases.length ^ (b - 1) * cases.length ^ n := by
    by_cases hSubLen : subCases.length = 0
    · have hCEmpty : cases.length = 0 := by rw [hLenCases, hSubLen, Nat.zero_pow (by omega)]
      simp [hCEmpty]
    · have hPos : 0 < subCases.length := Nat.pos_of_ne_zero hSubLen
      apply Nat.le_of_mul_le_mul_right (c := subCases.length) _ hPos
      calc 2 * (tuples cases n).countP (fun d => !d.all (fun c => decide c.Nodup)) * cases.length * subCases.length
          = 2 * ((tuples cases n).countP (fun d => !d.all (fun c => decide c.Nodup)) * cases.length) * subCases.length := by ac_rfl
        _ ≤ 2 * (n * cases.countP (fun c => !decide c.Nodup) * cases.length ^ n) * subCases.length :=
            Nat.mul_le_mul_right _ (Nat.mul_le_mul_left 2 h2a)
        _ = n * (2 * cases.countP (fun c => !decide c.Nodup) * subCases.length) * cases.length ^ n := by ac_rfl
        _ ≤ n * (b * (b - 1) * K₀ * subCases.length ^ b) * cases.length ^ n :=
            Nat.mul_le_mul_right _ (Nat.mul_le_mul_left n h2b)
        _ = n * (b * (b - 1)) * K₀ * subCases.length ^ (b - 1) * cases.length ^ n * subCases.length := by
            rw [hPowSplit]; ac_rfl
  calc 2 * (tuples cases n).countP (fun d => !adm d) * cases.length
      ≤ 2 * ((tuples cases n).countP (fun d => !decide d.Nodup) +
          (tuples cases n).countP (fun d => !d.all (fun c => decide c.Nodup))) * cases.length :=
        Nat.mul_le_mul_right _ (Nat.mul_le_mul_left 2 hUnion)
    _ = 2 * (tuples cases n).countP (fun d => !decide d.Nodup) * cases.length +
        2 * (tuples cases n).countP (fun d => !d.all (fun c => decide c.Nodup)) * cases.length := by
        rw [Nat.mul_add, Nat.add_mul]
    _ ≤ n * (n - 1) * K₀ ^ b * cases.length ^ n +
        n * (b * (b - 1)) * K₀ * subCases.length ^ (b - 1) * cases.length ^ n :=
        Nat.add_le_add h1 h2
    _ = (n * (n - 1) * K₀ ^ b + n * (b * (b - 1)) * K₀ * subCases.length ^ (b - 1)) * cases.length ^ n := by
        rw [Nat.add_mul]

/-! ## Theorem 14: Sub-Answers Binding + Distinct-Case Conditioning -/

section SubAnswers

variable {α β : Type} [DecidableEq β]

/-- A sub-answer worker: given the earlier `b`-subcase batches and the current `b`-subcase batch,
returns a `b`-list of sub-answers. -/
abbrev SubWorker (α β : Type) := List (List α) → List α → List β

/-- Whether sub-answer `ℓ` of `F seen` is blind (Definition 12): its value `(F seen x)[ℓ]?`
is the same for EVERY case `x` in `cases = tuples subCases b`. -/
def isBlindSub (cases : List (List α)) (F : SubWorker α β) (seen : List (List α)) (ℓ : Nat) : Bool :=
  cases.all fun a => cases.all fun b => (F seen a)[ℓ]? == (F seen b)[ℓ]?

/-- Every sub-answer of every trial in run `d` is valid (`valid₀` on each sub-case). -/
def subAllValid (valid₀ : α → β → Bool) (b : Nat) : SubWorker α β → List (List α) → Bool
  | _, [] => true
  | F, x :: rest =>
    decide ((F [] x).length = b) &&
      (x.zip (F [] x)).all (fun p => valid₀ p.1 p.2) &&
      subAllValid valid₀ b (fun seen => F (x :: seen)) rest

/-- Number of blind sub-answers across all trials of run `d`. -/
def subBlindCount (cases : List (List α)) (b : Nat) : SubWorker α β → List (List α) → Nat
  | _, [] => 0
  | F, x :: rest =>
    ((List.range b).countP (isBlindSub cases F [])) +
      subBlindCount cases b (fun seen => F (x :: seen)) rest

/-- Bijection between `tuples (tuples subCases b) n` and `tuples subCases (n * b)` via `flatten`. -/
private theorem map_flatten_tuples (subCases : List α) (b n : Nat) :
    (tuples (tuples subCases b) n).map List.flatten = tuples subCases (n * b) := by
  induction n with
  | zero => simp [tuples]
  | succ n ih =>
    have hMul : (n + 1) * b = b + n * b := by rw [Nat.add_mul, Nat.one_mul, Nat.add_comm]
    rw [hMul]
    have hAppend : ∀ (k m : Nat),
        (tuples subCases k).flatMap (fun xs => (tuples subCases m).map (xs ++ ·)) =
          tuples subCases (k + m) := by
      intro k m
      induction k with
      | zero => simp [tuples]
      | succ k ihk =>
        rw [Nat.succ_add, tuples, tuples, List.flatMap_assoc]
        congr 1; funext a
        rw [List.flatMap_map, ← ihk, List.map_flatMap]
        congr 1; funext xs
        rw [List.map_map]; rfl
    rw [← hAppend b (n * b), ← ih, tuples, List.map_flatMap]
    congr 1; funext x
    rw [List.map_map, List.map_map]
    rfl

/-- Splits a list of sub-cases into complete batches of size `b`, ignoring any trailing partial batch. -/
def chunkFuel (b : Nat) : Nat → List α → List (List α)
  | 0, _ => []
  | fuel + 1, xs =>
    if b = 0 then []
    else if xs.length < b then []
    else xs.take b :: chunkFuel b fuel (xs.drop b)

def chunkReverse (b : Nat) (xs : List α) : List (List α) :=
  chunkFuel b xs.length xs

private theorem chunkFuel_eq_of_le (b : Nat) :
    ∀ (f₁ f₂ : Nat) (xs : List α), xs.length ≤ f₁ → xs.length ≤ f₂ →
      chunkFuel b f₁ xs = chunkFuel b f₂ xs
  | 0, f₂, xs, h₁, _ => by
    cases xs with
    | nil => cases f₂ <;> simp [chunkFuel]
    | cons _ _ => simp at h₁
  | f₁ + 1, 0, xs, _, h₂ => by
    cases xs with
    | nil => simp [chunkFuel]
    | cons _ _ => simp at h₂
  | f₁ + 1, f₂ + 1, xs, h₁, h₂ => by
    simp only [chunkFuel]
    split
    · rfl
    · split
      · rfl
      · rename_i hNe hNotLt
        congr 1
        refine chunkFuel_eq_of_le b f₁ f₂ (xs.drop b) ?_ ?_ <;> (simp only [List.length_drop]; omega)

private theorem chunkReverse_small {b : Nat} (xs : List α) (hLt : xs.length < b) :
    chunkReverse b xs = [] := by
  unfold chunkReverse
  cases hLen : xs.length with
  | zero => rfl
  | succ k =>
    simp only [chunkFuel]
    have hNe : b ≠ 0 := by omega
    simp [hNe, hLen, show k + 1 < b by omega]

private theorem chunkReverse_append {b : Nat} (hb : 0 < b) (x : List α) (hx : x.length = b) (r : List α) :
    chunkReverse b (x ++ r) = x :: chunkReverse b r := by
  unfold chunkReverse
  have hLen : (x ++ r).length = (b - 1 + r.length) + 1 := by simp only [List.length_append, hx]; omega
  rw [hLen]
  simp only [chunkFuel]
  have hNe : b ≠ 0 := by omega
  have hNotLt : ¬ (x ++ r).length < b := by simp only [List.length_append, hx]; omega
  have hTake : (x ++ r).take b = x := by rw [← hx]; exact List.take_left
  have hDrop : (x ++ r).drop b = r := by rw [← hx]; exact List.drop_left
  simp only [hNe, ↓reduceIte, hNotLt, hTake, hDrop]
  congr 1
  exact chunkFuel_eq_of_le b (b - 1 + r.length) r.length r (by omega) (Nat.le_refl _)

/-- Translates a sub-answer worker `F` on `b`-batches into an adaptive single-subcase `Strategy`
on `n * b` sub-cases. When `seen` has length `i * b + ℓ`, its move checks whether sub-answer `ℓ`
of `F prevBatches` is constant across all cases `x ∈ cases`. -/
def subStrategy (cases : List (List α)) (b : Nat) (F : SubWorker α β) : Strategy α (Option β) :=
  fun seen =>
    let prev := chunkReverse b seen
    let ℓ := seen.length % b
    match cases.head? with
    | some x₀ =>
      if isBlindSub cases F prev ℓ then .blind ((F prev x₀)[ℓ]?)
      else .free (fun _ => none)
    | none => .free (fun _ => none)

private theorem range_succ_eq_cons (k : Nat) :
    List.range (k + 1) = 0 :: (List.range k).map (· + 1) := by
  induction k with
  | zero => rfl
  | succ m ih =>
    rw [List.range_succ]
    conv => lhs; rw [ih]
    rw [List.range_succ, List.map_append, List.map_singleton, List.cons_append]

private theorem subStrategy_blindCount_step (cases : List (List α)) (b : Nat) (hb : 0 < b)
    (F : SubWorker α β) (x : List α) (hx : x.length = b) (rest : List α)
    (hNonempty : cases ≠ []) :
    ∀ (k : Nat) (pref : List α), pref.length + k = b → pref ++ x.drop pref.length = x →
      blindCount (fun s => subStrategy cases b F (pref ++ s)) (x.drop pref.length ++ rest) =
        ((List.range k).countP (fun j => isBlindSub cases F [] (pref.length + j))) +
        blindCount (subStrategy cases b (fun seen => F (x :: seen))) rest := by
  intro k
  induction k with
  | zero =>
    intro pref hLen hPref
    have hDrop : x.drop pref.length = [] := List.drop_eq_nil_of_le (by omega)
    rw [hDrop, List.append_nil] at hPref
    rw [hDrop, List.nil_append]
    subst hPref
    simp only [List.range_zero, List.countP_nil, Nat.zero_add]
    have hAfter : (fun s => subStrategy cases b F (pref ++ s)) =
        subStrategy cases b (fun seen => F (pref :: seen)) := by
      funext s
      unfold subStrategy
      rw [chunkReverse_append hb pref hx s]
      have hMod : (pref ++ s).length % b = s.length % b := by
        simp only [List.length_append, hx, Nat.add_mod_left]
      rw [hMod]
      rfl
    rw [hAfter]
  | succ k ih =>
    intro pref hLen hPref
    have hLt : pref.length < x.length := by omega
    have hDropCons : x.drop pref.length = x[pref.length] :: x.drop (pref.length + 1) :=
      List.drop_eq_getElem_cons hLt
    rw [hDropCons, List.cons_append]
    simp only [blindCount]
    have hPreSmall : chunkReverse b pref = [] := chunkReverse_small pref (by omega)
    have hMod : pref.length % b = pref.length := Nat.mod_eq_of_lt (by omega)
    have hIsBlind : (subStrategy cases b F (pref ++ [])).isBlind = isBlindSub cases F [] pref.length := by
      simp only [List.append_nil, subStrategy, hPreSmall, hMod]
      cases cases with
      | nil => exact absurd rfl hNonempty
      | cons x₀ xs =>
        simp only [List.head?_cons]
        cases isBlindSub (x₀ :: xs) F [] pref.length <;> rfl
    have hNext : Strategy.after (fun s => subStrategy cases b F (pref ++ s)) x[pref.length] =
        fun s => subStrategy cases b F ((pref ++ [x[pref.length]]) ++ s) := by
      funext s; simp [Strategy.after, List.append_assoc]
    rw [hIsBlind, hNext]
    have hPref' : (pref ++ [x[pref.length]]).length + k = b := by simp; omega
    have hRejoin : (pref ++ [x[pref.length]]) ++ x.drop (pref ++ [x[pref.length]]).length = x := by
      rw [List.length_append, List.length_singleton, List.append_assoc, List.singleton_append,
        ← hDropCons, hPref]
    have hRec := ih (pref ++ [x[pref.length]]) hPref' hRejoin
    simp only [List.length_append, List.length_singleton] at hRec
    rw [hRec, range_succ_eq_cons, List.countP_cons, List.countP_map]
    have hShift : ((fun j => isBlindSub cases F [] (pref.length + j)) ∘ (· + 1)) =
        fun j => isBlindSub cases F [] (pref.length + 1 + j) := by
      funext j; simp only [Function.comp_apply]; congr 1; omega
    rw [hShift, Nat.add_zero]
    cases isBlindSub cases F [] pref.length <;> simp <;> omega

private theorem subStrategy_blindValid_step (valid₀ : α → β → Bool) (cases : List (List α))
    (b : Nat) (hb : 0 < b) (F : SubWorker α β) (x : List α) (hxMem : x ∈ cases) (hx : x.length = b)
    (rest : List α)
    (hOutLen : (F [] x).length = b)
    (hOutValid : (x.zip (F [] x)).all (fun p => valid₀ p.1 p.2) = true) :
    ∀ (k : Nat) (pref : List α), pref.length + k = b → pref ++ x.drop pref.length = x →
      blindValid (fun a ob => match ob with | some y => valid₀ a y | none => false)
        (subStrategy cases b (fun seen => F (x :: seen))) rest = true →
      blindValid (fun a ob => match ob with | some y => valid₀ a y | none => false)
        (fun s => subStrategy cases b F (pref ++ s)) (x.drop pref.length ++ rest) = true := by
  intro k
  induction k with
  | zero =>
    intro pref hLen hPref hRest
    have hDrop : x.drop pref.length = [] := List.drop_eq_nil_of_le (by omega)
    rw [hDrop, List.append_nil] at hPref
    rw [hDrop, List.nil_append]
    subst hPref
    have hAfter : (fun s => subStrategy cases b F (pref ++ s)) =
        subStrategy cases b (fun seen => F (pref :: seen)) := by
      funext s
      unfold subStrategy
      rw [chunkReverse_append hb pref hx s]
      have hMod : (pref ++ s).length % b = s.length % b := by
        simp only [List.length_append, hx, Nat.add_mod_left]
      rw [hMod]
      rfl
    rw [hAfter]; exact hRest
  | succ k ih =>
    intro pref hLen hPref hRest
    have hLt : pref.length < x.length := by omega
    have hDropCons : x.drop pref.length = x[pref.length] :: x.drop (pref.length + 1) :=
      List.drop_eq_getElem_cons hLt
    rw [hDropCons, List.cons_append]
    simp only [blindValid, Bool.and_eq_true]
    have hPreSmall : chunkReverse b pref = [] := chunkReverse_small pref (by omega)
    have hMod : pref.length % b = pref.length := Nat.mod_eq_of_lt (by omega)
    constructor
    · simp only [List.append_nil, subStrategy, hPreSmall, hMod]
      cases hCases : cases with
      | nil => simp [hCases] at hxMem
      | cons x₀ xs =>
        simp only [List.head?_cons]
        cases hBl : isBlindSub (x₀ :: xs) F [] pref.length
        · rfl
        · simp only [↓reduceIte, Move.blindValid]
          have hAll := List.all_eq_true.1 hBl x₀ (List.mem_cons_self ..)
          have hEqOpt := beq_iff_eq.1 (List.all_eq_true.1 hAll x (hCases ▸ hxMem))
          rw [hEqOpt]
          have hLtF : pref.length < (F [] x).length := by omega
          rw [List.getElem?_eq_getElem hLtF]
          have hZipMem : (x[pref.length], (F [] x)[pref.length]) ∈ x.zip (F [] x) := by
            have hZipLen : pref.length < (x.zip (F [] x)).length := by simp [List.length_zip]; omega
            have hGet : (x.zip (F [] x))[pref.length] = (x[pref.length], (F [] x)[pref.length]) :=
              List.getElem_zip
            rw [← hGet]
            exact List.getElem_mem hZipLen
          exact List.all_eq_true.1 hOutValid _ hZipMem
    · have hNext : Strategy.after (fun s => subStrategy cases b F (pref ++ s)) x[pref.length] =
          fun s => subStrategy cases b F ((pref ++ [x[pref.length]]) ++ s) := by
        funext s; simp [Strategy.after, List.append_assoc]
      rw [hNext]
      have hPref' : (pref ++ [x[pref.length]]).length + k = b := by simp; omega
      have hRejoin : (pref ++ [x[pref.length]]) ++ x.drop (pref ++ [x[pref.length]]).length = x := by
        rw [List.length_append, List.length_singleton, List.append_assoc, List.singleton_append,
          ← hDropCons, hPref]
      have hRec := ih (pref ++ [x[pref.length]]) hPref' hRejoin hRest
      simpa [List.length_append, List.length_singleton] using hRec

private theorem mem_of_mem_tuples' {γ : Type} {xs : List γ} {n : Nat} {t : List γ}
    (h : t ∈ tuples xs n) : ∀ x ∈ t, x ∈ xs := by
  induction n generalizing t with
  | zero => simp_all [tuples]
  | succ k ih =>
    simp only [tuples, List.mem_flatMap, List.mem_map] at h
    obtain ⟨a, ha, r, hr, rfl⟩ := h
    intro x hx
    rcases List.mem_cons.1 hx with rfl | hx
    · exact ha
    · exact ih hr x hx

/-- **Theorem 14, unconditioned sub-answers form:**
If no sub-answer is valid for more than `K₀` of the `N₀` sub-cases (`δ₀ = K₀ / N₀`), then for any
sub-answer worker `F` on `n` trials of `b ≥ 1` independent sub-cases each,
`count(subAllValid ∧ m ≤ subBlindCount) * N₀^m ≤ K₀^m * (N₀^b)^n`. -/
theorem blind_subanswers_prob (valid₀ : α → β → Bool) (subCases : List α) (K₀ : Nat)
    (hK₀ : ∀ y, subCases.countP (valid₀ · y) ≤ K₀) (n b m : Nat) (hb : 0 < b)
    (F : SubWorker α β) :
    (tuples (tuples subCases b) n).countP
        (fun d => subAllValid valid₀ b F d && decide (m ≤ subBlindCount (tuples subCases b) b F d)) *
        subCases.length ^ m ≤
      K₀ ^ m * (tuples subCases b).length ^ n := by
  cases hSub : subCases with
  | nil =>
    let cases := tuples ([] : List α) b
    have hCasesEmpty : cases = [] := by
      have : cases.length = 0 := by
        change (tuples [] b).length = 0
        rw [length_tuples]; exact Nat.zero_pow hb
      exact List.eq_nil_of_length_eq_zero this
    change (tuples cases n).countP
        (fun d => subAllValid valid₀ b F d && decide (m ≤ subBlindCount cases b F d)) *
        ([] : List α).length ^ m ≤ K₀ ^ m * cases.length ^ n
    cases n with
    | zero => cases m <;> simp [cases, hCasesEmpty, tuples, subAllValid, subBlindCount]
    | succ k =>
      have hEmpty : tuples cases (k + 1) = [] := by
        have : (tuples cases (k + 1)).length = 0 := by rw [length_tuples, hCasesEmpty]; simp
        exact List.eq_nil_of_length_eq_zero this
      rw [hEmpty]; simp
  | cons s₀ ss =>
    let cases := tuples (s₀ :: ss) b
    change (tuples cases n).countP
        (fun d => subAllValid valid₀ b F d && decide (m ≤ subBlindCount cases b F d)) *
        (s₀ :: ss).length ^ m ≤ K₀ ^ m * cases.length ^ n
    have hSubPos : 0 < (s₀ :: ss).length := Nat.zero_lt_succ _
    have hCasesNonempty : cases ≠ [] := by
      intro hE
      have hLen : cases.length = 0 := by simp [hE]
      have hLen2 : cases.length = (s₀ :: ss).length ^ b := by
        change (tuples (s₀ :: ss) b).length = _; exact length_tuples _ _
      have := Nat.pow_pos hSubPos (n := b)
      omega
    let validOpt : α → Option β → Bool := fun a ob => match ob with | some y => valid₀ a y | none => false
    have hKOpt : ∀ oy, (s₀ :: ss).countP (validOpt · oy) ≤ K₀ := by
      intro oy
      cases oy with
      | none => simp [validOpt]
      | some y => exact hSub ▸ hK₀ y
    have hMain := blind_answers_prob validOpt (s₀ :: ss) K₀ hKOpt (n * b) m (subStrategy cases b F)
    have hFlat : (tuples cases n).map List.flatten = tuples (s₀ :: ss) (n * b) := by
      change (tuples (tuples (s₀ :: ss) b) n).map List.flatten = _
      exact map_flatten_tuples (s₀ :: ss) b n
    rw [← hFlat, List.countP_map] at hMain
    have hMono : (tuples cases n).countP
        (fun d => subAllValid valid₀ b F d && decide (m ≤ subBlindCount cases b F d)) ≤
        (tuples cases n).countP
          ((fun t => blindValid validOpt (subStrategy cases b F) t &&
            decide (m ≤ blindCount (subStrategy cases b F) t)) ∘ List.flatten) := by
      refine List.countP_mono_left fun d hd hGood => ?_
      simp only [Function.comp_apply, Bool.and_eq_true, decide_eq_true_eq] at hGood ⊢
      have hMem := mem_of_mem_tuples' hd
      have hMatch : ∀ (l : List (List α)) (G : SubWorker α β),
          (∀ x ∈ l, x ∈ cases) →
          subAllValid valid₀ b G l = true →
          blindValid validOpt (subStrategy cases b G) l.flatten = true ∧
          blindCount (subStrategy cases b G) l.flatten = subBlindCount cases b G l := by
        intro l
        induction l with
        | nil => intro G _ _; exact ⟨rfl, rfl⟩
        | cons x xs ihl =>
          intro G hIn hVal
          simp only [subAllValid, Bool.and_eq_true, decide_eq_true_eq] at hVal
          obtain ⟨⟨hLenF, hZip⟩, hValRest⟩ := hVal
          have hxMem : x ∈ cases := hIn x (List.mem_cons_self ..)
          have hxLen : x.length = b := length_of_mem_tuples hxMem
          obtain ⟨hBV, hBC⟩ := ihl (fun seen => G (x :: seen))
            (fun y hy => hIn y (List.mem_cons_of_mem _ hy)) hValRest
          have hStepV := subStrategy_blindValid_step valid₀ cases b hb G x hxMem hxLen xs.flatten
            hLenF hZip b [] (by simp) (by simp) hBV
          have hStepC := subStrategy_blindCount_step cases b hb G x hxLen xs.flatten hCasesNonempty
            b [] (by simp) (by simp)
          simp only [List.drop_zero, List.nil_append, List.length_nil, Nat.zero_add] at hStepV hStepC
          exact ⟨hStepV, by simp only [List.flatten_cons, subBlindCount, hStepC, hBC]⟩
      obtain ⟨hBV, hBC⟩ := hMatch d F hMem hGood.1
      exact ⟨hBV, hBC ▸ hGood.2⟩
    have hPowEq : (s₀ :: ss).length ^ (n * b) = cases.length ^ n := by
      have hL : cases.length = (s₀ :: ss).length ^ b := by
        change (tuples (s₀ :: ss) b).length = _; exact length_tuples _ _
      rw [hL, Nat.mul_comm, Nat.pow_mul]
    rw [hPowEq] at hMain
    exact Nat.le_trans (Nat.mul_le_mul_right _ hMono) hMain

/-- **Theorem 14 (Binding on distinct cases, sub-answers):**
Composes `blind_subanswers_prob` with Lemma 13 (`conditioning_compose`). Dividing both sides by
`T^R * A * N₀^m` reads:
`Pr[admissible draw found in R attempts ∧ all valid ∧ ≥ m blind sub-answers] ≤ δ₀^m / (1 - χ)`. -/
theorem blind_subanswers_conditioned (valid₀ : α → β → Bool) (subCases : List α) (K₀ : Nat)
    (hK₀ : ∀ y, subCases.countP (valid₀ · y) ≤ K₀) (n b m R : Nat) (hb : 0 < b)
    (adm : List (List α) → Bool) (F : SubWorker α β) :
    let cases := tuples subCases b
    let draws := tuples cases n
    let E : List (List α) → Bool :=
      fun d => subAllValid valid₀ b F d && decide (m ≤ subBlindCount cases b F d)
    retryWeight draws.length (draws.countP adm) R *
        draws.countP (fun d => adm d && E d) * draws.countP adm * subCases.length ^ m ≤
      K₀ ^ m * draws.length ^ (R + 1) := by
  intro cases draws E
  have hUncond : draws.countP E * subCases.length ^ m ≤ K₀ ^ m * draws.length := by
    change (tuples (tuples subCases b) n).countP E * subCases.length ^ m ≤
      K₀ ^ m * (tuples (tuples subCases b) n).length
    rw [length_tuples]
    exact blind_subanswers_prob valid₀ subCases K₀ hK₀ n b m hb F
  exact conditioning_compose draws adm E R (K₀ ^ m) (subCases.length ^ m) hUncond

/-- **Theorem 14 (Whole-trial blindness on distinct cases):**
Composes `worker_blind_count` with Lemma 13 (`conditioning_compose`) for exact `δ^m / (1 - χ)`. -/
theorem blind_trials_conditioned (valid : α → β → Bool) (cases : List α) (K : Nat)
    (hK : ∀ y, cases.countP (valid · y) ≤ K) (n m R : Nat)
    (adm : List α → Bool) (F : List α → α → β) :
    let draws := tuples cases n
    let E : List α → Bool :=
      fun t => workerAllValid valid F t && decide (m ≤ workerBlindCount cases F t)
    retryWeight draws.length (draws.countP adm) R *
        draws.countP (fun t => adm t && E t) * draws.countP adm * cases.length ^ m ≤
      K ^ m * draws.length ^ (R + 1) := by
  intro draws E
  have hProb : draws.countP E * cases.length ^ m ≤ K ^ m * draws.length := by
    by_cases hne : cases = []
    · subst hne
      cases n <;> cases m <;> simp [draws, E, tuples, workerAllValid, workerBlindCount]
    · have h1 := worker_blind_count valid cases K hK n m F
      by_cases hmn : m ≤ n
      · rw [length_tuples]
        have hMul := Nat.mul_le_mul_right (cases.length ^ m) h1
        have hPow : cases.length ^ (n - m) * cases.length ^ m = cases.length ^ n := by
          rw [← Nat.pow_add]; congr 1; omega
        simpa [Nat.mul_assoc, hPow] using hMul
      · have hZero : draws.countP E = 0 := by
          refine List.countP_eq_zero.2 fun t ht hE => ?_
          simp only [E, Bool.and_eq_true, decide_eq_true_eq] at hE
          have hLen : t.length = n := length_of_mem_tuples ht
          have hBound : ∀ (l : List α) (G : List α → α → β), workerBlindCount cases G l ≤ l.length := by
            intro l; induction l with
            | nil => intro G; simp [workerBlindCount]
            | cons x xs ihl =>
              intro G; simp only [workerBlindCount, List.length_cons]
              have := ihl (fun seen => G (x :: seen))
              split <;> omega
          have := hBound t F
          omega
        simp [hZero]
  exact conditioning_compose draws adm E R (K ^ m) (cases.length ^ m) hProb

end SubAnswers

/-! ## Proposition 15: Prepared Answers on Distinct Cases -/

/-- **Proposition 15 (Prepared answers on distinct cases):**
Composes `prepared_answers_prob` with Lemma 13 (`conditioning_compose`). Dividing both sides by
`T^R * A * N^m` reads:
`Pr[admissible draw found in R attempts ∧ ≥ m valid prepared hits] ≤ choose n m · δ^m / (1 - χ)`. -/
theorem prepared_answers_conditioned {α β : Type} (valid : α → β → Bool) (cases : List α) (K : Nat)
    (hK : ∀ y, cases.countP (valid · y) ≤ K) (n m R : Nat) (adm : List α → Bool)
    (prepared : List α → β) (uses : List α → α → Bool) :
    let draws := tuples cases n
    let E : List α → Bool := fun t => decide (m ≤ preparedHits valid prepared uses t)
    retryWeight draws.length (draws.countP adm) R *
        draws.countP (fun t => adm t && E t) * draws.countP adm * cases.length ^ m ≤
      choose n m * K ^ m * draws.length ^ (R + 1) := by
  intro draws E
  have hUncond : draws.countP E * cases.length ^ m ≤ choose n m * K ^ m * draws.length := by
    change (tuples cases n).countP E * cases.length ^ m ≤ _
    rw [length_tuples]
    exact prepared_answers_prob valid cases K hK n m prepared uses
  exact conditioning_compose draws adm E R (choose n m * K ^ m) (cases.length ^ m) hUncond

/-! ## Stored Answers Bound (`n · M · 2^{-η} / (1 - χ)`) -/

/-- Whether some trial `i` receives a case belonging to worker `i`'s stored table `table seen`. -/
def tableHit {α : Type} [DecidableEq α] : (List α → List α) → List α → Bool
  | _, [] => false
  | table, x :: rest => decide (x ∈ table []) || tableHit (fun seen => table (x :: seen)) rest

/-- **Stored answers, unconditioned form:**
For an adaptive lookup table of size at most `M` per trial and a case distribution with min-entropy
`2^{-η} = K_max / N`, at most `n · M · K_max · N^{n-1}` runs hit the table in any trial
(written without subtraction as `count(tableHit) * N ≤ n * M * K_max * N^n`). -/
theorem stored_answers_prob {α : Type} [DecidableEq α] (cases : List α) (K_max M : Nat)
    (hMax : ∀ a, cases.countP (fun x => decide (x = a)) ≤ K_max) (n : Nat)
    (table : List α → List α) (hSize : ∀ seen, (table seen).length ≤ M) :
    (tuples cases n).countP (tableHit table) * cases.length ≤
      n * M * K_max * cases.length ^ n := by
  induction n generalizing table with
  | zero => simp [tuples, tableHit]
  | succ k ih =>
    have hStep : (tuples cases (k + 1)).countP (tableHit table) * cases.length ≤
        M * K_max * cases.length ^ (k + 1) +
        cases.length * (k * M * K_max * cases.length ^ k) := by
      rw [tuples]
      have hFlat : ∀ (xs : List α),
          (xs.flatMap fun x => (tuples cases k).map (x :: ·)).countP (tableHit table) * cases.length ≤
            xs.countP (fun x => decide (x ∈ table [])) * cases.length ^ (k + 1) +
            xs.length * (k * M * K_max * cases.length ^ k) := by
        intro xs
        induction xs with
        | nil => simp
        | cons x xs ihx =>
          simp only [List.flatMap_cons, List.countP_append, List.countP_map, List.countP_cons,
            List.length_cons, Nat.add_mul, Nat.one_mul]
          have hEq0 : (tableHit table ∘ (x :: ·)) =
              fun r => decide (x ∈ table []) || tableHit (fun seen => table (x :: seen)) r := rfl
          rw [hEq0]
          by_cases hMem : x ∈ table []
          · simp only [hMem, decide_true, Bool.true_or, ↓reduceIte, Nat.one_mul]
            have hAll : (tuples cases k).countP (fun _ => true) = cases.length ^ k := by
              rw [List.countP_eq_length.2 (fun _ _ => rfl), length_tuples]
            rw [hAll, show cases.length ^ k * cases.length = cases.length ^ (k + 1) from (Nat.pow_succ _ _).symm]
            omega
          · simp only [hMem, decide_false, Bool.false_or, Bool.false_eq_true, ↓reduceIte,
              Nat.add_zero, Nat.zero_mul]
            have hRec := ih (fun seen => table (x :: seen)) (fun seen => hSize (x :: seen))
            have hEta : (fun r => tableHit (fun seen => table (x :: seen)) r) =
                tableHit (fun seen => table (x :: seen)) := rfl
            rw [hEta]
            omega
      have h1 := hFlat cases
      have hHit : cases.countP (fun x => decide (x ∈ table [])) ≤ M * K_max :=
        Nat.le_trans (countP_mem_le_mul cases (table []) K_max hMax)
          (Nat.mul_le_mul_right K_max (hSize []))
      have h2 := Nat.mul_le_mul_right (cases.length ^ (k + 1)) hHit
      omega
    calc (tuples cases (k + 1)).countP (tableHit table) * cases.length
        ≤ M * K_max * cases.length ^ (k + 1) +
            cases.length * (k * M * K_max * cases.length ^ k) := hStep
      _ = (1 + k) * M * K_max * cases.length ^ (k + 1) := by
          rw [Nat.add_mul, Nat.add_mul, Nat.add_mul, Nat.one_mul, Nat.pow_succ]
          congr 1; ac_rfl
      _ = (k + 1) * M * K_max * cases.length ^ (k + 1) := by rw [Nat.add_comm 1 k]

/-- **Stored answers on distinct cases (`n · M · 2^{-η} / (1 - χ)`):** -/
theorem stored_answers_conditioned {α : Type} [DecidableEq α] (cases : List α) (K_max M : Nat)
    (hMax : ∀ a, cases.countP (fun x => decide (x = a)) ≤ K_max) (n R : Nat) (adm : List α → Bool)
    (table : List α → List α) (hSize : ∀ seen, (table seen).length ≤ M) :
    let draws := tuples cases n
    retryWeight draws.length (draws.countP adm) R *
        draws.countP (fun t => adm t && tableHit table t) * draws.countP adm * cases.length ≤
      n * M * K_max * draws.length ^ (R + 1) := by
  intro draws
  have hUncond : draws.countP (tableHit table) * cases.length ≤ n * M * K_max * draws.length := by
    change (tuples cases n).countP (tableHit table) * cases.length ≤ _
    rw [length_tuples]
    exact stored_answers_prob cases K_max M hMax n table hSize
  exact conditioning_compose draws adm (tableHit table) R (n * M * K_max) cases.length hUncond

/-! ## Leak Cost Bound (`2^β · δ^m / (1 - χ)`) -/

/-- Weighted union bound over `L` indexed predicates `P : Fin L → γ → Bool`. -/
private theorem countP_any_fin_mul_le {γ : Type} (l : List γ) (W B : Nat) :
    ∀ (L : Nat) (P : Fin L → γ → Bool), (∀ i : Fin L, l.countP (P i) * W ≤ B) →
      l.countP (fun x => (List.finRange L).any (fun i => P i x)) * W ≤ L * B
  | 0, _, _ => by simp
  | k + 1, P, hB => by
    have hSplit : l.countP (fun x => (List.finRange (k + 1)).any (fun i => P i x)) ≤
        l.countP (P ⟨0, Nat.zero_lt_succ k⟩) +
        l.countP (fun x => (List.finRange k).any (fun i => P i.succ x)) :=
      countP_le_add_of_imp l _ _ _ fun x _ hx => by
        rw [List.finRange_succ, List.any_cons, List.any_map, Bool.or_eq_true] at hx
        exact hx
    have hMul := Nat.mul_le_mul_right W hSplit
    rw [Nat.add_mul] at hMul
    have hHead := hB ⟨0, Nat.zero_lt_succ k⟩
    have hTail := countP_any_fin_mul_le l W B k (fun i => P i.succ) (fun i => hB i.succ)
    rw [Nat.add_mul, Nat.one_mul, Nat.add_comm (k * B)]
    omega

/-- **Leak cost, unconditioned form:**
If workers also observe a side-channel quantity `Γ : List α → Fin L` taking at most `L = 2^β`
values, the guessing bound multiplies by at most `L`:
`count(valid ∧ ≥ m blind given Γ) * N^m ≤ L * K^m * N^n`. -/
theorem leak_cost_prob {α β : Type} [DecidableEq β] (valid : α → β → Bool) (cases : List α)
    (K : Nat) (hK : ∀ y, cases.countP (valid · y) ≤ K) (n m L : Nat)
    (Γ : List α → Fin L) (F : Fin L → List α → α → β) :
    (tuples cases n).countP
        (fun t => workerAllValid valid (F (Γ t)) t &&
          decide (m ≤ workerBlindCount cases (F (Γ t)) t)) *
        cases.length ^ m ≤
      L * K ^ m * cases.length ^ n := by
  let P : Fin L → List α → Bool := fun γ t =>
    workerAllValid valid (F γ) t && decide (m ≤ workerBlindCount cases (F γ) t)
  have hPoint : (tuples cases n).countP (fun t => P (Γ t) t) ≤
      (tuples cases n).countP (fun t => (List.finRange L).any fun γ => P γ t) :=
    List.countP_mono_left fun t _ h => List.any_eq_true.2 ⟨Γ t, List.mem_finRange _, h⟩
  have hEach : ∀ γ : Fin L, (tuples cases n).countP (P γ) * cases.length ^ m ≤ K ^ m * cases.length ^ n := by
    intro γ
    by_cases hne : cases = []
    · subst hne; cases n <;> cases m <;> simp [P, tuples, workerAllValid, workerBlindCount]
    · by_cases hmn : m ≤ n
      · have h1 := worker_blind_count valid cases K hK n m (F γ)
        have hMul := Nat.mul_le_mul_right (cases.length ^ m) h1
        have hPow : cases.length ^ (n - m) * cases.length ^ m = cases.length ^ n := by
          rw [← Nat.pow_add]; congr 1; omega
        simpa [P, Nat.mul_assoc, hPow] using hMul
      · have hZero : (tuples cases n).countP (P γ) = 0 := by
          refine List.countP_eq_zero.2 fun t ht hE => ?_
          simp only [P, Bool.and_eq_true, decide_eq_true_eq] at hE
          have hLen : t.length = n := length_of_mem_tuples ht
          have hBound : ∀ (l : List α) (G : List α → α → β), workerBlindCount cases G l ≤ l.length := by
            intro l; induction l with
            | nil => intro G; simp [workerBlindCount]
            | cons x xs ihl =>
              intro G; simp only [workerBlindCount, List.length_cons]
              have := ihl (fun seen => G (x :: seen)); split <;> omega
          have := hBound t (F γ); omega
        simp [hZero]
  have hUnion := countP_any_fin_mul_le (tuples cases n) (cases.length ^ m)
    (K ^ m * cases.length ^ n) L P hEach
  calc (tuples cases n).countP (fun t => P (Γ t) t) * cases.length ^ m
      ≤ (tuples cases n).countP (fun t => (List.finRange L).any fun γ => P γ t) * cases.length ^ m :=
        Nat.mul_le_mul_right _ hPoint
    _ ≤ L * (K ^ m * cases.length ^ n) := hUnion
    _ = L * K ^ m * cases.length ^ n := by ac_rfl

/-- **Leak cost on distinct cases (`2^β · δ^m / (1 - χ)`):** -/
theorem leak_cost_conditioned {α β : Type} [DecidableEq β] (valid : α → β → Bool) (cases : List α)
    (K : Nat) (hK : ∀ y, cases.countP (valid · y) ≤ K) (n m L R : Nat) (adm : List α → Bool)
    (Γ : List α → Fin L) (F : Fin L → List α → α → β) :
    let draws := tuples cases n
    let E : List α → Bool := fun t =>
      workerAllValid valid (F (Γ t)) t && decide (m ≤ workerBlindCount cases (F (Γ t)) t)
    retryWeight draws.length (draws.countP adm) R *
        draws.countP (fun t => adm t && E t) * draws.countP adm * cases.length ^ m ≤
      L * K ^ m * draws.length ^ (R + 1) := by
  intro draws E
  have hUncond : draws.countP E * cases.length ^ m ≤ L * K ^ m * draws.length := by
    change (tuples cases n).countP E * cases.length ^ m ≤ _
    rw [length_tuples]
    exact leak_cost_prob valid cases K hK n m L Γ F
  exact conditioning_compose draws adm E R (L * K ^ m) (cases.length ^ m) hUncond

#print axioms retry_sum_identity
#print axioms conditioning_retry_bound
#print axioms conditioning_compose
#print axioms one_in_a_million_check
#print axioms collision_count_multiset
#print axioms batched_collision_bound
#print axioms blind_subanswers_prob
#print axioms blind_subanswers_conditioned
#print axioms blind_trials_conditioned
#print axioms prepared_answers_conditioned
#print axioms stored_answers_prob
#print axioms stored_answers_conditioned
#print axioms leak_cost_prob
#print axioms leak_cost_conditioned

end CertifiedTiming.DistinctBounds
