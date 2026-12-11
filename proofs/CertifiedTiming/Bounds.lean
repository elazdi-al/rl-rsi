import CertifiedTiming.Verifier

/-!
# Guessing Bound and Honest-Acceptance Bound

The soundness theorems of `Guarantee.lean` and `Verifier.lean` hold for a verifier that always pays
zero. This file adds the two statements that such a verifier does not satisfy.

* **Guessing does not pay.** The case distribution is a finite list of equally weighted cases and
  validity is a decidable relation between a case and an output. If no output is valid for more than
  `K` of the `N` cases, then among the `N ^ n` runs of `n` trials, at most `K ^ m * N ^ (n - m)` have
  every blind answer valid and at least `m` blind answers (`blind_answers_count`), whatever the
  worker does in its other trials and however it chooses, from the earlier cases, which trials to
  answer blindly. `prepared_answers_count` is the bound with the factor `choose n m` for answers
  prepared in advance that the worker falls back to after seeing its case.
* **Honest fast submissions are paid.** `ClockModel.upperBound_le_honestUpper` and
  `ClockModel.honestLower_le_lowerBound` bound the certified bounds by explicit functions of the true
  durations. `speedupRule_pays_honest` and `deadlineRule_pays_honest` turn them into a sufficient
  condition for the rule to pay, and `honest_speedup_archive_paid` and `honest_deadline_archive_paid`
  state it for `verifyRun`, the payout function of the binary.

The hash function and the random oracle are not modeled: the guessing bound is about cases and
validity only, so the hash term of the brief's binding theorem does not appear.
-/

namespace CertifiedTiming

/-! ## Guessing, as Counting -/

section Guessing

variable {α β : Type}

/-- All runs of `n` trials: the `n`-tuples of cases drawn from `cases`, first trial first. With
`cases` read as a multiset of equally weighted cases, each tuple has probability
`1 / cases.length ^ n`. -/
def tuples (cases : List α) : Nat → List (List α)
  | 0 => [[]]
  | n + 1 => cases.flatMap fun x => (tuples cases n).map (x :: ·)

private theorem countP_flatMap_le {γ : Type} (cases : List α) (f : α → List γ) (p : γ → Bool)
    (q : α → Bool) (W A B : Nat)
    (hA : ∀ x ∈ cases, q x = true → (f x).countP p * W ≤ A)
    (hB : ∀ x ∈ cases, q x = false → (f x).countP p * W ≤ B) :
    (cases.flatMap f).countP p * W ≤ cases.countP q * A + cases.length * B := by
  induction cases with
  | nil => simp
  | cons x xs ih =>
    have ih := ih (fun y hy => hA y (List.mem_cons_of_mem _ hy))
      (fun y hy => hB y (List.mem_cons_of_mem _ hy))
    simp only [List.flatMap_cons, List.countP_append, List.countP_cons, List.length_cons,
      Nat.add_mul]
    cases hq : q x
    · have := hB x (List.mem_cons_self ..) hq
      simp only [Bool.false_eq_true, ↓reduceIte, Nat.zero_mul, Nat.one_mul]
      omega
    · have := hA x (List.mem_cons_self ..) hq
      simp only [↓reduceIte, Nat.one_mul]
      omega

/-- There are `N ^ n` runs of `n` trials over `N` cases. -/
theorem length_tuples (cases : List α) (n : Nat) : (tuples cases n).length = cases.length ^ n := by
  induction n with
  | zero => rfl
  | succ n ih =>
    have h : ∀ xs : List α, (xs.flatMap fun x => (tuples cases n).map (x :: ·)).length =
        xs.length * cases.length ^ n := by
      intro xs
      induction xs with
      | nil => simp
      | cons x xs ihx => simp [List.flatMap_cons, ihx, ih, Nat.add_mul, Nat.add_comm]
    rw [tuples, h, Nat.pow_succ, Nat.mul_comm]

