/-!
# Receipts for timed grading

A grader that times a submission must not let the submission influence the reported time. This
file models one timed attempt, defines the receipt checker that the `receipt` command runs, and
proves what an accepted receipt says about the run that produced it.

* `World`, `Step` and `Reachable` give the ideal execution. A trusted controller (`next`) permits
  one effect at a time: issue, bind, start the clock, disclose the input, receive the reply, stop
  the clock, seal. Abort is permitted at every stage. The worker acts arbitrarily in between: it
  waits, overwrites the reply channel, and writes diagnostics such as a self-reported time.
* The actual cost of a run is the time from disclosure of the input to receipt of the reply. It
  is read from `World.disclosed` and `World.delivered`, which the receipt never sees.
* `check` reads only the controller's record. `decodeBundle` parses that record from bytes and
  accepts only canonical encodings. `verifyBytes` is the function the CLI runs.

External premises are explicit hypotheses: `Reachable` (the monitor ran this controller),
`decodeBundle b = some w.obs` (the signed bytes are this run's record) and `ClockLaw` (each reading
is within the policy's allowance of the true time on the attempt's clock).
-/

namespace Receipt

/-- Bytes, one `Nat` per byte, so that the kernel evaluates them with its built-in arithmetic. -/
abbrev Bytes := List Nat

def ascii (s : String) : Bytes := s.toList.map Char.toNat

/-! ## Tasks, policies and attempts -/

/-- A task derives the challenge from the issued nonce and checks a reply exactly. -/
structure Task where
  gen : Bytes → Bytes
  correct : Bytes → Bytes → Bool

/-- A frozen policy, supplied by the verifier. Times are ticks of the attempt's clock.
`allowance` bounds the error of one clock reading. -/
structure Policy where
  task : Bytes
  budget : Nat
  allowance : Nat
  deriving DecidableEq, Repr

/-- An attempt as issued after the submission was fixed. -/
structure Attempt where
  nonce : Bytes
  artifact : Bytes
  clock : Bytes
  deriving DecidableEq, Repr

/-! ## Ideal execution -/

/-- Observations. Only the controller's transitions record them. -/
inductive Obs
  | issue (nonce : Bytes)
  | bind (artifact : Bytes)
  | start (clock : Bytes) (reading : Nat)
  | disclose (input : Bytes)
  | receive (reply : Bytes)
  | stop (clock : Bytes) (reading : Nat)
  | seal (ok : Bool)
  deriving DecidableEq, Repr

inductive Effect
  | issue | bind | start | disclose (input : Bytes) | receive | stop | seal | halt
  deriving DecidableEq, Repr

/-- The controller: the one effect it permits next, given its record so far. -/
def next (T : Task) : List Obs → Effect
  | [] => .issue
  | [.issue _] => .bind
  | [.issue _, .bind _] => .start
  | [.issue n, .bind _, .start _ _] => .disclose (T.gen n)
  | [.issue _, .bind _, .start _ _, .disclose _] => .receive
  | [.issue _, .bind _, .start _ _, .disclose _, .receive _] => .stop
  | [.issue _, .bind _, .start _ _, .disclose _, .receive _, .stop _ _] => .seal
  | _ => .halt

/-- `now` is the true time on the attempt's clock domain. `log` is the controller's record, each
entry paired with the true time it was taken. `disclosed` and `delivered` say when the input
became accessible and when the complete reply arrived. -/
structure World where
  now : Nat
  log : List (Nat × Obs) := []
  chan : Bytes := []
  diag : List Bytes := []
  disclosed : Option (Nat × Bytes) := none
  delivered : Option (Nat × Bytes) := none

def World.obs (w : World) : List Obs := w.log.map Prod.snd

def World.record (w : World) (o : Obs) : World := { w with log := w.log ++ [(w.now, o)] }

inductive WorkerAct
  | wait (d : Nat)
  | write (reply : Bytes)
  | report (msg : Bytes)

def World.act (w : World) : WorkerAct → World
  | .wait d => { w with now := w.now + d }
  | .write b => { w with chan := b }
  | .report m => { w with diag := w.diag ++ [m] }

