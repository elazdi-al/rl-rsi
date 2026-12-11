import CertifiedTiming.Verifier

/-!
# Guessing Bound and Honest-Acceptance Bound

The soundness theorems of `Guarantee.lean` and `Verifier.lean` bound the payout from above. They say
nothing about a worker that guesses, and a verifier that always pays zero satisfies them. This file
adds one bound for each gap.

* **Guessing does not pay.** The case distribution is a finite list of equally weighted cases and
  validity is a decidable relation between a case and an output. If no output is valid for more than
  `K` of the `N` cases, then at most `K ^ m * N ^ (n - m)` of the `N ^ n` runs of `n` trials have
  every blind answer valid and at least `m` blind answers (`blind_answers_count`), whatever the
  worker does in its other trials and however it chooses, from the earlier cases, which trials to
  answer blindly. `worker_blind_count` is the same bound for a worker given as a function, with
  blindness as the brief defines it. `prepared_answers_count` is the bound with the factor
  `choose n m` for answers prepared in advance that the worker falls back to after seeing its case.
* **Honest fast submissions are paid.** `ClockModel.upperBound_le_honestUpper` and
  `ClockModel.honestLower_le_lowerBound` bound the certified bounds by explicit functions of the
  true durations. `speedupRule_pays_honest` and `deadlineRule_pays_honest` turn them into a
  sufficient condition for the rule to pay. `honest_archive_tight`, `honest_speedup_archive_paid`
  and `honest_deadline_archive_paid` state the result for `verifyRun`, the payout function of the
  binary, and `honest_archive_speedup_tight` for the speedup it prints.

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

/-- Counting runs by the case of their first trial: cases that satisfy `q` contribute at most `A`
each, the others at most `B` each. `W` is a common weight. -/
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

/-- A run of `n` trials has `n` cases. -/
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

/-- Whether the answer was fixed before the case was disclosed. -/
def Move.isBlind : Move α β → Bool
  | .blind _ => true
  | .free _ => false

/-- A blind move is valid for `x` iff its fixed output is. A free move is not constrained. -/
def Move.blindValid (valid : α → β → Bool) : Move α β → α → Bool
  | .blind y, x => valid x y
  | .free _, _ => true

/-- An adaptive strategy maps the cases of the earlier trials, in order, to the move of the next
trial. Whether a trial is blind, and a blind output, depend on the earlier cases only. A strategy
is deterministic. A worker that also uses randomness independent of the cases is a mixture of
strategies, and a bound that holds for each strategy holds for the mixture. -/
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

/-- A run in which every answer is valid has every blind answer valid. -/
private theorem blindValid_of_allValid (valid : α → β → Bool) (σ : Strategy α β) (t : List α)
    (h : allValid valid σ t = true) : blindValid valid σ t = true := by
  induction t generalizing σ with
  | nil => rfl
  | cons x t ih =>
    simp only [allValid, Bool.and_eq_true] at h
    simp only [blindValid, Bool.and_eq_true]
    refine ⟨?_, ih _ h.2⟩
    cases hσ : σ [] <;> simp_all [Move.blindValid, Move.output]

/-- Turns a bound on a fraction of the runs into a bound on their number. -/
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