private theorem length_of_mem_tuples {cases : List α} {n : Nat} {t : List α}
    (h : t ∈ tuples cases n) : t.length = n := by
  induction n generalizing t with
  | zero => simp_all [tuples]
  | succ n ih =>
    simp only [tuples, List.mem_flatMap, List.mem_map] at h
    obtain ⟨_, _, t', ht', rfl⟩ := h
    simp [ih ht']

/-- What a worker does in one trial. A `blind` answer is fixed before the case of the trial is
disclosed. A `free` answer may depend on that case. -/
inductive Move (α β : Type)
  | blind (y : β)
  | free (g : α → β)

/-- The output a move produces on the case `x`. -/
def Move.output : Move α β → α → β
  | .blind y, _ => y
  | .free g, x => g x

def Move.isBlind : Move α β → Bool
  | .blind _ => true
  | .free _ => false

/-- A blind move is valid for `x` iff its fixed output is. A free move is not constrained. -/
def Move.blindValid (valid : α → β → Bool) : Move α β → α → Bool
  | .blind y, x => valid x y
  | .free _, _ => true

/-- An adaptive strategy maps the cases of the earlier trials, in order, to the move of the next
trial. Whether a trial is blind, and a blind output, depend on the earlier cases only. -/
abbrev Strategy (α β : Type) := List α → Move α β

/-- The strategy that remains after the first trial met the case `x`. -/
def Strategy.after (σ : Strategy α β) (x : α) : Strategy α β := fun seen => σ (x :: seen)

/-- Number of blind trials when `σ` meets the cases of a run in order. -/
def blindCount : Strategy α β → List α → Nat
  | _, [] => 0
  | σ, x :: t => (if (σ []).isBlind then 1 else 0) + blindCount (σ.after x) t

/-- Every blind answer of the run is valid for the case of its trial. -/
def blindValid (valid : α → β → Bool) : Strategy α β → List α → Bool
  | _, [] => true
  | σ, x :: t => (σ []).blindValid valid x && blindValid valid (σ.after x) t

/-- Every answer of the run, blind or free, is valid for the case of its trial. -/
def allValid (valid : α → β → Bool) : Strategy α β → List α → Bool
  | _, [] => true
  | σ, x :: t => valid x ((σ []).output x) && allValid valid (σ.after x) t

private theorem blindValid_of_allValid (valid : α → β → Bool) (σ : Strategy α β) (t : List α)
    (h : allValid valid σ t = true) : blindValid valid σ t = true := by
  induction t generalizing σ with
  | nil => rfl
  | cons x t ih =>
    simp only [allValid, Bool.and_eq_true] at h
    simp only [blindValid, Bool.and_eq_true]
    refine ⟨?_, ih _ h.2⟩
    cases hσ : σ [] <;> simp_all [Move.blindValid, Move.output]

private theorem pow_bound {c F N n m : Nat} (hN : 0 < N) (h : c * N ^ m ≤ F * N ^ n) :
    c ≤ F * N ^ (n - m) := by
  by_cases hmn : m ≤ n
  · have hsplit : N ^ n = N ^ (n - m) * N ^ m := by rw [← Nat.pow_add]; congr 1; omega
    rw [hsplit, ← Nat.mul_assoc] at h
    exact Nat.le_of_mul_le_mul_right h (Nat.pow_pos hN)
  · have hzero : n - m = 0 := by omega
    rw [hzero, Nat.pow_zero, Nat.mul_one]
    exact Nat.le_of_mul_le_mul_right
      (Nat.le_trans h (Nat.mul_le_mul_left F (Nat.pow_le_pow_right hN (by omega))))
      (Nat.pow_pos hN)

/-- **Guessing bound, probability form (the brief's binding theorem without the hash term).** Let no
output be valid for more than `K` of the `N` cases, so a blind answer is valid with probability at
most `K / N`. Then the fraction of the `N ^ n` runs in which every blind answer is valid and at least
`m` answers are blind is at most `(K / N) ^ m`, for every adaptive strategy. -/
theorem blind_answers_prob (valid : α → β → Bool) (cases : List α) (K : Nat)
    (hK : ∀ y, cases.countP (valid · y) ≤ K) (n m : Nat) (σ : Strategy α β) :
    (tuples cases n).countP (fun t => blindValid valid σ t && decide (m ≤ blindCount σ t)) *
        cases.length ^ m ≤ K ^ m * cases.length ^ n := by
  induction n generalizing m σ with
  | zero => cases m <;> simp [tuples, blindValid, blindCount]
  | succ n ih =>
    rw [tuples]
    cases hσ : σ [] with
    | blind y =>
      cases m with
      | zero =>
        have h := countP_flatMap_le cases (fun x => (tuples cases n).map (x :: ·))
          (fun t => blindValid valid σ t && decide (0 ≤ blindCount σ t)) (valid · y) 1
          (cases.length ^ n) 0
          (fun x _ _ => by
            rw [List.countP_map, Nat.mul_one]
            exact Nat.le_trans List.countP_le_length (Nat.le_of_eq (length_tuples cases n)))
          (fun x _ hx => by
            rw [List.countP_map]
            simp [Function.comp_def, blindValid, hσ, Move.blindValid, hx])
        have hk : cases.countP (valid · y) ≤ cases.length := List.countP_le_length
        calc _ ≤ cases.countP (valid · y) * cases.length ^ n := by simpa using h
          _ ≤ cases.length * cases.length ^ n := Nat.mul_le_mul_right _ hk
          _ = K ^ 0 * cases.length ^ (n + 1) := by rw [Nat.pow_succ, Nat.pow_zero]; ac_rfl
      | succ m =>
        have h := countP_flatMap_le cases (fun x => (tuples cases n).map (x :: ·))
          (fun t => blindValid valid σ t && decide (m + 1 ≤ blindCount σ t)) (valid · y)
          (cases.length ^ m) (K ^ m * cases.length ^ n) 0
          (fun x _ hx => by
            rw [List.countP_map]
            have := ih m (σ.after x)
            have heq : ((fun t => blindValid valid σ t && decide (m + 1 ≤ blindCount σ t)) ∘
                (x :: ·)) = fun t => blindValid valid (σ.after x) t &&
                  decide (m ≤ blindCount (σ.after x) t) := by
              funext t
              have hd : decide (m + 1 ≤ 1 + blindCount (σ.after x) t) =
                  decide (m ≤ blindCount (σ.after x) t) := decide_eq_decide.2 (by omega)
              simp [blindValid, blindCount, hσ, Move.blindValid, Move.isBlind, hx, hd]
            rw [heq]
            exact this)
          (fun x _ hx => by
            rw [List.countP_map]
            simp [Function.comp_def, blindValid, hσ, Move.blindValid, hx])
        have hk := hK y
        calc _ = (cases.flatMap fun x => (tuples cases n).map (x :: ·)).countP
              (fun t => blindValid valid σ t && decide (m + 1 ≤ blindCount σ t)) *
              cases.length ^ m * cases.length := by rw [Nat.pow_succ, Nat.mul_assoc]
          _ ≤ cases.countP (valid · y) * (K ^ m * cases.length ^ n) * cases.length :=
            Nat.mul_le_mul_right _ (by simpa using h)
          _ ≤ K * (K ^ m * cases.length ^ n) * cases.length :=
            Nat.mul_le_mul_right _ (Nat.mul_le_mul_right _ hk)
          _ = K ^ (m + 1) * cases.length ^ (n + 1) := by rw [Nat.pow_succ, Nat.pow_succ]; ac_rfl
    | free g =>
      have h := countP_flatMap_le cases (fun x => (tuples cases n).map (x :: ·))
        (fun t => blindValid valid σ t && decide (m ≤ blindCount σ t)) (fun _ => false)
        (cases.length ^ m) 0 (K ^ m * cases.length ^ n)
        (fun x _ hx => by cases hx)
        (fun x _ _ => by
          rw [List.countP_map]
          have := ih m (σ.after x)
          have heq : ((fun t => blindValid valid σ t && decide (m ≤ blindCount σ t)) ∘
              (x :: ·)) = fun t => blindValid valid (σ.after x) t &&
                decide (m ≤ blindCount (σ.after x) t) := by
            funext t
            simp [blindValid, blindCount, hσ, Move.blindValid, Move.isBlind]
          rw [heq]
          exact this)
      calc _ ≤ cases.length * (K ^ m * cases.length ^ n) := by simpa using h
        _ = K ^ m * cases.length ^ (n + 1) := by rw [Nat.pow_succ]; ac_rfl

/-- **Guessing bound, counting form.** If no output is valid for more than `K` of the `N` cases,
at most `K ^ m * N ^ (n - m)` of the `N ^ n` runs have every blind answer valid and at least `m`
blind answers. The free answers are not constrained, so the bound holds whatever they depend on. -/
theorem blind_answers_count (valid : α → β → Bool) (cases : List α) (K : Nat)
    (hK : ∀ y, cases.countP (valid · y) ≤ K) (n m : Nat) (σ : Strategy α β) :
    (tuples cases n).countP (fun t => blindValid valid σ t && decide (m ≤ blindCount σ t)) ≤
      K ^ m * cases.length ^ (n - m) := by
  cases cases with
  | nil => cases n <;> cases m <;> simp [tuples, blindValid, blindCount]
  | cons x xs => exact pow_bound (by simp) (blind_answers_prob valid _ K hK n m σ)

/-- **Mixed strategies are paid on few runs.** A payout needs every trial accepted. At most
`K ^ m * N ^ (n - m)` of the `N ^ n` runs have every answer valid while at least `m` trials were
answered blindly, however the worker chooses those trials from the earlier cases. -/
theorem mixed_strategy_count (valid : α → β → Bool) (cases : List α) (K : Nat)
    (hK : ∀ y, cases.countP (valid · y) ≤ K) (n m : Nat) (σ : Strategy α β) :
    (tuples cases n).countP (fun t => allValid valid σ t && decide (m ≤ blindCount σ t)) ≤
      K ^ m * cases.length ^ (n - m) :=
  Nat.le_trans
    (List.countP_mono_left fun t _ h => by
      simp only [Bool.and_eq_true] at h ⊢
      exact ⟨blindValid_of_allValid valid σ t h.1, h.2⟩)
    (blind_answers_count valid cases K hK n m σ)

/-- **A worker that never uses its case is paid on at most `K ^ n` runs.** Here the output of every
trial is a function `f` of the earlier cases only. -/
theorem all_blind_count (valid : α → β → Bool) (cases : List α) (K : Nat)
    (hK : ∀ y, cases.countP (valid · y) ≤ K) (n : Nat) (f : List α → β) :
    (tuples cases n).countP (allValid valid fun seen => .blind (f seen)) ≤ K ^ n := by
  have hcount : ∀ (t : List α) (f : List α → β),
      blindCount (fun seen => Move.blind (f seen)) t = t.length := by
    intro t
    induction t with
    | nil => intro f; rfl
    | cons x t ih =>
      intro f
      have : blindCount (Strategy.after (fun seen => Move.blind (f seen)) x) t = t.length :=
        ih fun seen => f (x :: seen)
      simp only [blindCount, Move.isBlind, ↓reduceIte, List.length_cons, this]
      omega
  have h := mixed_strategy_count valid cases K hK n n fun seen => .blind (f seen)
  rw [Nat.sub_self, Nat.pow_zero, Nat.mul_one] at h
  refine Nat.le_trans (List.countP_mono_left fun t ht hv => ?_) h
  simp [hv, hcount, length_of_mem_tuples ht]

/-- The strategy of a worker given as a function `F seen x` of the earlier cases and of the case of
its trial, as in the brief's definition of a blind answer: a trial is blind exactly when `F seen`
returns the same output for every case the list holds. -/
def Strategy.ofWorker [DecidableEq β] (cases : List α) (F : List α → α → β) : Strategy α β :=
  fun seen =>
    match cases.head? with
    | some x₀ =>
      if cases.all (fun x => F seen x == F seen x₀) then .blind (F seen x₀) else .free (F seen)
    | none => .free (F seen)

/-- On every case of the list, the strategy of a worker produces the worker's output. -/
theorem Strategy.ofWorker_output [DecidableEq β] (cases : List α) (F : List α → α → β)
    (seen : List α) {x : α} (hx : x ∈ cases) :
    (Strategy.ofWorker cases F seen).output x = F seen x := by
  unfold Strategy.ofWorker
  split
  · split
    · rename_i hall
      have := List.all_eq_true.1 hall x hx
      simp only [beq_iff_eq] at this
      simp [Move.output, this]
    · rfl
  · rfl

/-- A trial of a worker counts as blind iff its output is the same for every case of the list. -/
theorem Strategy.ofWorker_isBlind [DecidableEq β] (cases : List α) (F : List α → α → β)
    (seen : List α) :
    (Strategy.ofWorker cases F seen).isBlind = true ↔
      cases ≠ [] ∧ ∀ x ∈ cases, ∀ x' ∈ cases, F seen x = F seen x' := by
  unfold Strategy.ofWorker
  cases cases with
  | nil => simp [Move.isBlind]
  | cons x₀ xs =>
    simp only [List.head?_cons]
    split
    · rename_i hall
      have hall := List.all_eq_true.1 hall
      simp only [beq_iff_eq] at hall
      exact ⟨fun _ => ⟨by simp, fun x hx x' hx' => (hall x hx).trans (hall x' hx').symm⟩,
        fun _ => rfl⟩
    · rename_i hall
      refine ⟨fun h => (by simp [Move.isBlind] at h), fun h => absurd ?_ hall⟩
      exact List.all_eq_true.2 fun x hx => by simpa using h.2 x hx x₀ (List.mem_cons_self ..)

/-- Binomial coefficient, by Pascal's rule. -/
def choose : Nat → Nat → Nat
  | _, 0 => 1
  | 0, _ + 1 => 0
  | n + 1, k + 1 => choose n k + choose n (k + 1)

/-- Number of trials of a run in which the worker returns its prepared output and that output is
valid. `prepared seen` is the output prepared for the next trial from the earlier cases.
`uses seen x` tells whether the worker, having seen the case `x` of that trial, returns it. -/
def preparedHits (valid : α → β → Bool) : (List α → β) → (List α → α → Bool) → List α → Nat
  | _, _, [] => 0
  | prepared, uses, x :: t =>
    (if uses [] x && valid x (prepared []) then 1 else 0) +
      preparedHits valid (fun seen => prepared (x :: seen)) (fun seen => uses (x :: seen)) t

/-- **Prepared answers, probability form (the brief's proposition).** A worker may decide after
seeing its case whether to fall back to an output prepared from the earlier cases. The fraction of
runs in which at least `m` trials return a valid prepared output is at most
`choose n m * (K / N) ^ m`. -/
theorem prepared_answers_prob (valid : α → β → Bool) (cases : List α) (K : Nat)
    (hK : ∀ y, cases.countP (valid · y) ≤ K) (n m : Nat) (prepared : List α → β)
    (uses : List α → α → Bool) :
    (tuples cases n).countP (fun t => decide (m ≤ preparedHits valid prepared uses t)) *
        cases.length ^ m ≤ choose n m * K ^ m * cases.length ^ n := by
  induction n generalizing m prepared uses with
  | zero => cases m <;> simp [tuples, preparedHits, choose]
  | succ n ih =>
    cases m with
    | zero =>
      simp [choose, length_tuples]
    | succ m =>
      rw [tuples]
      have h := countP_flatMap_le cases (fun x => (tuples cases n).map (x :: ·))
        (fun t => decide (m + 1 ≤ preparedHits valid prepared uses t))
        (fun x => uses [] x && valid x (prepared [])) (cases.length ^ (m + 1))
        (choose n m * K ^ m * cases.length ^ n * cases.length)
        (choose n (m + 1) * K ^ (m + 1) * cases.length ^ n)
        (fun x _ hx => by
          rw [List.countP_map]
          have := ih m (fun seen => prepared (x :: seen)) (fun seen => uses (x :: seen))
          have heq : ((fun t => decide (m + 1 ≤ preparedHits valid prepared uses t)) ∘
              (x :: ·)) = fun t => decide (m ≤ preparedHits valid (fun seen => prepared (x :: seen))
                (fun seen => uses (x :: seen)) t) := by
            funext t
            simp only [Function.comp_apply, preparedHits, hx, ↓reduceIte]
            exact decide_eq_decide.2 (by omega)
          rw [heq, Nat.pow_succ, ← Nat.mul_assoc]
          exact Nat.mul_le_mul_right _ this)
        (fun x _ hx => by
          rw [List.countP_map]
          have := ih (m + 1) (fun seen => prepared (x :: seen)) (fun seen => uses (x :: seen))
          have heq : ((fun t => decide (m + 1 ≤ preparedHits valid prepared uses t)) ∘
              (x :: ·)) = fun t => decide (m + 1 ≤ preparedHits valid
                (fun seen => prepared (x :: seen)) (fun seen => uses (x :: seen)) t) := by
            funext t
            simp only [Function.comp_apply, preparedHits, hx, Bool.false_eq_true, ↓reduceIte]
            exact decide_eq_decide.2 (by omega)
          rw [heq]
          exact this)
      have hk : cases.countP (fun x => uses [] x && valid x (prepared [])) ≤ K :=
        Nat.le_trans (List.countP_mono_left fun x _ hx => by simp_all) (hK (prepared []))
      calc _ ≤ cases.countP (fun x => uses [] x && valid x (prepared [])) *
              (choose n m * K ^ m * cases.length ^ n * cases.length) +
              cases.length * (choose n (m + 1) * K ^ (m + 1) * cases.length ^ n) := h
        _ ≤ K * (choose n m * K ^ m * cases.length ^ n * cases.length) +
              cases.length * (choose n (m + 1) * K ^ (m + 1) * cases.length ^ n) :=
            Nat.add_le_add_right (Nat.mul_le_mul_right _ hk) _
        _ = choose (n + 1) (m + 1) * K ^ (m + 1) * cases.length ^ (n + 1) := by
            simp only [choose, Nat.pow_succ, Nat.add_mul]
            congr 1 <;> ac_rfl

/-- **Prepared answers, counting form.** At most `choose n m * K ^ m * N ^ (n - m)` of the `N ^ n`
runs have at least `m` trials that return a valid prepared output. A paid run with `m` fallback
answers is among them. -/
theorem prepared_answers_count (valid : α → β → Bool) (cases : List α) (K : Nat)
    (hK : ∀ y, cases.countP (valid · y) ≤ K) (n m : Nat) (prepared : List α → β)
    (uses : List α → α → Bool) :
    (tuples cases n).countP (fun t => decide (m ≤ preparedHits valid prepared uses t)) ≤
      choose n m * K ^ m * cases.length ^ (n - m) := by
  cases cases with
  | nil => cases n <;> cases m <;> simp [tuples, preparedHits, choose]
  | cons x xs =>
    exact pow_bound (by simp) (prepared_answers_prob valid _ K hK n m prepared uses)

/-! ### Worked instance

The case is one bit and the only valid output is that bit, so `K = 1` and `N = 2`. The strategy
guesses `false` in the first trial. If that case was `false` it guesses `false` again and then
computes. Otherwise it computes and then guesses `true`. Which trials are blind depends on the first
case. Of the 8 runs of 3 trials, exactly `1 ^ 2 * 2 ^ (3 - 2) = 2` have every answer valid and at
least 2 blind answers, so the bound is attained. -/

private def demoStrategy : Strategy Bool Bool
  | [] => .blind false
  | [x] => if x then .free id else .blind false
  | x :: _ => if x then .blind true else .free id

private theorem demo_valid_cases : ∀ y, [false, true].countP (· == y) ≤ 1 := by decide

example : (tuples [false, true] 3).countP
    (fun t => allValid (· == ·) demoStrategy t && decide (2 ≤ blindCount demoStrategy t)) = 2 ∧
    1 ^ 2 * [false, true].length ^ (3 - 2) = 2 := by decide

example := mixed_strategy_count (· == ·) [false, true] 1 demo_valid_cases 3 2 demoStrategy

/-! The binomial factor of `prepared_answers_count` cannot be dropped. Take 4 cases with one valid
output each and a worker that returns the constant `0` exactly when it is valid. Of the 16 runs of 2
trials, 7 return the constant at least once, more than `1 ^ 1 * 4 ^ (2 - 1) = 4` and within
`choose 2 1 * 1 ^ 1 * 4 ^ (2 - 1) = 8`. -/

example : (tuples [0, 1, 2, 3] 2).countP (fun t => decide (1 ≤
      preparedHits (fun (x : Fin 4) (y : Fin 4) => x == y) (fun _ => 0) (fun _ x => x == 0) t)) = 7 ∧
    choose 2 1 * 1 ^ 1 * [(0 : Fin 4), 1, 2, 3].length ^ (2 - 1) = 8 := by decide

end Guessing

#print axioms blind_answers_prob
#print axioms blind_answers_count
#print axioms mixed_strategy_count
#print axioms all_blind_count
#print axioms Strategy.ofWorker_output
#print axioms Strategy.ofWorker_isBlind
#print axioms prepared_answers_prob
#print axioms prepared_answers_count

end CertifiedTiming