/-- One step: an arbitrary worker action, or the effect the controller permits. The platform
supplies the nonce, the loaded digest and the clock readings. -/
inductive Step (T : Task) (w : World) : World → Prop
  | worker (a : WorkerAct) : Step T w (w.act a)
  | issue (n : Bytes) : next T w.obs = .issue → Step T w (w.record (.issue n))
  | bind (d : Bytes) : next T w.obs = .bind → Step T w (w.record (.bind d))
  | start (c : Bytes) (r : Nat) : next T w.obs = .start → Step T w (w.record (.start c r))
  | disclose (x : Bytes) : next T w.obs = .disclose x →
      Step T w { w.record (.disclose x) with disclosed := some (w.now, x) }
  | receive : next T w.obs = .receive →
      Step T w { w.record (.receive w.chan) with delivered := some (w.now, w.chan) }
  | stop (c : Bytes) (r : Nat) : next T w.obs = .stop → Step T w (w.record (.stop c r))
  | seal : next T w.obs = .seal → Step T w (w.record (.seal true))
  | abort : next T w.obs ≠ .halt → Step T w (w.record (.seal false))

inductive Reachable (T : Task) : World → Prop
  | init (t : Nat) : Reachable T { now := t }
  | step {w w' : World} : Reachable T w → Step T w w' → Reachable T w'

/-- Primitive law of the declared clock: every reading on `clk` that the controller recorded is
within `ε` ticks of the true time at which it was taken. -/
def ClockLaw (clk : Bytes) (ε : Nat) (w : World) : Prop :=
  ∀ t r, (t, Obs.start clk r) ∈ w.log ∨ (t, Obs.stop clk r) ∈ w.log → r ≤ t + ε ∧ t ≤ r + ε

/-! ## The checker -/

structure Measurement where
  input : Bytes
  reply : Bytes
  correct : Bool
  charge : Nat
  deriving DecidableEq, Repr

/-- Accepts only a complete, sealed record bound to the attempt, and charges the clock interval
plus one allowance per reading. Reversed readings are rejected before subtraction. -/
def check (T : Task) (π : Policy) (a : Attempt) : List Obs → Option Measurement
  | [.issue n, .bind d, .start c r₀, .disclose x, .receive y, .stop c' r₁, .seal true] =>
    if n = a.nonce ∧ d = a.artifact ∧ c = a.clock ∧ c' = a.clock ∧ x = T.gen n ∧ r₀ ≤ r₁ then
      some ⟨x, y, T.correct x y, r₁ - r₀ + 2 * π.allowance⟩
    else none
  | _ => none

/-- What the run actually did: its input, reply and the cost from disclosure to delivery. -/
def ideal (T : Task) (w : World) : Option Measurement :=
  match w.disclosed, w.delivered with
  | some (tD, x), some (tR, y) => some ⟨x, y, T.correct x y, tR - tD⟩
  | _, _ => none

/-- `m` agrees with `i` on input, reply and correctness, and charges at least `i`'s cost. -/
def Measurement.Covers (m i : Measurement) : Prop :=
  m.input = i.input ∧ m.reply = i.reply ∧ m.correct = i.correct ∧ i.charge ≤ m.charge

inductive Verdict | accepted | candidateFailed | infrastructureInvalid
  deriving DecidableEq, Repr

def Measurement.passes (π : Policy) (m : Measurement) : Bool := m.correct && decide (m.charge ≤ π.budget)

/-- Only `accepted` may produce a positive reward. -/
def verdict (π : Policy) : Option Measurement → Verdict
  | some m => if m.passes π then .accepted else .candidateFailed
  | none => .infrastructureInvalid

/-! ## Invariants of reachable runs -/

structure Inv (w : World) : Prop where
  sorted : (w.log.map Prod.fst).Pairwise (· ≤ ·)
  past : ∀ p ∈ w.log, p.1 ≤ w.now
  disclosed : ∀ t x, (t, Obs.disclose x) ∈ w.log → w.disclosed = some (t, x)
  delivered : ∀ t y, (t, Obs.receive y) ∈ w.log → w.delivered = some (t, y)

theorem next_disclose {T : Task} {os : List Obs} {x : Bytes} (h : next T os = .disclose x) :
    ∃ n d c r, os = [.issue n, .bind d, .start c r] := by
  unfold next at h; split at h <;> simp_all

theorem next_receive {T : Task} {os : List Obs} (h : next T os = .receive) :
    ∃ n d c r x, os = [.issue n, .bind d, .start c r, .disclose x] := by
  unfold next at h; split at h <;> simp_all

theorem mem_obs {w : World} {t : Nat} {o : Obs} (h : (t, o) ∈ w.log) : o ∈ w.obs :=
  List.mem_map.2 ⟨_, h, rfl⟩

theorem record_times {w : World} (hw : Inv w) (o : Obs) :
    ((w.record o).log.map Prod.fst).Pairwise (· ≤ ·) ∧ ∀ p ∈ (w.record o).log, p.1 ≤ w.now := by
  simp only [World.record, List.map_append, List.map_cons, List.map_nil, List.pairwise_append,
    List.pairwise_singleton, List.mem_singleton, true_and, List.mem_append]
  refine ⟨⟨hw.sorted, fun a ha b hb => ?_⟩, fun p hp => ?_⟩
  · obtain ⟨p, hp, rfl⟩ := List.mem_map.1 ha
    exact hb ▸ hw.past p hp
  · rcases hp with hp | rfl
    · exact hw.past p hp
    · exact Nat.le_refl _

theorem inv_record {w : World} (hw : Inv w) (o : Obs) (hd : ∀ x, o ≠ .disclose x)
    (hr : ∀ y, o ≠ .receive y) : Inv (w.record o) where
  sorted := (record_times hw o).1
  past := (record_times hw o).2
  disclosed t x h := by
    simp only [World.record, List.mem_append, List.mem_singleton, Prod.mk.injEq] at h
    rcases h with h | ⟨-, h⟩
    · exact hw.disclosed t x h
    · exact absurd h.symm (hd x)
  delivered t y h := by
    simp only [World.record, List.mem_append, List.mem_singleton, Prod.mk.injEq] at h
    rcases h with h | ⟨-, h⟩
    · exact hw.delivered t y h
    · exact absurd h.symm (hr y)

theorem inv_reachable {T : Task} {w : World} (h : Reachable T w) : Inv w := by
  induction h with
  | init t => exact ⟨by simp, by simp, by simp, by simp⟩
  | @step w _ _ hs ih =>
    cases hs with
    | worker a =>
      cases a <;> exact ⟨ih.sorted, fun p hp => by simp [World.act]; have := ih.past p hp; omega,
        ih.disclosed, ih.delivered⟩
    | disclose x hn =>
      obtain ⟨n, d, c, r, hos⟩ := next_disclose hn
      refine ⟨(record_times ih _).1, (record_times ih _).2, fun t x' h => ?_, fun t y h => ?_⟩
      · simp only [World.record, List.mem_append, List.mem_singleton, Prod.mk.injEq] at h
        rcases h with h | ⟨rfl, h⟩
        · have := mem_obs h; simp [hos] at this
        · cases h; rfl
      · simp only [World.record, List.mem_append, List.mem_singleton, Prod.mk.injEq] at h
        rcases h with h | ⟨-, h⟩
        · exact ih.delivered t y h
        · cases h
    | receive hn =>
      obtain ⟨n, d, c, r, x, hos⟩ := next_receive hn
      refine ⟨(record_times ih _).1, (record_times ih _).2, fun t x' h => ?_, fun t y h => ?_⟩
      · simp only [World.record, List.mem_append, List.mem_singleton, Prod.mk.injEq] at h
        rcases h with h | ⟨-, h⟩
        · exact ih.disclosed t x' h
        · cases h
      · simp only [World.record, List.mem_append, List.mem_singleton, Prod.mk.injEq] at h
        rcases h with h | ⟨rfl, h⟩
        · have := mem_obs h; simp [hos] at this
        · cases h; rfl
    | _ => exact inv_record ih _ (by simp) (by simp)

/-! ## Soundness -/

/-- A worker action cannot change the controller's record or the semantic disclosure and delivery
events. It can change the time, the reply channel and its own diagnostics. -/
theorem worker_preserves_authority (w : World) (a : WorkerAct) :
    (w.act a).log = w.log ∧ (w.act a).disclosed = w.disclosed ∧ (w.act a).delivered = w.delivered := by
  cases a <;> exact ⟨rfl, rfl, rfl⟩

/-- Consequently no worker action, a self-reported time included, changes what the checker sees. -/
theorem check_ignores_worker (T : Task) (π : Policy) (a : Attempt) (w : World) (act : WorkerAct) :
    check T π a (w.act act).obs = check T π a w.obs := by
  simp [World.obs, (worker_preserves_authority w act).1]

/-- An accepted record pins down the run: the attempt's nonce, artifact and clock, the disclosed
input and the exact reply delivered, and clock readings bracketing disclosure and delivery. -/
theorem receipt_refines_execution {T : Task} {π : Policy} {a : Attempt} {w : World} {m : Measurement}
    (hr : Reachable T w) (hc : check T π a w.obs = some m) :
    ∃ t₀ t₁ t₂ t₃ t₄ t₅ t₆ r₀ r₁,
      w.log = [(t₀, .issue a.nonce), (t₁, .bind a.artifact), (t₂, .start a.clock r₀),
        (t₃, .disclose m.input), (t₄, .receive m.reply), (t₅, .stop a.clock r₁), (t₆, .seal true)] ∧
      w.disclosed = some (t₃, m.input) ∧ w.delivered = some (t₄, m.reply) ∧
      t₂ ≤ t₃ ∧ t₄ ≤ t₅ ∧ m.input = T.gen a.nonce ∧ m.correct = T.correct m.input m.reply ∧
      r₀ ≤ r₁ ∧ m.charge = r₁ - r₀ + 2 * π.allowance := by
  have hi := inv_reachable hr
  unfold World.obs at hc
  match hl : w.log, hc with
  | [(t₀, .issue n), (t₁, .bind d), (t₂, .start c r₀), (t₃, .disclose x), (t₄, .receive y),
      (t₅, .stop c' r₁), (t₆, .seal true)], hc =>
    simp only [List.map_cons, List.map_nil, check] at hc
    split at hc
    · rename_i h
      obtain ⟨rfl, rfl, rfl, rfl, rfl, h⟩ := h
      cases hc
      have hs := hi.sorted
      simp only [hl, List.map_cons, List.map_nil, List.pairwise_cons, List.mem_cons,
        List.not_mem_nil, or_false, forall_eq_or_imp, forall_eq] at hs
      exact ⟨t₀, t₁, t₂, t₃, t₄, t₅, t₆, r₀, r₁, rfl,
        hi.disclosed t₃ _ (by simp [hl]), hi.delivered t₄ _ (by simp [hl]),
        hs.2.2.1.1, hs.2.2.2.2.1.1, rfl, rfl, h, rfl⟩
    · cases hc

/-- For an accepted record, the actual cost from disclosure to delivery is at most the charge. -/
theorem accepted_charge_bounds_cost {T : Task} {π : Policy} {a : Attempt} {w : World}
    {m : Measurement} (hr : Reachable T w) (hc : check T π a w.obs = some m)
    (hclock : ClockLaw a.clock π.allowance w) :
    ∃ i, ideal T w = some i ∧ m.Covers i := by
  obtain ⟨t₀, t₁, t₂, t₃, t₄, t₅, t₆, r₀, r₁, hl, hd, hv, h23, h45, -, hcor, hr01, hch⟩ :=
    receipt_refines_execution hr hc
  have c₀ := hclock t₂ r₀ (.inl (by simp [hl]))
  have c₁ := hclock t₅ r₁ (.inr (by simp [hl]))
  refine ⟨⟨m.input, m.reply, T.correct m.input m.reply, t₄ - t₃⟩, by simp [ideal, hd, hv], rfl, rfl,
    hcor, ?_⟩
  simp only [hch]
  omega

/-! ## Scores -/

/-- `R` holds between corresponding elements of two lists of equal length. -/
inductive Pointwise {α β : Type} (R : α → β → Prop) : List α → List β → Prop
  | nil : Pointwise R [] []
  | cons {a b as bs} : R a b → Pointwise R as bs → Pointwise R (a :: as) (b :: bs)

/-- A score that cannot increase when any charge increases. -/
def ScoreAntitone (S : List Measurement → Nat) : Prop :=
  ∀ ms is, Pointwise Measurement.Covers ms is → S ms ≤ S is

def checkEach (T : Task) (π : Policy) : List Attempt → List (List Obs) → Option (List Measurement)
  | [], [] => some []
  | a :: as, os :: oss => do
    let m ← check T π a os
    let ms ← checkEach T π as oss
    pure (m :: ms)
  | _, _ => none

/-- Checks a campaign against the externally expected list of attempts: distinct nonces, and one
record per attempt, in order, none missing or extra. -/
def checkAll (T : Task) (π : Policy) (as : List Attempt) (oss : List (List Obs)) :
    Option (List Measurement) :=
  if (as.map (·.nonce)).Nodup then checkEach T π as oss else none

theorem checkEach_covers {T : Task} {π : Policy} :
    ∀ {as : List Attempt} {ws : List World} {ms : List Measurement},
      (∀ w ∈ ws, Reachable T w) → checkEach T π as (ws.map World.obs) = some ms →
      Pointwise (fun a w => ClockLaw a.clock π.allowance w) as ws →
      ∃ is, ws.mapM (ideal T) = some is ∧ Pointwise Measurement.Covers ms is
  | [], [], ms, _, hc, _ => by cases hc; exact ⟨[], rfl, .nil⟩
  | a :: as, w :: ws, ms, hr, hc, .cons hcl hcls => by
    simp only [List.map_cons, checkEach, Option.bind_eq_bind, Option.bind_eq_some_iff,
      Option.pure_def, Option.some.injEq] at hc
    obtain ⟨m, hm, ms', hms, rfl⟩ := hc
    obtain ⟨i, hi, hcov⟩ := accepted_charge_bounds_cost (hr w (by simp)) hm hcl
    obtain ⟨is, his, hcovs⟩ := checkEach_covers (fun w h => hr w (by simp [h])) hms hcls
    exact ⟨i :: is, by simp [List.mapM_cons, hi, his], .cons hcov hcovs⟩

/-- The certified score of a campaign is at most the score of the same answers at their actual
costs, for every score that cannot increase with cost. -/
theorem certified_score_le_ideal {T : Task} {π : Policy} {S : List Measurement → Nat}
    (hS : ScoreAntitone S) {as : List Attempt} {ws : List World} {ms : List Measurement}
    (hr : ∀ w ∈ ws, Reachable T w) (hc : checkAll T π as (ws.map World.obs) = some ms)
    (hclock : Pointwise (fun a w => ClockLaw a.clock π.allowance w) as ws) :
    ∃ is, ws.mapM (ideal T) = some is ∧ S ms ≤ S is := by
  unfold checkAll at hc
  split at hc
  · obtain ⟨is, h, hcov⟩ := checkEach_covers hr hc hclock
    exact ⟨is, h, hS ms is hcov⟩
  · cases hc

/-- Every case correct and within the deadline `B`. -/
def allPass (B : Nat) (ms : List Measurement) : Nat :=
  if ms.all (fun m => m.correct && decide (m.charge ≤ B)) then 1 else 0

theorem allPass_antitone (B : Nat) : ScoreAntitone (allPass B) := by
  intro ms is h
  suffices ms.all (fun m => m.correct && decide (m.charge ≤ B)) →
      is.all (fun m => m.correct && decide (m.charge ≤ B)) by
    unfold allPass; split <;> split <;> simp_all
  induction h with
  | nil => simp
  | cons hc _ ih =>
    obtain ⟨-, -, hcor, hle⟩ := hc
    simp only [List.all_cons, Bool.and_eq_true, decide_eq_true_eq] at *
    exact fun ⟨⟨h₁, h₂⟩, h₃⟩ => ⟨⟨hcor ▸ h₁, by omega⟩, ih h₃⟩

/-- Product of charges, a charge below one tick counting as one tick. -/
def chargeProd : List Measurement → Nat
  | [] => 1
  | m :: ms => max 1 m.charge * chargeProd ms

/-- Geometric-mean speedup at least `p / q` over baselines `bs`, with every case correct, by the
exact comparison `p ^ k * ∏ uᵢ ≤ q ^ k * ∏ bᵢ`. The target and baselines must be positive. -/
def geoPass (p q : Nat) (bs : List Nat) (ms : List Measurement) : Nat :=
  if ms ≠ [] ∧ ms.length = bs.length ∧ 0 < p ∧ bs.all (0 < ·) ∧ ms.all (·.correct) ∧
      p ^ ms.length * chargeProd ms ≤ q ^ ms.length * bs.foldr (· * ·) 1 then 1 else 0

theorem geoPass_antitone (p q : Nat) (bs : List Nat) : ScoreAntitone (geoPass p q bs) := by
  intro ms is h
  have key : ∀ {ms is}, Pointwise Measurement.Covers ms is → is.length = ms.length ∧
      (ms.all (·.correct) → is.all (·.correct)) ∧ chargeProd is ≤ chargeProd ms := by
    intro ms is h
    induction h with
    | nil => simp
    | cons hc _ ih =>
      obtain ⟨-, -, hcor, hle⟩ := hc
      refine ⟨by simp [ih.1], by simp_all, ?_⟩
      exact Nat.mul_le_mul (by omega) ih.2.2
  obtain ⟨hl, hc, hp⟩ := key h
  unfold geoPass
  split
  · rename_i hm
    obtain ⟨hne, hlen, hp0, hbs, hall, hle⟩ := hm
    have : is ≠ [] := by rintro rfl; exact hne (List.eq_nil_of_length_eq_zero (by simpa using hl.symm))
    have hle' : p ^ bs.length * chargeProd is ≤ q ^ bs.length * bs.foldr (· * ·) 1 := by
      rw [← hlen]; exact Nat.le_trans (Nat.mul_le_mul_left _ hp) hle
    simp [this, hl, hlen, hp0, hbs, hc hall, hle']
  · exact Nat.zero_le _

/-! ## Completeness -/

/-- The record of a compliant run. -/
def compliantLog (T : Task) (a : Attempt) (y : Bytes) (r₀ r₁ : Nat) : List Obs :=
  [.issue a.nonce, .bind a.artifact, .start a.clock r₀, .disclose (T.gen a.nonce), .receive y,
    .stop a.clock r₁, .seal true]

/-- A compliant record with a correct reply within budget is accepted. -/
theorem honest_receipt_accepted (T : Task) (π : Policy) (a : Attempt) (y : Bytes) (r₀ r₁ : Nat)
    (hy : T.correct (T.gen a.nonce) y = true) (h01 : r₀ ≤ r₁)
    (hB : r₁ - r₀ + 2 * π.allowance ≤ π.budget) :
    verdict π (check T π a (compliantLog T a y r₀ r₁)) = .accepted := by
  simp [compliantLog, check, verdict, Measurement.passes, hy, h01, hB]

/-- Compliant runs exist: starting at `t`, the worker reports `msg`, writes `y` and takes `d`
ticks. The clock law holds with no allowance, and the actual cost is `d`. -/
theorem compliant_reachable (T : Task) (a : Attempt) (y msg : Bytes) (t d : Nat) :
    ∃ w, Reachable T w ∧ w.obs = compliantLog T a y t (t + d) ∧ w.diag = [msg] ∧
      ClockLaw a.clock 0 w ∧ ideal T w = some ⟨T.gen a.nonce, y, T.correct (T.gen a.nonce) y, d⟩ := by
  have h := (((((((((((Reachable.init (T := T) t).step (.issue a.nonce rfl)).step
    (.bind a.artifact rfl)).step (.start a.clock t rfl)).step (.disclose _ rfl)).step
    (.worker (.report msg))).step (.worker (.write y))).step (.worker (.wait d))).step
    (.receive rfl)).step (.stop a.clock (t + d) rfl)).step (.seal rfl))
  refine ⟨_, h, rfl, rfl, fun t' r hm => ?_, by simp [ideal, World.record, World.act]⟩
  simp [World.record, World.act] at hm
  omega

/-! ## Wire format

Three canonical ASCII files: a policy, an attempt and a bundle. Byte strings are lowercase hex,
numbers are decimal, names are visible ASCII. A file decodes only if re-encoding its value gives
back the same bytes. -/

def magic : Bytes := ascii "rl-rsi-receipt/1"
def maxBytes : Nat := 65536

def line (ws : List Bytes) : Bytes := List.intercalate [32] ws ++ [10]

def digits : Nat → Nat → Bytes → Bytes
  | 0, _, acc => acc
  | fuel + 1, n, acc => if n < 10 then (48 + n) :: acc else digits fuel (n / 10) ((48 + n % 10) :: acc)

def encDec (n : Nat) : Bytes := digits (n + 1) n []

def parseDec (b : Bytes) : Option Nat :=
  if b.isEmpty then none
  else b.foldl (fun acc c => acc.bind fun v => if 48 ≤ c ∧ c < 58 then some (v * 10 + (c - 48)) else none) (some 0)

def hexDigit (v : Nat) : Nat := if v < 10 then 48 + v else 87 + v

def encHex : Bytes → Bytes
  | [] => []
  | b :: bs => hexDigit (b / 16) :: hexDigit (b % 16) :: encHex bs

def hexVal (c : Nat) : Option Nat :=
  if 48 ≤ c ∧ c < 58 then some (c - 48) else if 97 ≤ c ∧ c < 103 then some (c - 87) else none

def decHex : Bytes → Option Bytes
  | [] => some []
  | [_] => none
  | h :: l :: rest => do pure (((← hexVal h) * 16 + (← hexVal l)) :: (← decHex rest))

/-- Names: letters, digits, `.`, `_`, `:` and `-`. -/
def safe (b : Bytes) : Bool :=
  !b.isEmpty && b.all fun c =>
    (48 ≤ c && c ≤ 57) || (65 ≤ c && c ≤ 90) || (97 ≤ c && c ≤ 122) || c == 45 || c == 46 || c == 58 ||
      c == 95

/-- Decode bytes as lines of space-separated words, keeping only canonical encodings. -/
def canonical {α : Type} (enc : α → Bytes) (parse : List (List Bytes) → Option α) (b : Bytes) :
    Option α :=
  if b.length ≤ maxBytes then
    match (b.splitOn 10).reverse with
    | [] :: ls =>
      match parse (ls.reverse.map (·.splitOn 32)) with
      | some x => if enc x = b then some x else none
      | none => none
    | _ => none
  else none

/-- Accepted bytes are the encoding of the decoded value, so no accepted file has two readings. -/
theorem canonical_encode {α : Type} {enc : α → Bytes} {parse : List (List Bytes) → Option α}
    {b : Bytes} {x : α} (h : canonical enc parse b = some x) : enc x = b := by
  unfold canonical at h
  split at h
  · split at h
    · split at h
      · split at h
        · cases h; assumption
        · cases h
      · cases h
    · cases h
  · cases h

def Policy.encode (π : Policy) : Bytes :=
  line [magic, ascii "policy", π.task, encDec π.budget, encDec π.allowance]

def Attempt.encode (a : Attempt) : Bytes :=
  line [magic, ascii "attempt", encHex a.nonce, encHex a.artifact, a.clock]

def Obs.encode : Obs → Bytes
  | .issue n => line [ascii "issue", encHex n]
  | .bind d => line [ascii "bind", encHex d]
  | .start c r => line [ascii "start", c, encDec r]
  | .disclose x => line [ascii "disclose", encHex x]
  | .receive y => line [ascii "receive", encHex y]
  | .stop c r => line [ascii "stop", c, encDec r]
  | .seal ok => line [ascii "seal", ascii (if ok then "ok" else "abort")]

def encodeBundle (os : List Obs) : Bytes := line [magic, ascii "bundle"] ++ (os.map Obs.encode).flatten

def Obs.parse : List Bytes → Option Obs
  | [k, v] =>
    if k = ascii "issue" then .issue <$> decHex v
    else if k = ascii "bind" then .bind <$> decHex v
    else if k = ascii "disclose" then .disclose <$> decHex v
    else if k = ascii "receive" then .receive <$> decHex v
    else if k = ascii "seal" ∧ v = ascii "ok" then some (.seal true)
    else if k = ascii "seal" ∧ v = ascii "abort" then some (.seal false)
    else none
  | [k, c, v] =>
    if k = ascii "start" ∧ safe c then .start c <$> parseDec v
    else if k = ascii "stop" ∧ safe c then .stop c <$> parseDec v
    else none
  | _ => none

def decodePolicy : Bytes → Option Policy :=
  canonical Policy.encode fun
    | [[m, k, t, b, a]] =>
      if m = magic ∧ k = ascii "policy" ∧ safe t then
        do pure ⟨t, ← parseDec b, ← parseDec a⟩
      else none
    | _ => none

def decodeAttempt : Bytes → Option Attempt :=
  canonical Attempt.encode fun
    | [[m, k, n, d, c]] =>
      if m = magic ∧ k = ascii "attempt" ∧ safe c then
        do pure ⟨← decHex n, ← decHex d, c⟩
      else none
    | _ => none

def decodeBundle : Bytes → Option (List Obs) :=
  canonical encodeBundle fun
    | [m, k] :: ls => if m = magic ∧ k = ascii "bundle" then ls.mapM Obs.parse else none
    | _ => none

/-! ## Tasks -/

def toNat (b : Bytes) : Nat := b.foldl (fun a c => a * 256 + c) 0

/-- Fixture task. The input is `N = p * q` with odd `p` and `q` derived from the nonce. Any reply
`u v` with `u, v > 1` and `u * v = N` is correct. -/
def factor : Task where
  gen n := let k := toNat n; line [encDec ((1001 + 2 * (k % 4500)) * (1001 + 2 * (k / 4500 % 4500)))]
  correct x y :=
    match parseDec x.dropLast, y.getLast?, (y.dropLast.splitOn 32).map parseDec with
    | some N, some 10, [some u, some v] => 1 < u && 1 < v && u * v == N
    | _, _, _ => false

def tasks : List (Bytes × Task) := [(ascii "factor-v1", factor)]

def taskOf (name : Bytes) : Option Task := (tasks.find? (·.1 = name)).map (·.2)

/-- The decision the CLI prints. -/
def verifyBytes (p a b : Bytes) : Verdict × Option Measurement :=
  match decodePolicy p, decodeAttempt a, decodeBundle b with
  | some π, some att, some os =>
    match taskOf π.task with
    | some T => (verdict π (check T π att os), check T π att os)
    | none => (.infrastructureInvalid, none)
  | _, _, _ => (.infrastructureInvalid, none)

/-- What an accepted CLI verdict certifies about the run whose record the signed bundle encodes. -/
theorem verifyBytes_sound {p a b : Bytes} {m : Measurement} {π : Policy} {att : Attempt} {T : Task}
    (hv : verifyBytes p a b = (.accepted, some m)) (hp : decodePolicy p = some π)
    (ha : decodeAttempt a = some att) (hT : taskOf π.task = some T) {w : World}
    (hr : Reachable T w) (hauth : decodeBundle b = some w.obs)
    (hclock : ClockLaw att.clock π.allowance w) :
    ∃ i, ideal T w = some i ∧ i.correct = true ∧ i.charge ≤ π.budget ∧ m.Covers i := by
  simp only [verifyBytes, hp, ha, hauth, hT, Prod.mk.injEq] at hv
  obtain ⟨hv, hm⟩ := hv
  obtain ⟨i, hi, hcov⟩ := accepted_charge_bounds_cost hr hm hclock
  by_cases hpass : m.passes π = true
  · simp only [Measurement.passes, Bool.and_eq_true, decide_eq_true_eq] at hpass
    exact ⟨i, hi, hcov.2.2.1 ▸ hpass.1, Nat.le_trans hcov.2.2.2 hpass.2, hcov⟩
  · simp [verdict, hm, hpass] at hv

/-! ## The worked example

A 2 ms deadline in nanoseconds and a correct reply. Two reachable runs carry the same worker
report, whatever it says: the one observed at 2.3 ms fails and the one observed at 1.9 ms passes. -/

def exampleAttempt : Attempt := ⟨[1, 2, 3], [7], ascii "example-clock"⟩
def examplePolicy : Policy := ⟨ascii "factor-v1", 2000000, 0⟩
def exampleReply : Bytes := ascii "7103 1029\n"

example : factor.gen exampleAttempt.nonce = ascii "7308987\n" := by decide +kernel

theorem worked_example (msg : Bytes) :
    ∃ late onTime, Reachable factor late ∧ Reachable factor onTime ∧
      late.diag = [msg] ∧ onTime.diag = [msg] ∧
      verdict examplePolicy (check factor examplePolicy exampleAttempt late.obs) = .candidateFailed ∧
      verdict examplePolicy (check factor examplePolicy exampleAttempt onTime.obs) = .accepted := by
  obtain ⟨late, hl, hlo, hld, -⟩ := compliant_reachable factor exampleAttempt exampleReply msg 0 2300000
  obtain ⟨onTime, ho, hoo, hod, -⟩ := compliant_reachable factor exampleAttempt exampleReply msg 0 1900000
  exact ⟨late, onTime, hl, ho, hld, hod, by rw [hlo]; decide +kernel, by rw [hoo]; decide +kernel⟩

#print axioms worker_preserves_authority
#print axioms receipt_refines_execution
#print axioms accepted_charge_bounds_cost
#print axioms certified_score_le_ideal
#print axioms allPass_antitone
#print axioms geoPass_antitone
#print axioms honest_receipt_accepted
#print axioms compliant_reachable
#print axioms verifyBytes_sound
#print axioms worked_example

end Receipt

namespace Receipt

def readBytes (f : String) : IO Bytes := return (← IO.FS.readBinFile f).toList.map (·.toNat)

def str (b : Bytes) : String := String.ofList (b.map Char.ofNat)

def verdictName : Verdict → String
  | .accepted => "accepted"
  | .candidateFailed => "candidate_failed"
  | .infrastructureInvalid => "infrastructure_invalid"

end Receipt

open Receipt in
/-- `receipt POLICY ATTEMPT BUNDLE` prints the verdict of `verifyBytes` as one JSON line.
`receipt gen POLICY ATTEMPT` prints the attempt's challenge in hex. -/
def main : List String → IO UInt32
  | ["gen", p, a] => do
    match decodePolicy (← readBytes p), decodeAttempt (← readBytes a) with
    | some π, some att =>
      match taskOf π.task with
      | some T => IO.println (str (encHex (T.gen att.nonce))); return 0
      | none => IO.eprintln "unknown task"; return 1
    | _, _ => IO.eprintln "policy or attempt does not decode"; return 1
  | [p, a, b] => do
    let (p, a, b) := (← readBytes p, ← readBytes a, ← readBytes b)
    let (v, m) := verifyBytes p a b
    let m := match m with
      | some m => s!"\"input\":\"{str (encHex m.input)}\",\"reply\":\"{str (encHex m.reply)}\",\"correct\":{m.correct},\"charge\":{m.charge}"
      | none => "\"input\":null,\"reply\":null,\"correct\":null,\"charge\":null"
    let π := match decodePolicy p with
      | some π => s!"\"task\":\"{str π.task}\",\"budget\":{π.budget},\"allowance\":{π.allowance}"
      | none => "\"task\":null,\"budget\":null,\"allowance\":null"
    let att := match decodeAttempt a with
      | some a => s!"\"nonce\":\"{str (encHex a.nonce)}\",\"artifact\":\"{str (encHex a.artifact)}\",\"clock\":\"{str a.clock}\""
      | none => "\"nonce\":null,\"artifact\":null,\"clock\":null"
    IO.println s!"\{\"verdict\":\"{verdictName v}\",\"bundle_decoded\":{(decodeBundle b).isSome},{π},{att},{m}}"
    return 0
  | _ => do IO.eprintln "usage: receipt POLICY ATTEMPT BUNDLE | receipt gen POLICY ATTEMPT"; return 2