/-- **Guessing bound, probability form (the counting step of the brief's binding theorem).** Let no
output be valid for more than `K` of the `N` cases, so a blind answer is valid with probability at
most `K / N`. Then the fraction of the `N ^ n` runs in which every blind answer is valid and at
least `m` answers are blind is at most `(K / N) ^ m`, for every adaptive strategy. -/
theorem blind_answers_prob (valid : α → β → Bool) (cases : List α) (K : Nat)
    (hK : ∀ y, cases.countP (valid · y) ≤ K) (n m : Nat) (σ : Strategy α β) :
    (tuples cases n).countP (fun t => blindValid valid σ t && decide (m ≤ blindCount σ t)) *
        cases.length ^ m ≤ K ^ m * cases.length ^ n := by
  induction n generalizing m σ with
  | zero => cases m <;> simp [tuples, blindValid, blindCount]
  | succ n ih =>
    cases m with
    | zero =>
      simp only [Nat.pow_zero, Nat.mul_one, Nat.one_mul]
      exact Nat.le_trans List.countP_le_length (Nat.le_of_eq (length_tuples cases (n + 1)))
    | succ m =>
      rw [tuples]
      cases hσ : σ [] with
      | blind y =>
        have h := countP_flatMap_le cases (fun x => (tuples cases n).map (x :: ·))
          (fun t => blindValid valid σ t && decide (m + 1 ≤ blindCount σ t)) (valid · y)
          (cases.length ^ m) (K ^ m * cases.length ^ n) 0
          (fun x _ hx => by
            have heq : ((fun t => blindValid valid σ t && decide (m + 1 ≤ blindCount σ t)) ∘
                (x :: ·)) = fun t => blindValid valid (σ.after x) t &&
                  decide (m ≤ blindCount (σ.after x) t) := by
              funext t
              have hd : decide (m + 1 ≤ 1 + blindCount (σ.after x) t) =
                  decide (m ≤ blindCount (σ.after x) t) := decide_eq_decide.2 (by omega)
              simp [blindValid, blindCount, hσ, Move.blindValid, Move.isBlind, hx, hd]
            rw [List.countP_map, heq]
            exact ih m (σ.after x))
          (fun x _ hx => by
            rw [List.countP_map]
            simp [Function.comp_def, blindValid, hσ, Move.blindValid, hx])
        calc _ = (cases.flatMap fun x => (tuples cases n).map (x :: ·)).countP
              (fun t => blindValid valid σ t && decide (m + 1 ≤ blindCount σ t)) *
              cases.length ^ m * cases.length := by rw [Nat.pow_succ, Nat.mul_assoc]
          _ ≤ cases.countP (valid · y) * (K ^ m * cases.length ^ n) * cases.length :=
            Nat.mul_le_mul_right _ (by simpa using h)
          _ ≤ K * (K ^ m * cases.length ^ n) * cases.length :=
            Nat.mul_le_mul_right _ (Nat.mul_le_mul_right _ (hK y))
          _ = K ^ (m + 1) * cases.length ^ (n + 1) := by rw [Nat.pow_succ, Nat.pow_succ]; ac_rfl
      | free g =>
        have h := countP_flatMap_le cases (fun x => (tuples cases n).map (x :: ·))
          (fun t => blindValid valid σ t && decide (m + 1 ≤ blindCount σ t)) (fun _ => false)
          (cases.length ^ (m + 1)) 0 (K ^ (m + 1) * cases.length ^ n)
          (fun x _ hx => by cases hx)
          (fun x _ _ => by
            have heq : ((fun t => blindValid valid σ t && decide (m + 1 ≤ blindCount σ t)) ∘
                (x :: ·)) = fun t => blindValid valid (σ.after x) t &&
                  decide (m + 1 ≤ blindCount (σ.after x) t) := by
              funext t
              simp [blindValid, blindCount, hσ, Move.blindValid, Move.isBlind]
            rw [List.countP_map, heq]
            exact ih (m + 1) (σ.after x))
        calc _ ≤ cases.length * (K ^ (m + 1) * cases.length ^ n) := by simpa using h
          _ = K ^ (m + 1) * cases.length ^ (n + 1) := by
            rw [Nat.pow_succ (n := cases.length)]; ac_rfl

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

/-- A trial of a worker counts as blind iff the list is not empty and the worker's output is the
same for every case of the list. -/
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

/-- Every output of the worker `F` on the run is valid for the case of its trial. -/
def workerAllValid (valid : α → β → Bool) : (List α → α → β) → List α → Bool
  | _, [] => true
  | F, x :: t => valid x (F [] x) && workerAllValid valid (fun seen => F (x :: seen)) t

/-- Number of trials of the run in which the worker `F` returns the same output for every case of
the list. These are the blind trials of the brief's definition. -/
def workerBlindCount [DecidableEq β] (cases : List α) : (List α → α → β) → List α → Nat
  | _, [] => 0
  | F, x :: t => (if cases.all (fun a => cases.all fun b => F [] a == F [] b) then 1 else 0) +
      workerBlindCount cases (fun seen => F (x :: seen)) t

/-- A run holds cases of the list only. -/
private theorem mem_of_mem_tuples {cases : List α} {n : Nat} {t : List α}
    (h : t ∈ tuples cases n) : ∀ x ∈ t, x ∈ cases := by
  induction n generalizing t with
  | zero => simp_all [tuples]
  | succ n ih =>
    simp only [tuples, List.mem_flatMap, List.mem_map] at h
    obtain ⟨a, ha, t', ht', rfl⟩ := h
    intro x hx
    rcases List.mem_cons.1 hx with rfl | hx
    · exact ha
    · exact ih ht' x hx

/-- On a run over a non-empty list, the strategy of a worker has the worker's outputs and its blind
trials. -/
private theorem ofWorker_agrees [DecidableEq β] (valid : α → β → Bool) {cases : List α}
    (hne : cases ≠ []) : ∀ (t : List α) (F : List α → α → β), (∀ x ∈ t, x ∈ cases) →
      allValid valid (Strategy.ofWorker cases F) t = workerAllValid valid F t ∧
      blindCount (Strategy.ofWorker cases F) t = workerBlindCount cases F t
  | [], _, _ => ⟨rfl, rfl⟩
  | x :: t, F, h => by
    have ih := ofWorker_agrees valid hne t (fun seen => F (x :: seen))
      fun y hy => h y (List.mem_cons_of_mem _ hy)
    have hafter : (Strategy.ofWorker cases F).after x =
        Strategy.ofWorker cases fun seen => F (x :: seen) := rfl
    have hout := Strategy.ofWorker_output cases F [] (h x (List.mem_cons_self ..))
    have hblind : (cases.all fun a => cases.all fun b => F [] a == F [] b) =
        (Strategy.ofWorker cases F []).isBlind := by
      rw [Bool.eq_iff_iff, Strategy.ofWorker_isBlind]
      simp [hne]
    exact ⟨by simp only [allValid, workerAllValid, hafter, hout, ih.1],
      by simp only [blindCount, workerBlindCount, hafter, hblind, ih.2]⟩

/-- **The guessing bound for a worker.** The worker is any function of the earlier cases and of the
case of its trial, and a trial is blind when its output is the same for every case, as the brief
defines it. At most `K ^ m * N ^ (n - m)` of the `N ^ n` runs have every output valid and at least
`m` blind trials. -/
theorem worker_blind_count [DecidableEq β] (valid : α → β → Bool) (cases : List α) (K : Nat)
    (hK : ∀ y, cases.countP (valid · y) ≤ K) (n m : Nat) (F : List α → α → β) :
    (tuples cases n).countP
        (fun t => workerAllValid valid F t && decide (m ≤ workerBlindCount cases F t)) ≤
      K ^ m * cases.length ^ (n - m) := by
  by_cases hne : cases = []
  · subst hne
    cases n <;> cases m <;> simp [tuples, workerAllValid, workerBlindCount]
  · refine Nat.le_trans (List.countP_mono_left fun t ht h => ?_)
      (mixed_strategy_count valid cases K hK n m (Strategy.ofWorker cases F))
    obtain ⟨h₁, h₂⟩ := ofWorker_agrees valid hne t F (mem_of_mem_tuples ht)
    rw [h₁, h₂]
    exact h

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

/-- In the toy distribution each output is valid for one case. -/
private theorem demo_valid_cases : ∀ y, [false, true].countP (· == y) ≤ 1 := by decide

example : (tuples [false, true] 3).countP
    (fun t => allValid (· == ·) demoStrategy t && decide (2 ≤ blindCount demoStrategy t)) = 2 ∧
    1 ^ 2 * [false, true].length ^ (3 - 2) = 2 := by decide

example := mixed_strategy_count (· == ·) [false, true] 1 demo_valid_cases 3 2 demoStrategy

/-! Blindness is a property of the worker, not a label it chooses. The worker that always answers
`false` has one blind trial, and its answer is valid on 1 of the 2 runs of one trial. -/

example : (tuples [false, true] 1).countP (fun t =>
    workerAllValid (· == ·) (fun _ _ => false) t &&
      decide (1 ≤ workerBlindCount [false, true] (fun _ _ => false) t)) = 1 := by
  decide

/-! Sub-answers. When a case is a batch of independent sub-cases, read each sub-case as one trial,
in a fixed order. A blind sub-answer may then depend on the sub-cases before it, and
`blind_answers_count` counts blind sub-answers, because it does not look at the free ones. This
file does not state that reading as a theorem. Take the brief's example, two one-bit sub-cases, each
answered with the bit of the other. In this order the second answer is blind and the first is free.
Of the 4 runs, `1 ^ 1 * 2 ^ (2 - 1) = 2` have the blind answer valid: one blind sub-answer costs one
factor `K / N`, not two. -/

private def swapStrategy : Strategy Bool Bool
  | [] => .free id
  | x :: _ => .blind x

example : (tuples [false, true] 2).countP
    (fun t => blindValid (· == ·) swapStrategy t && decide (1 ≤ blindCount swapStrategy t)) = 2 ∧
    (tuples [false, true] 2).countP (fun t =>
      blindValid (· == ·) swapStrategy t && decide (2 ≤ blindCount swapStrategy t)) = 0 := by
  decide

/-! The binomial factor of `prepared_answers_count` cannot be dropped. Take 4 cases with one valid
output each and a worker that returns the constant `0` exactly when it is valid. Of the 16 runs of 2
trials, 7 return the constant at least once, more than `1 ^ 1 * 4 ^ (2 - 1) = 4` and within
`choose 2 1 * 1 ^ 1 * 4 ^ (2 - 1) = 8`. -/

example : (tuples [0, 1, 2, 3] 2).countP (fun t => decide (1 ≤
      preparedHits (fun (x y : Fin 4) => x == y) (fun _ => 0) (fun _ x => x == 0) t)) = 7 ∧
    choose 2 1 * 1 ^ 1 * [(0 : Fin 4), 1, 2, 3].length ^ (2 - 1) = 8 := by decide

end Guessing

/-! ## Honest Acceptance, as Arithmetic -/

/-- No certified upper bound of two readings taken at most `d` true ticks apart exceeds
`⌈((1 + ρ)·d + 4g) / (1 - ρ)⌉`. With `d = t_cand + λ` this is the brief's degraded candidate
duration. -/
def ClockModel.honestUpper (c : ClockModel) (d : Nat) : Nat :=
  ((ppm + c.ratePpm) * d + ppm * (4 * c.granularity) + (ppm - c.ratePpm - 1)) / (ppm - c.ratePpm)

/-- No certified lower bound of two readings taken at least `r` true ticks apart is below
`max(0, ⌊((1 - ρ)·r - 4g) / (1 + ρ)⌋)`. With `r = t† - 2μ` this is the brief's degraded reference
duration. -/
def ClockModel.honestLower (c : ClockModel) (r : Nat) : Nat :=
  ((ppm - c.ratePpm) * r - ppm * (4 * c.granularity)) / (ppm + c.ratePpm)

/-- **The candidate bound is tight.** If the clock model holds and the two readings were taken at
most `d` true ticks apart, the certified upper bound is at most `honestUpper d`. -/
theorem ClockModel.upperBound_le_honestUpper {c : ClockModel} {t₀ r₀ t₁ r₁ d : Nat}
    (h : c.Holds t₀ r₀ t₁ r₁) (hd : t₁ - t₀ ≤ d) : c.upperBound (r₁ - r₀) ≤ c.honestUpper d := by
  have h₁ := h.1
  have := Nat.mul_le_mul_left (ppm + c.ratePpm) hd
  unfold ClockModel.upperBound ClockModel.honestUpper
  apply Nat.div_le_div_right
  simp only [ppm, Nat.mul_add] at *
  omega

/-- **The reference bound is tight.** If the clock model holds and the two readings were taken at
least `r` true ticks apart, the certified lower bound is at least `honestLower r`. -/
theorem ClockModel.honestLower_le_lowerBound {c : ClockModel} {t₀ r₀ t₁ r₁ r : Nat}
    (h : c.Holds t₀ r₀ t₁ r₁) (hr : r ≤ t₁ - t₀) : c.honestLower r ≤ c.lowerBound (r₁ - r₀) := by
  have h₂ := h.2
  have := Nat.mul_le_mul_left (ppm - c.ratePpm) hr
  unfold ClockModel.lowerBound ClockModel.honestLower
  apply Nat.div_le_div_right
  simp only [ppm, Nat.mul_sub] at *
  omega

/-- **When the clock model alone orders two readings.** Readings taken more than `2g / (1 - ρ)`
true ticks apart are strictly ordered. -/
theorem ClockModel.readings_ordered {c : ClockModel} {t₀ r₀ t₁ r₁ : Nat} (h : c.Holds t₀ r₀ t₁ r₁)
    (hLong : ppm * (2 * c.granularity) < (ppm - c.ratePpm) * (t₁ - t₀)) : r₀ < r₁ := by
  have h₂ := h.2
  rcases Nat.lt_or_ge r₀ r₁ with hlt | hge
  · exact hlt
  · rw [Nat.sub_eq_zero_of_le hge] at h₂
    omega

/-! For a shorter interval the model allows a reversed pair, which the verifier rejects. With
`ρ = 0` and `g = 1`, the readings 1 then 0 taken one true tick apart obey it. Honest acceptance
therefore needs a clock whose readings never decrease, and the definitions below ask for it. -/

example : (⟨0, 1⟩ : ClockModel).Holds 0 1 1 0 := by unfold ClockModel.Holds; decide

/-- The readings `r₀ ≤ r₁` come from a clock that obeys `c` and were taken at most `d` true ticks
apart. -/
def ClockModel.SpansAtMost (c : ClockModel) (r₀ r₁ d : Nat) : Prop :=
  r₀ ≤ r₁ ∧ ∃ t₀ t₁, c.Holds t₀ r₀ t₁ r₁ ∧ t₁ - t₀ ≤ d

/-- The readings `r₀ ≤ r₁` come from a clock that obeys `c` and were taken at least `r` true ticks
apart. -/
def ClockModel.SpansAtLeast (c : ClockModel) (r₀ r₁ r : Nat) : Prop :=
  r₀ ≤ r₁ ∧ ∃ t₀ t₁, c.Holds t₀ r₀ t₁ r₁ ∧ r ≤ t₁ - t₀

/-- A number below every element of a list is below their minimum. -/
private theorem le_foldl_min {a : Nat} (xs : List Nat) (init : Nat) (hInit : a ≤ init)
    (hAll : ∀ x ∈ xs, a ≤ x) : a ≤ xs.foldl min init := by
  induction xs generalizing init with
  | nil => exact hInit
  | cons x xs ih =>
    exact ih _ (Nat.le_min.2 ⟨hInit, hAll x (List.mem_cons_self ..)⟩)
      fun y hy => hAll y (List.mem_cons_of_mem _ hy)

/-- **The minimum over the reference runs is tight.** If every recorded run of a case spans at least
`r` true ticks, the record certifies a lower bound, and it is at least `honestLower r`. -/
theorem honestLower_le_referenceRunsLowerBound {c : ClockModel} {runs : List ReferenceRun} {r : Nat}
    (hNonempty : runs ≠ [])
    (hRuns : ∀ run ∈ runs, c.SpansAtLeast run.startReading run.endReading r) :
    ∃ bound, referenceRunsLowerBound c runs = some bound ∧ c.honestLower r ≤ bound := by
  have hBound : ∀ run ∈ runs, c.honestLower r ≤ run.lowerBound c := fun run hrun => by
    obtain ⟨-, t₀, t₁, hHolds, hr⟩ := hRuns run hrun
    exact ClockModel.honestLower_le_lowerBound hHolds hr
  cases runs with
  | nil => exact absurd rfl hNonempty
  | cons run rs =>
    have hOrdered : (run :: rs).all (fun x => decide (x.startReading ≤ x.endReading)) = true :=
      List.all_eq_true.2 fun x hx => decide_eq_true (hRuns x hx).1
    refine ⟨(rs.map (ReferenceRun.lowerBound c)).foldl min (run.lowerBound c),
      by simp only [referenceRunsLowerBound, hOrdered, ↓reduceIte], ?_⟩
    exact le_foldl_min _ _ (hBound run (List.mem_cons_self ..)) fun x hx => by
      obtain ⟨run', hrun', rfl⟩ := List.mem_map.1 hx
      exact hBound run' (List.mem_cons_of_mem _ hrun')

/-- If every case clears the target on its own, the product inequality of the speedup rule and its
side conditions hold. -/
private theorem speedup_facts {target batchSize : Nat} {refBounds : List Nat}
    {results : List CandidateResult} (htarget : 0 < target)
    (h : Pointwise (fun L (res : CandidateResult) =>
      res.correct = true ∧ target * max 1 res.duration ≤ batchSize * L) refBounds results) :
    results.length = refBounds.length ∧ refBounds.all (0 < ·) = true ∧
      results.all (·.correct) = true ∧
      target ^ results.length * candidateDurationProduct results ≤
        batchSize ^ results.length * refBounds.foldr (· * ·) 1 := by
  induction h with
  | nil => simp [candidateDurationProduct]
  | @cons L res Ls rs hHead _ ih =>
    obtain ⟨hlen, hpos, hcor, hprod⟩ := ih
    obtain ⟨hc, hle⟩ := hHead
    have hL : 0 < L := by
      rcases Nat.eq_zero_or_pos L with h0 | h0
      · subst h0
        have := Nat.mul_pos htarget
          (Nat.lt_of_lt_of_le Nat.zero_lt_one (Nat.le_max_left 1 res.duration))
        omega
      · exact h0
    refine ⟨by simp [hlen], by simp [hL, hpos], by simp [hc, hcor], ?_⟩
    calc target ^ (res :: rs).length * candidateDurationProduct (res :: rs)
        = (target * max 1 res.duration) * (target ^ rs.length * candidateDurationProduct rs) := by
          simp only [List.length_cons, Nat.pow_succ, candidateDurationProduct]; ac_rfl
      _ ≤ (batchSize * L) * (batchSize ^ rs.length * Ls.foldr (· * ·) 1) :=
          Nat.mul_le_mul hle hprod
      _ = batchSize ^ (res :: rs).length * (L :: Ls).foldr (· * ·) 1 := by
          simp only [List.length_cons, Nat.pow_succ, List.foldr_cons]; ac_rfl

/-- **Honest fast submissions pass the speedup rule (the brief's corollary, part (i)).** `cases`
lists the cases. `refTrue i` is a lower bound on the true time between the two readings of every
reference run of case `i`, and `candTrue i` an upper bound on the true time between its candidate
readings. If every certified bound is within the clock model of these, and every case clears the
target on the degraded durations `honestLower` and `honestUpper`, the rule on the certified bounds
pays. -/
theorem speedupRule_pays_honest {ι : Type} (c : ClockModel) {target batchSize : Nat}
    (refTrue candTrue : ι → Nat) {cases : List ι} {refBounds : List Nat}
    {results : List CandidateResult} (hne : cases ≠ []) (htarget : 0 < target)
    (href : Pointwise (fun i L => c.honestLower (refTrue i) ≤ L) cases refBounds)
    (hcand : Pointwise (fun i (res : CandidateResult) =>
      res.correct = true ∧ res.duration ≤ c.honestUpper (candTrue i)) cases results)
    (hfast : ∀ i ∈ cases,
      target * max 1 (c.honestUpper (candTrue i)) ≤ batchSize * c.honestLower (refTrue i)) :
    speedupRule target batchSize refBounds results = 1 := by
  have hpair : Pointwise (fun L (res : CandidateResult) =>
      res.correct = true ∧ target * max 1 res.duration ≤ batchSize * L) refBounds results := by
    clear hne
    induction href generalizing results with
    | nil => cases hcand; exact .nil
    | @cons i L is Ls hL _ ih =>
      cases hcand with
      | cons hres hrest =>
        refine .cons ⟨hres.1, ?_⟩ (ih hrest fun j hj => hfast j (List.mem_cons_of_mem _ hj))
        have hmax : max 1 _ ≤ max 1 (c.honestUpper (candTrue i)) :=
          Nat.max_le.2 ⟨Nat.le_max_left .., Nat.le_trans hres.2 (Nat.le_max_right ..)⟩
        exact Nat.le_trans (Nat.mul_le_mul_left _ hmax)
          (Nat.le_trans (hfast i (List.mem_cons_self ..)) (Nat.mul_le_mul_left _ hL))
  have hresults : results ≠ [] := by
    cases hcand with
    | nil => exact absurd rfl hne
    | cons _ _ => simp
  obtain ⟨hlen, hpos, hcor, hprod⟩ := speedup_facts htarget hpair
  simp [speedupRule, hresults, hlen, htarget, hpos, hcor, hlen ▸ hprod]

/-- **Honest submissions in time pass the deadline rule (the brief's corollary, part (ii)).** If
every certified candidate bound is within the clock model of the true time `candTrue i` between its
readings, and every degraded duration `honestUpper (candTrue i)` meets the deadline, the rule
pays. -/
theorem deadlineRule_pays_honest {ι : Type} (c : ClockModel) {budget : Nat} (candTrue : ι → Nat)
    {cases : List ι} (refBounds : List Nat) {results : List CandidateResult} (hne : cases ≠ [])
    (hcand : Pointwise (fun i (res : CandidateResult) =>
      res.correct = true ∧ res.duration ≤ c.honestUpper (candTrue i)) cases results)
    (hInTime : ∀ i ∈ cases, c.honestUpper (candTrue i) ≤ budget) :
    deadlineRule budget refBounds results = 1 := by
  have hall : results.all (fun r => r.correct && decide (r.duration ≤ budget)) = true := by
    clear hne
    induction hcand with
    | nil => rfl
    | @cons i res is rs hres _ ih =>
      have := hInTime i (List.mem_cons_self ..)
      simp only [List.all_cons, Bool.and_eq_true, decide_eq_true_eq]
      exact ⟨⟨hres.1, by omega⟩, ih fun j hj => hInTime j (List.mem_cons_of_mem _ hj)⟩
  have hresults : results ≠ [] := by
    cases hcand with
    | nil => exact absurd rfl hne
    | cons _ _ => simp
  simp [deadlineRule, hresults, hall]

/-- The arithmetic behind `ClockModel.speedup_margin`, with `A = 1 + ρ`, `B = 1 - ρ` and `G = 4g`
scaled by `ppm`. -/
private theorem margin_arith {P Q A B G d r : Nat} (hA : 0 < A) (hB : 0 < B)
    (h : P * A * (A * d + G + B) ≤ Q * B * (B * r - G - A)) :
    P * max 1 ((A * d + G + (B - 1)) / B) ≤ Q * ((B * r - G) / A) := by
  have hU : B * max 1 ((A * d + G + (B - 1)) / B) ≤ A * d + G + B := by
    have := Nat.div_mul_le_self (A * d + G + (B - 1)) B
    rcases Nat.le_total ((A * d + G + (B - 1)) / B) 1 with h1 | h1
    · rw [Nat.max_eq_left h1]; omega
    · rw [Nat.max_eq_right h1, Nat.mul_comm]; omega
  have hL : B * r - G - A ≤ A * ((B * r - G) / A) := by
    have := Nat.lt_mul_div_succ (B * r - G) hA
    rw [Nat.mul_add, Nat.mul_one] at this
    omega
  refine Nat.le_of_mul_le_mul_right (c := A * B) ?_ (Nat.mul_pos hA hB)
  calc P * max 1 ((A * d + G + (B - 1)) / B) * (A * B)
      = P * A * (B * max 1 ((A * d + G + (B - 1)) / B)) := by ac_rfl
    _ ≤ P * A * (A * d + G + B) := Nat.mul_le_mul_left _ hU
    _ ≤ Q * B * (B * r - G - A) := h
    _ ≤ Q * B * (A * ((B * r - G) / A)) := Nat.mul_le_mul_left _ hL
    _ = Q * ((B * r - G) / A) * (A * B) := by ac_rfl

/-- **The speedup budget in closed form.** With `θ = target / batchSize` and
`α = (1 + ρ) / (1 - ρ)`, the condition of `speedupRule_pays_honest` for one case follows from
`r - (4g + 1 + ρ) / (1 - ρ) ≥ α² · θ · (d + (4g + 1 - ρ) / (1 + ρ))`, written here without
division. -/
theorem ClockModel.speedup_margin {c : ClockModel} {target batchSize r d : Nat}
    (hRate : c.ratePpm < ppm)
    (h : target * (ppm + c.ratePpm) *
        ((ppm + c.ratePpm) * d + ppm * (4 * c.granularity) + (ppm - c.ratePpm)) ≤
      batchSize * (ppm - c.ratePpm) *
        ((ppm - c.ratePpm) * r - ppm * (4 * c.granularity) - (ppm + c.ratePpm))) :
    target * max 1 (c.honestUpper d) ≤ batchSize * c.honestLower r :=
  margin_arith (by unfold ppm; omega) (by omega) h

/-- **The deadline budget in closed form.** The condition of `deadlineRule_pays_honest` for one case
follows from `α · (d + (4g + 1 - ρ) / (1 + ρ)) ≤ T`, written here without division. -/
theorem ClockModel.deadline_margin {c : ClockModel} {budget d : Nat} (hRate : c.ratePpm < ppm)
    (h : (ppm + c.ratePpm) * d + ppm * (4 * c.granularity) + (ppm - c.ratePpm) ≤
      (ppm - c.ratePpm) * budget) :
    c.honestUpper d ≤ budget := by
  unfold ClockModel.honestUpper
  apply Nat.div_le_of_le_mul
  omega

/-! ## Honest Acceptance Against the Payout Function -/

namespace Verifier

/-- A reply frame built from at most 255 characters is complete. Commitments and digests are 64 hex
digits. -/
theorem isCompleteReply_replyFrame {hex : String} (h : hex.length ≤ 255) :
    isCompleteReply (replyFrame hex) = true := by
  have hnl : "\n".toList = ['\n'] := rfl
  simp [isCompleteReply, replyFrame, ascii, String.toList_append, hnl, String.length_toList,
    maxReplyBytes]
  omega

/-- What an archive records for one case, together with true durations that explain its readings:
every reference run spans at least `refTrue` true ticks between its two readings, and the candidate
readings `start` and `stop` were taken at most `candTrue` true ticks apart. -/
structure CaseRecord where
  case : TestCase
  verdict : Verdict
  postRuns : List ReferenceRun
  transcript : List String
  start : Nat
  stop : Nat
  refTrue : Nat
  candTrue : Nat

/-- The trial binding the verifier expects for the case. -/
def CaseRecord.binding (p : EvaluationPlan) (w : CaseRecord) : TrialBinding :=
  ⟨ascii w.case.nonce, ascii p.candidateArtifact, ascii p.candidateClock⟩

/-- The platform replies of a trial in which nothing fails: nonce, artifact, ready signal, start
reading, disclosure, timed reply `y`, stop reading, seal. -/
def compliantReplies (b : TrialBinding) (y : Bytes) (r₀ r₁ : Nat) : List PlatformReply :=
  [.value b.nonce, .value b.candidateArtifact, .done, .reading b.clockId r₀, .done, .reply y,
    .reading b.clockId r₁, .done]

/-- The protocol state machine turns the replies of a trial in which nothing fails into the complete
event log `compliantEvents`. `checkTrial` accepts that log when the readings are ordered and the
rate bound is below 1. -/
theorem runProtocol_compliantReplies (T : Task) (b : TrialBinding) (y : Bytes) (r₀ r₁ : Nat)
    (hy : isCompleteReply y = true) :
    runProtocol T [] (compliantReplies b y r₀ r₁) = compliantEvents T b y r₀ r₁ := by
  simp [compliantReplies, runProtocol, nextCommand, recordReply, compliantEvents, hy]

/-- The case went as in an honest execution. The checker accepted the commitment and the reference
output. The recorded transcript parses to the replies of a trial in which nothing failed, with
readings `start` and `stop` and the commitment as its timed reply. The commitment and the reference
digest have at most 255 characters. The readings are ordered and obey the clock model on the stated
true durations. Acceptance and the true durations are hypotheses here. The brief derives them from
its conditions (H2) and (H4). -/
structure CaseRecord.Honest (p : EvaluationPlan) (w : CaseRecord) : Prop where
  accepted : w.verdict.accept = true ∧ w.verdict.reveal = "ok" ∧ w.verdict.referenceAccept = true
  commitment : w.verdict.commitment.length ≤ 255
  referenceDigest : w.case.referenceDigest.length ≤ 255
  transcript : (w.transcript.map fun s => PlatformReply.parse ((ascii s).splitOn 32)) =
    compliantReplies (w.binding p) (replyFrame w.verdict.commitment) w.start w.stop
  candidate : p.clock.SpansAtMost w.start w.stop w.candTrue
  reference : ∀ run ∈ w.case.referenceRuns ++ w.postRuns,
    p.clock.SpansAtLeast run.startReading run.endReading w.refTrue

/-- The archive `a` records an honest execution of the plan `p` whose cases are `hs`, in plan order.
It is admissible: tests passed, isolation ok, the plan matches and names a known rule, case inputs
are distinct, the envelope is unchanged and every case has a post-pass run. The plan is well formed:
schema, rate bound below 1, distinct nonces, at least one case. Every case is honest. Ordered
readings, distinct case inputs and an accepted reference output go beyond the brief's conditions
(H1) to (H4). The verifier needs them. -/
structure HonestArchive (p : EvaluationPlan) (a : RunArchive) (hs : List CaseRecord) : Prop where
  admissible : a.admissible p = true
  schema : p.schema = "certified-timing/2"
  rate : p.clockRatePpm < ppm
  nonces : (p.cases.map TestCase.nonce).Nodup
  cases : p.cases = hs.map (·.case)
  verdicts : a.verdicts = hs.map (·.verdict)
  postReference : a.postReference = hs.map (·.postRuns)
  trialEvents : a.trialEvents = hs.map (·.transcript)
  nonempty : hs ≠ []
  honest : ∀ w ∈ hs, w.Honest p

/-- The candidate result the verifier certifies for an honest case. -/
def CaseRecord.certified (p : EvaluationPlan) (w : CaseRecord) : CandidateResult :=
  ⟨ascii w.case.input, replyFrame w.verdict.commitment, true, p.clock.upperBound (w.stop - w.start)⟩

/-- Distinct strings have distinct byte encodings. -/
private theorem ascii_injective {s t : String} (h : ascii s = ascii t) : s = t :=
  String.toList_injective ((List.map_inj_right fun _ _ => Char.toNat_inj.1).1 h)

/-- In a list with distinct keys, a lookup by the key of a member returns that member. -/
private theorem find_of_nodup {γ : Type} (key : γ → Bytes) :
    ∀ (l : List γ) (c : γ), (l.map key).Nodup → c ∈ l →
      l.find? (fun c' => key c' == key c) = some c
  | [], _, _, hc => by cases hc
  | c₀ :: l, c, hnd, hc => by
    rw [List.map_cons, List.nodup_cons] at hnd
    by_cases hk : key c₀ = key c
    · have : c = c₀ := by
        rcases List.mem_cons.1 hc with rfl | hmem
        · rfl
        · exact absurd (hk ▸ List.mem_map.2 ⟨c, hmem, rfl⟩) hnd.1
      simp [this]
    · have hmem : c ∈ l := by
        rcases List.mem_cons.1 hc with rfl | hmem
        · exact absurd rfl hk
        · exact hmem
      simp [hk, find_of_nodup key l c hnd.2 hmem]

/-- A record of the list appears in the zip of two of its projections. -/
private theorem mem_zip_map {γ δ ε : Type} (f : γ → δ) (g : γ → ε) {l : List γ} {x : γ}
    (h : x ∈ l) : (f x, g x) ∈ (l.map f).zip (l.map g) := by
  induction l with
  | nil => cases h
  | cons y l ih =>
    rcases List.mem_cons.1 h with rfl | h
    · simp
    · simp [ih h]

/-- A pointwise relation through a map on the left list. -/
private theorem pointwise_map_left {γ δ ε : Type} {R : δ → ε → Prop} (f : γ → δ) {l : List γ}
    {l' : List ε} (h : Pointwise (fun x y => R (f x) y) l l') : Pointwise R (l.map f) l' := by
  induction h with
  | nil => exact .nil
  | cons hHead _ ih => exact .cons hHead ih

/-- A list is pointwise related to its image under `f` when each element is related to its own. -/
private theorem pointwise_map {γ δ : Type} {R : γ → δ → Prop} (f : γ → δ) :
    ∀ (l : List γ), (∀ x ∈ l, R x (f x)) → Pointwise R l (l.map f)
  | [], _ => .nil
  | x :: l, h => .cons (h x (List.mem_cons_self ..))
      (pointwise_map f l fun y hy => h y (List.mem_cons_of_mem _ hy))

/-- What the archive's task says about an accepted case of the plan: its nonce generates its input,
its commitment is correct for that input, and its reference digest is valid for it. -/
private theorem task_facts {p : EvaluationPlan} {verdicts : List Verdict} {hs : List CaseRecord}
    (hNonces : (p.cases.map fun c => ascii c.nonce).Nodup)
    (hCases : p.cases = hs.map (·.case)) (hVerdicts : verdicts = hs.map (·.verdict))
    {w : CaseRecord} (hw : w ∈ hs)
    (hAccepted : w.verdict.accept = true ∧ w.verdict.reveal = "ok" ∧
      w.verdict.referenceAccept = true) :
    (p.toTask verdicts).generateInput (ascii w.case.nonce) = ascii w.case.input ∧
    (p.toTask verdicts).isCorrect (ascii w.case.input) (replyFrame w.verdict.commitment) = true ∧
    (p.toTask verdicts).referenceValid (ascii w.case.input)
      (replyFrame w.case.referenceDigest) = true := by
  have hmem : w.case ∈ p.cases := hCases ▸ List.mem_map.2 ⟨w, hw, rfl⟩
  have hzip : (w.case, w.verdict) ∈ p.cases.zip verdicts := by
    rw [hCases, hVerdicts]; exact mem_zip_map _ _ hw
  refine ⟨?_, ?_, ?_⟩
  · simp only [EvaluationPlan.toTask]
    rw [find_of_nodup (fun c => ascii c.nonce) p.cases w.case hNonces hmem]
    rfl
  · exact List.any_eq_true.2 ⟨_, hzip, by simp [hAccepted.1, hAccepted.2.1]⟩
  · exact List.any_eq_true.2 ⟨_, hzip, by simp [hAccepted.2.2]⟩

/-- The manifest cases of a plan and post-pass given record by record. -/
private theorem caseSpecs_map (ws : List CaseRecord) :
    caseSpecs (ws.map (·.case)) (ws.map (·.postRuns)) = ws.map fun w =>
      ⟨ascii w.case.nonce,
        .measured (w.case.referenceRuns ++ w.postRuns) (replyFrame w.case.referenceDigest)⟩ := by
  induction ws with
  | nil => rfl
  | cons w ws ih => simp [caseSpecs, ih]

/-- Every case of an honest archive certifies a reference bound of at least `honestLower` of its
true reference duration. -/
private theorem reference_bounds (T : Task) (clock : ClockModel) :
    ∀ (ws : List CaseRecord),
      (∀ w ∈ ws, isCompleteReply (replyFrame w.case.referenceDigest) = true ∧
        T.referenceValid (T.generateInput (ascii w.case.nonce))
          (replyFrame w.case.referenceDigest) = true ∧
        w.case.referenceRuns ++ w.postRuns ≠ [] ∧
        ∀ run ∈ w.case.referenceRuns ++ w.postRuns,
          clock.SpansAtLeast run.startReading run.endReading w.refTrue) →
      ∃ bounds, (ws.map fun w => (⟨ascii w.case.nonce, .measured
          (w.case.referenceRuns ++ w.postRuns)
          (replyFrame w.case.referenceDigest)⟩ : CaseSpec)).mapM
            (CaseSpec.referenceLowerBound T clock) = some bounds ∧
        Pointwise (fun w L => clock.honestLower w.refTrue ≤ L) ws bounds
  | [], _ => ⟨[], rfl, .nil⟩
  | w :: ws, h => by
    obtain ⟨hFrame, hValid, hNonempty, hRuns⟩ := h w (List.mem_cons_self ..)
    obtain ⟨bound, hBound, hLe⟩ := honestLower_le_referenceRunsLowerBound hNonempty hRuns
    obtain ⟨bounds, hBounds, hLes⟩ :=
      reference_bounds T clock ws fun w' hw' => h w' (List.mem_cons_of_mem _ hw')
    refine ⟨bound :: bounds, ?_, .cons hLe hLes⟩
    simp [List.mapM_cons, CaseSpec.referenceLowerBound, hFrame, hValid, hBound, hBounds]

/-- If each trial log passes `checkTrial` with its certified result, the logs pass together. -/
private theorem trials_checked (T : Task) (π : TimingPolicy) (p : EvaluationPlan)
    (logOf : CaseRecord → List Event) :
    ∀ (ws : List CaseRecord),
      (∀ w ∈ ws, checkTrial T π (w.binding p) (logOf w) = some (w.certified p)) →
      checkEachTrial T π (ws.map (·.binding p)) (ws.map logOf) = some (ws.map (·.certified p))
  | [], _ => rfl
  | w :: ws, h => by
    simp [checkEachTrial, h w (List.mem_cons_self ..),
      trials_checked T π p logOf ws fun w' hw' => h w' (List.mem_cons_of_mem _ hw')]

/-- On an honest archive every record check passes. The payout is the plan's rule, and the printed
speedup the continuous rule, on the certified bounds: the candidate bounds are the readings' upper
bounds and each reference bound is at least `honestLower`. -/
private theorem honest_archive_score {p : EvaluationPlan} {a : RunArchive} {hs : List CaseRecord}
    (h : HonestArchive p a hs) :
    ∃ refBounds, Pointwise (fun w L => p.clock.honestLower w.refTrue ≤ L) hs refBounds ∧
      verifyRun p a = p.score refBounds (hs.map (·.certified p)) ∧
      certifiedSpeedupMilli p a = speedupMilli refBounds (hs.map (·.certified p)) := by
  have hAdm := h.admissible
  simp only [RunArchive.admissible, Bool.and_eq_true, decide_eq_true_eq] at hAdm
  obtain ⟨⟨-, -, hPlan, -, -, -, hPostNonempty⟩, -⟩ := hAdm
  have hNonces : (p.cases.map fun c => ascii c.nonce).Nodup := by
    have : ((p.cases.map TestCase.nonce).map ascii).Nodup :=
      List.Pairwise.map ascii (fun _ _ hne heq => hne (ascii_injective heq)) h.nonces
    rwa [List.map_map] at this
  have hFacts := fun w hw =>
    task_facts hNonces h.cases h.verdicts hw (h.honest w hw).accepted
  obtain ⟨refBounds, hRef, hLe⟩ := reference_bounds (p.toTask a.verdicts) p.clock hs fun w hw =>
    ⟨isCompleteReply_replyFrame (h.honest w hw).referenceDigest,
      by rw [(hFacts w hw).1]; exact (hFacts w hw).2.2,
      fun hEmpty => hPostNonempty (by
        rw [h.postReference]
        exact List.mem_map.2 ⟨w, hw, (List.append_eq_nil_iff.1 hEmpty).2⟩),
      (h.honest w hw).reference⟩
  have hTrials := trials_checked (p.toTask a.verdicts) ⟨ascii p.schema, p.deadlineNs, p.clock⟩ p
    (fun w => runProtocol (p.toTask a.verdicts) []
      (w.transcript.map fun s => PlatformReply.parse ((ascii s).splitOn 32))) hs fun w hw => by
    obtain ⟨hOrdered, -⟩ := (h.honest w hw).candidate
    have hFrame := isCompleteReply_replyFrame (h.honest w hw).commitment
    have hRate : p.clock.ratePpm < ppm := h.rate
    rw [(h.honest w hw).transcript, runProtocol_compliantReplies _ _ _ _ _ hFrame]
    simp [checkTrial, compliantEvents, CaseRecord.binding, CaseRecord.certified, hOrdered, hFrame,
      hRate, (hFacts w hw).1, (hFacts w hw).2.1]
  have hSpecs : (p.toManifest a.postReference).cases = hs.map fun w =>
      (⟨ascii w.case.nonce, .measured (w.case.referenceRuns ++ w.postRuns)
        (replyFrame w.case.referenceDigest)⟩ : CaseSpec) := by
    simp only [EvaluationPlan.toManifest, h.cases, h.postReference, caseSpecs_map]
  have hEval : ∀ score : ScoringRule Nat,
      evaluate { p.toEvaluator a.verdicts with score := fun _ => score }
        (p.toManifest a.postReference) (a.toBundle p) =
          some (score refBounds (hs.map (·.certified p))) := by
    have hManifest : (a.toBundle p).manifest = p.toManifest a.postReference := by
      simp [RunArchive.toBundle, hPlan]
    have hTask : (p.toManifest a.postReference).policy.taskId =
        (p.toEvaluator a.verdicts).taskId := by
      simp [EvaluationPlan.toManifest, EvaluationPlan.toEvaluator, h.schema]
    have hChecker : (p.toManifest a.postReference).checkerVersion =
        (p.toEvaluator a.verdicts).checkerVersion := rfl
    have hRuleId : (p.toManifest a.postReference).ruleId = (p.toEvaluator a.verdicts).ruleId := rfl
    have hMode : (p.toManifest a.postReference).referenceMode =
        (p.toEvaluator a.verdicts).referenceMode := rfl
    have hAll : (p.toManifest a.postReference).cases.all
        (fun c => (p.toEvaluator a.verdicts).referenceMode.allows c.reference) = true := by
      rw [hSpecs]; simp [EvaluationPlan.toEvaluator, ReferenceMode.allows]
    have hNe : (p.toManifest a.postReference).cases ≠ [] := by
      rw [hSpecs]; simpa using h.nonempty
    have hRef' : (p.toManifest a.postReference).cases.mapM (CaseSpec.referenceLowerBound
        (p.toEvaluator a.verdicts).task (p.toManifest a.postReference).referenceClockModel) =
          some refBounds := by
      rw [hSpecs]; exact hRef
    have hBindings : (p.toManifest a.postReference).trialBindings = hs.map (·.binding p) := by
      simp only [EvaluationManifest.trialBindings, hSpecs, List.map_map]; rfl
    have hLogs : (a.toBundle p).trialLogs = hs.map fun w =>
        runProtocol (p.toTask a.verdicts) []
          (w.transcript.map fun s => PlatformReply.parse ((ascii s).splitOn 32)) := by
      simp only [RunArchive.toBundle, h.trialEvents, List.map_map]; rfl
    have hNodup : ((hs.map (·.binding p)).map (·.nonce)).Nodup := by
      rw [h.cases, List.map_map] at hNonces
      simpa [List.map_map, CaseRecord.binding, Function.comp_def] using hNonces
    have hCand : checkAllTrials (p.toEvaluator a.verdicts).task
        (p.toManifest a.postReference).policy (p.toManifest a.postReference).trialBindings
        (a.toBundle p).trialLogs = some (hs.map (·.certified p)) := by
      rw [hBindings, hLogs]
      simp only [checkAllTrials, hNodup, ↓reduceIte]
      exact hTrials
    intro score
    simp [evaluate, guard, hManifest, hTask, hChecker, hRuleId, hMode, hAll, hNe, hRef', hCand]
  refine ⟨refBounds, hLe, ?_, ?_⟩
  · have := hEval p.score
    simp only [verifyRun, withVeto, h.admissible, RunArchive.timingPayout, payout, ↓reduceIte]
    exact congrArg (·.getD 0) this
  · have := hEval speedupMilli
    simp only [certifiedSpeedupMilli, withVeto, h.admissible, payout, ↓reduceIte]
    exact congrArg (·.getD 0) this

/-- The certified candidate bound of an honest case is at most `honestUpper` of its true
interval. -/
private theorem certified_within {p : EvaluationPlan} {a : RunArchive} {hs : List CaseRecord}
    (h : HonestArchive p a hs) {w : CaseRecord} (hw : w ∈ hs) :
    (w.certified p).duration ≤ p.clock.honestUpper w.candTrue := by
  obtain ⟨-, t₀, t₁, hHolds, hd⟩ := (h.honest w hw).candidate
  exact ClockModel.upperBound_le_honestUpper hHolds hd

/-- The candidate result of an honest case with its duration degraded to `honestUpper` of the true
interval between its readings. -/
def CaseRecord.degraded (p : EvaluationPlan) (w : CaseRecord) : CandidateResult :=
  { w.certified p with duration := p.clock.honestUpper w.candTrue }

/-- **Tightness of the payout (the brief's tightness theorem).** On an archive of an honest
execution, `verifyRun` pays at least the plan's rule evaluated on the degraded durations: the
reference charged `honestLower` of its true duration and the candidate `honestUpper` of its true
interval. With `verifyRun_sound` this encloses the payout from both sides. -/
theorem honest_archive_tight {p : EvaluationPlan} {a : RunArchive} {hs : List CaseRecord}
    (h : HonestArchive p a hs) :
    p.score (hs.map fun w => p.clock.honestLower w.refTrue) (hs.map (·.degraded p)) ≤
      verifyRun p a := by
  obtain ⟨refBounds, hLe, hEq, -⟩ := honest_archive_score h
  rw [hEq]
  exact p.score_monotone (pointwise_map_left _ hLe)
    (pointwise_map_left _ (pointwise_map _ hs fun w hw => ⟨rfl, rfl, rfl, certified_within h hw⟩))

/-- **Tightness of the printed speedup.** On an archive of an honest execution, the certified
geometric-mean speedup is at least the same quantity on the degraded durations. With
`certifiedSpeedupMilli_sound` this encloses it from both sides. -/
theorem honest_archive_speedup_tight {p : EvaluationPlan} {a : RunArchive} {hs : List CaseRecord}
    (h : HonestArchive p a hs) :
    speedupMilli (hs.map fun w => p.clock.honestLower w.refTrue) (hs.map (·.degraded p)) ≤
      certifiedSpeedupMilli p a := by
  obtain ⟨refBounds, hLe, -, hEq⟩ := honest_archive_score h
  rw [hEq]
  exact speedupMilli_monotone (pointwise_map_left _ hLe)
    (pointwise_map_left _ (pointwise_map _ hs fun w hw => ⟨rfl, rfl, rfl, certified_within h hw⟩))

/-- **Honest fast submissions are paid, speedup rule.** If the archive records an honest execution
and every case clears the target on its degraded durations, the payout of the binary is 1. -/
theorem honest_speedup_archive_paid {p : EvaluationPlan} {a : RunArchive} {hs : List CaseRecord}
    (h : HonestArchive p a hs) (hRule : p.rule = "speedup") (hTarget : 0 < p.speedupNum)
    (hFast : ∀ w ∈ hs, p.speedupNum * max 1 (p.clock.honestUpper w.candTrue) ≤
      p.speedupDen * p.clock.honestLower w.refTrue) :
    verifyRun p a = 1 := by
  obtain ⟨refBounds, hLe, hEq, -⟩ := honest_archive_score h
  have hScore : p.score = speedupRule p.speedupNum p.speedupDen := by
    simp [EvaluationPlan.score, hRule]
  rw [hEq, hScore]
  exact speedupRule_pays_honest p.clock (·.refTrue) (·.candTrue) h.nonempty hTarget hLe
    (pointwise_map _ hs fun w hw => ⟨rfl, certified_within h hw⟩) hFast

/-- **Honest submissions in time are paid, deadline rule.** If the archive records an honest
execution and every degraded candidate duration meets the deadline, the payout of the binary
is 1. -/
theorem honest_deadline_archive_paid {p : EvaluationPlan} {a : RunArchive} {hs : List CaseRecord}
    (h : HonestArchive p a hs) (hRule : p.rule = "deadline")
    (hInTime : ∀ w ∈ hs, p.clock.honestUpper w.candTrue ≤ p.deadlineNs) :
    verifyRun p a = 1 := by
  obtain ⟨refBounds, -, hEq, -⟩ := honest_archive_score h
  have hScore : p.score = deadlineRule p.deadlineNs := by simp [EvaluationPlan.score, hRule]
  rw [hEq, hScore]
  exact deadlineRule_pays_honest p.clock (·.candTrue) refBounds h.nonempty
    (pointwise_map _ hs fun w hw => ⟨rfl, certified_within h hw⟩) hInTime

/-- The entry point of `timing-verifier verify` is `verifyRun` on the decoded archive, so the three
theorems above are statements about what the binary prints. -/
theorem verifyArchiveJson_eq_verifyRun {p : EvaluationPlan} {archiveJson : String} {a : RunArchive}
    (h : decodeJson archiveJson RunArchive = some a) :
    verifyArchiveJson p archiveJson = verifyRun p a := by
  simp [verifyArchiveJson, h]

/-! ### Worked instance

A clock with a rate bound of 200 ppm and a granularity of 1000 ns. Two cases. The reference runs
span at least 50 ms and 80 ms, the candidate readings at most 4 ms and 5 ms. The degraded durations
are 49,976,004 against 4,005,602 ns and 79,964,007 against 5,006,002 ns, so both cases clear a 10×
target and a 5.01 ms deadline, in the floor-and-ceiling form and in the closed form. -/

private def demoClock : ClockModel := ⟨200, 1000⟩

example : demoClock.honestLower 50000000 = 49976004 ∧ demoClock.honestUpper 4000000 = 4005602 ∧
    demoClock.honestLower 80000000 = 79964007 ∧ demoClock.honestUpper 5000000 = 5006002 ∧
    10 * max 1 (demoClock.honestUpper 4000000) ≤ 1 * demoClock.honestLower 50000000 ∧
    10 * max 1 (demoClock.honestUpper 5000000) ≤ 1 * demoClock.honestLower 80000000 ∧
    demoClock.honestUpper 5000000 ≤ 5010000 := by decide

example : 10 * max 1 (demoClock.honestUpper 4000000) ≤ 1 * demoClock.honestLower 50000000 :=
  ClockModel.speedup_margin (by decide) (by decide)

example : demoClock.honestUpper 5000000 ≤ 5010000 :=
  ClockModel.deadline_margin (by decide) (by decide)

example : speedupRule 10 1 [demoClock.lowerBound 50000300, demoClock.lowerBound 80000100]
    [⟨[], [], true, demoClock.upperBound 4000000⟩,
      ⟨[], [], true, demoClock.upperBound 5000000⟩] = 1 :=
  speedupRule_pays_honest demoClock Prod.fst Prod.snd
    (cases := [(50000000, 4000000), (80000000, 5000000)]) (by simp) (by decide)
    (.cons (by decide) (.cons (by decide) .nil)) (.cons (by decide) (.cons (by decide) .nil))
    (by decide)

/-! The same two cases as a plan and an archive of the binary. The archive satisfies
`HonestArchive`, so the theorems give a payout of 1 under either rule, and evaluating `verifyRun`
agrees. -/

private def demoPlan (rule : String) : EvaluationPlan where
  schema := "certified-timing/2"
  runId := "demo"
  consumer := "demo"
  candidateArtifact := "a1"
  referenceVersion := "r1"
  candidateClock := "boot"
  referenceClock := "mono"
  managerDigest := "m"
  verifierDigest := "v"
  clockRatePpm := 200
  clockGranularityNs := 1000
  rule := rule
  speedupNum := 10
  speedupDen := 1
  deadlineNs := 5010000
  readyTimeoutMs := 1000
  replyTimeoutMs := 1000
  revealTimeoutMs := 1000
  maxRevealBytes := 1000
  envelope := ⟨"0-3", "max", "max", "unreadable", "unreadable"⟩
  cases := [⟨"n1", "x1", "d1", [⟨0, 50000000⟩, ⟨0, 50001000⟩]⟩,
    ⟨"n2", "x2", "d2", [⟨0, 80000000⟩, ⟨0, 80000500⟩]⟩]

private def demoRecords : List CaseRecord :=
  [⟨⟨"n1", "x1", "d1", [⟨0, 50000000⟩, ⟨0, 50001000⟩]⟩, ⟨"c1", "ok", true, true⟩, [⟨0, 50000300⟩],
      ["value 6e31", "value 6131", "done", "reading boot 1000", "done", "reply 63310a",
        "reading boot 4001000", "done"], 1000, 4001000, 50000000, 4000000⟩,
    ⟨⟨"n2", "x2", "d2", [⟨0, 80000000⟩, ⟨0, 80000500⟩]⟩, ⟨"c2", "ok", true, true⟩, [⟨0, 80000100⟩],
      ["value 6e32", "value 6131", "done", "reading boot 2000", "done", "reply 63320a",
        "reading boot 5002000", "done"], 2000, 5002000, 80000000, 5000000⟩]

private def demoArchive (rule : String) : RunArchive where
  plan := demoPlan rule
  isolation := "ok"
  trialEvents := demoRecords.map (·.transcript)
  postReference := demoRecords.map (·.postRuns)
  environment := List.replicate 3 (demoPlan rule).envelope
  verdicts := demoRecords.map (·.verdict)
  vetoTestsPassed := true

/-- A clock that reads true time obeys the demo clock model. -/
private theorem demo_exact_clock (r₀ r₁ : Nat) : demoClock.Holds r₀ r₀ r₁ r₁ := by
  simp only [ClockModel.Holds, demoClock, ppm]; omega

/-- The demo archive records an honest execution under either rule. -/
private theorem demo_honest (rule : String) (hRule : rule = "speedup" ∨ rule = "deadline") :
    HonestArchive (demoPlan rule) (demoArchive rule) demoRecords := by
  rcases hRule with rfl | rfl <;> exact {
    admissible := by decide +kernel
    schema := rfl
    rate := by decide
    nonces := by decide +kernel
    cases := rfl
    verdicts := rfl
    postReference := rfl
    trialEvents := rfl
    nonempty := by simp [demoRecords]
    honest := fun w hw => by
      simp only [demoRecords, List.mem_cons, List.not_mem_nil, or_false] at hw
      rcases hw with rfl | rfl <;> exact {
        accepted := by decide
        commitment := by decide +kernel
        referenceDigest := by decide +kernel
        transcript := by decide +kernel
        candidate := ⟨by decide, _, _, demo_exact_clock _ _, by decide⟩
        reference := fun run hrun => by
          simp only [List.cons_append, List.nil_append, List.mem_cons, List.not_mem_nil,
            or_false] at hrun
          rcases hrun with rfl | rfl | rfl <;>
            exact ⟨by decide, _, _, demo_exact_clock _ _, by decide⟩ } }

example : verifyRun (demoPlan "speedup") (demoArchive "speedup") = 1 :=
  honest_speedup_archive_paid (demo_honest _ (.inl rfl)) rfl (by decide) (by decide)

example : verifyRun (demoPlan "deadline") (demoArchive "deadline") = 1 :=
  honest_deadline_archive_paid (demo_honest _ (.inr rfl)) rfl (by decide)

example : verifyRun (demoPlan "speedup") (demoArchive "speedup") = 1 ∧
    verifyRun (demoPlan "deadline") (demoArchive "deadline") = 1 := by decide +kernel

end Verifier

#print axioms blind_answers_prob
#print axioms blind_answers_count
#print axioms mixed_strategy_count
#print axioms worker_blind_count
#print axioms all_blind_count
#print axioms Strategy.ofWorker_output
#print axioms Strategy.ofWorker_isBlind
#print axioms prepared_answers_prob
#print axioms prepared_answers_count
#print axioms ClockModel.upperBound_le_honestUpper
#print axioms ClockModel.honestLower_le_lowerBound
#print axioms ClockModel.readings_ordered
#print axioms honestLower_le_referenceRunsLowerBound
#print axioms speedupRule_pays_honest
#print axioms deadlineRule_pays_honest
#print axioms ClockModel.speedup_margin
#print axioms ClockModel.deadline_margin
#print axioms Verifier.isCompleteReply_replyFrame
#print axioms Verifier.runProtocol_compliantReplies
#print axioms Verifier.honest_archive_tight
#print axioms Verifier.honest_archive_speedup_tight
#print axioms Verifier.honest_speedup_archive_paid
#print axioms Verifier.honest_deadline_archive_paid
#print axioms Verifier.verifyArchiveJson_eq_verifyRun

end CertifiedTiming
