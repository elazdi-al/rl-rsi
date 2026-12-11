/-!
# Single-Case Timed Execution Protocol

Formalizes the interaction between the trusted **Task manager** and the **Isolated worker** for a
single test case (Section 3, Workflow condition 3 of the paper).

* `nextCommand` defines the task manager's fixed protocol:
  `issue -> bind -> ready -> startClock -> disclose -> receive -> stopClock -> seal`.
* `ExecutionState`, `Transition`, and `Reachable` model the ideal world in which an arbitrary
  isolated worker runs between manager steps: it may wait, overwrite the reply channel, and emit
  arbitrary diagnostics (such as self-reported timings), without affecting the manager's log.
* `actualResult` reads the true candidate duration
  `t_cand = τ(complete reply received) - τ(case disclosed)` from the execution state.
* `ClockModel` is the interval clock model (assumption A2): a rate bound `ρ` in parts per million
  and a granularity `g`. A measured difference `Δ̂` of two readings certifies the true duration
  between `L = ⌊(Δ̂ - 2g) / (1 + ρ)⌋` and `U = ⌈(Δ̂ + 2g) / (1 - ρ)⌉`.
* `checkTrial` reads only the manager's recorded events and charges the upper bound `U`.
* `candidate_upper_bound_sound` proves that for any reachable execution satisfying
  `ClockIntervalBounded`, an accepted trial matches the true input, reply, and correctness and
  satisfies `t_cand ≤ U`.
-/

namespace CertifiedTiming

/-- Raw bytes represented as `Nat` values so the Lean kernel can evaluate them directly. -/
abbrev Bytes := List Nat

def ascii (s : String) : Bytes := s.toList.map Char.toNat

/-! ## Task, Policy, and Trial Binding -/

/-- A task derives the test-case input from an issued case identifier and decides correctness.
`isCorrect input reply` judges a candidate's timed reply, which in the deployed protocol is the
commitment to its output. `referenceValid input reply` judges the reference's recorded reply. -/
structure Task where
  generateInput : Bytes → Bytes
  isCorrect : Bytes → Bytes → Bool
  referenceValid : Bytes → Bytes → Bool

/-! ## Clock Model (Assumption A2) -/

/-- Parts per million: the denominator of the clock rate bound. -/
def ppm : Nat := 1000000

/-- Interval clock model. `ratePpm` bounds the relative rate error `ρ` in parts per million and
`granularity` is the granularity `g` of one reading, in clock ticks. -/
structure ClockModel where
  ratePpm : Nat
  granularity : Nat
  deriving DecidableEq, Repr

/-- **Assumption A2** for two readings `r₀`, `r₁` of one clock taken at true instants `t₀`, `t₁`:
`|(r₁ - r₀) - (t₁ - t₀)| ≤ ρ·(t₁ - t₀) + 2g`, with both sides scaled by `ppm` to stay in `Nat`. -/
def ClockModel.Holds (c : ClockModel) (t₀ r₀ t₁ r₁ : Nat) : Prop :=
  ppm * (r₁ - r₀) ≤ (ppm + c.ratePpm) * (t₁ - t₀) + ppm * (2 * c.granularity) ∧
  (ppm - c.ratePpm) * (t₁ - t₀) ≤ ppm * (r₁ - r₀) + ppm * (2 * c.granularity)

/-- Certified upper bound on a true duration from a measured difference of two readings:
`U = ⌈(Δ̂ + 2g) / (1 - ρ)⌉`. Meaningful only when `ratePpm < ppm`, which `checkTrial` enforces. -/
def ClockModel.upperBound (c : ClockModel) (measured : Nat) : Nat :=
  (ppm * (measured + 2 * c.granularity) + (ppm - c.ratePpm - 1)) / (ppm - c.ratePpm)

/-- Certified lower bound on a true duration from a measured difference of two readings:
`L = max(0, ⌊(Δ̂ - 2g) / (1 + ρ)⌋)`. -/
def ClockModel.lowerBound (c : ClockModel) (measured : Nat) : Nat :=
  ppm * (measured - 2 * c.granularity) / (ppm + c.ratePpm)

theorem ClockModel.upperBound_sound {c : ClockModel} {t₀ r₀ t₁ r₁ : Nat}
    (hRate : c.ratePpm < ppm) (h : c.Holds t₀ r₀ t₁ r₁) : t₁ - t₀ ≤ c.upperBound (r₁ - r₀) := by
  have h₂ := h.2
  unfold ClockModel.upperBound
  rw [Nat.le_div_iff_mul_le (by omega), Nat.mul_add, Nat.mul_comm]
  omega

theorem ClockModel.lowerBound_sound {c : ClockModel} {t₀ r₀ t₁ r₁ : Nat}
    (h : c.Holds t₀ r₀ t₁ r₁) : c.lowerBound (r₁ - r₀) ≤ t₁ - t₀ := by
  have h₁ := h.1
  apply Nat.div_le_of_le_mul
  rw [Nat.mul_sub]
  omega

/-- The per-reading error model (each reading within `ε` of its true instant) is the instance
`ρ = 0`, `g = ε` of the interval model. -/
theorem ClockModel.holds_of_reading_errors {ε t₀ r₀ t₁ r₁ : Nat}
    (h₀ : r₀ ≤ t₀ + ε ∧ t₀ ≤ r₀ + ε) (h₁ : r₁ ≤ t₁ + ε ∧ t₁ ≤ r₁ + ε) :
    (ClockModel.mk 0 ε).Holds t₀ r₀ t₁ r₁ := by
  simp only [ClockModel.Holds, ppm]
  omega

/-- With `ρ = 0` the bounds are the per-reading ones: `U = Δ̂ + 2ε` and `L = Δ̂ - 2ε`. -/
theorem ClockModel.bounds_at_zero_rate (ε measured : Nat) :
    (ClockModel.mk 0 ε).upperBound measured = measured + 2 * ε ∧
    (ClockModel.mk 0 ε).lowerBound measured = measured - 2 * ε := by
  simp only [ClockModel.upperBound, ClockModel.lowerBound, ppm]
  omega

/-- Evaluation policy fixed by the task manager. Times are in clock ticks; `clock` is the model
assumed for the candidate clock. -/
structure TimingPolicy where
  taskId : Bytes
  deadline : Nat
  clock : ClockModel
  deriving DecidableEq, Repr

/-- Per-case binding committed after the candidate submission is fixed. -/
structure TrialBinding where
  caseId : Bytes
  candidateArtifact : Bytes
  clockId : Bytes
  deriving DecidableEq, Repr

/-! ## Task Manager Protocol and Ideal Execution -/

/-- Events recorded exclusively by the trusted task manager. `ready`, `disclose`, and `receive`
record completed I/O. `workerFailed` ends a trial when the worker fails I/O; `seal false` aborts
on a platform failure. -/
inductive Event
  | issue (caseId : Bytes)
  | bind (artifact : Bytes)
  | ready
  | startClock (clockId : Bytes) (reading : Nat)
  | disclose (input : Bytes)
  | receive (reply : Bytes)
  | stopClock (clockId : Bytes) (reading : Nat)
  | workerFailed (reason : Bytes)
  | seal (ok : Bool)
  deriving DecidableEq, Repr

/-- The single next command permitted by the task manager state machine. -/
inductive Command
  | issue
  | bind
  | ready
  | startClock
  | disclose (input : Bytes)
  | receive
  | stopClock
  | seal
  | halt
  deriving DecidableEq, Repr

/-- Platform response to a task manager command. -/
inductive PlatformReply
  | value (bytes : Bytes)
  | reading (clockId : Bytes) (ticks : Nat)
  | done
  | reply (bytes : Bytes)
  | failed (reason : Bytes)
  | broken
  deriving DecidableEq, Repr

def maxReplyBytes : Nat := 256

/-- A complete reply frame: at most `maxReplyBytes` bytes, terminated by a newline (`\n`). -/
def isCompleteReply (y : Bytes) : Bool :=
  y.getLast? == some 10 && decide (y.length ≤ maxReplyBytes)

/-- The task manager's deterministic protocol step given the events recorded so far. -/
def nextCommand (T : Task) : List Event → Command
  | [] => .issue
  | [.issue _] => .bind
  | [.issue _, .bind _] => .ready
  | [.issue _, .bind _, .ready] => .startClock
  | [.issue n, .bind _, .ready, .startClock _ _] => .disclose (T.generateInput n)
  | [.issue _, .bind _, .ready, .startClock _ _, .disclose _] => .receive
  | [.issue _, .bind _, .ready, .startClock _ _, .disclose _, .receive _] => .stopClock
  | [.issue _, .bind _, .ready, .startClock _ _, .disclose _, .receive _, .stopClock _ _] => .seal
  | _ => .halt

/-- Advances the manager's event log on a platform reply. Only completed I/O advances the
protocol; worker I/O errors or malformed replies record `workerFailed`; anything else aborts. -/
def recordReply (T : Task) (events : List Event) (r : PlatformReply) : Event :=
  match nextCommand T events, r with
  | .issue, .value n => .issue n
  | .bind, .value artifact => .bind artifact
  | .ready, .done => .ready
  | .startClock, .reading clk ticks => .startClock clk ticks
  | .disclose x, .done => .disclose x
  | .receive, .reply y => if isCompleteReply y then .receive y else .workerFailed (ascii "frame")
  | .stopClock, .reading clk ticks => .stopClock clk ticks
  | .seal, .done => .seal true
  | .ready, .failed reason => .workerFailed reason
  | .disclose _, .failed reason => .workerFailed reason
  | .receive, .failed reason => .workerFailed reason
  | _, _ => .seal false

/-- Runs the protocol state machine over a sequence of platform replies. This is the exact
transition function executed by `timing-verifier drive`. -/
def runProtocol (T : Task) (events : List Event) : List PlatformReply → List Event
  | [] => events
  | r :: rs =>
    if nextCommand T events = .halt then events
    else runProtocol T (events ++ [recordReply T events r]) rs

/-- Ideal execution state for one trial.
* `now` is the true physical time on the trial's clock domain.
* `timedLog` pairs every recorded manager event with the true instant it occurred.
* `disclosed` and `delivered` record the true instants of input disclosure and reply receipt. -/
structure ExecutionState where
  now : Nat
  timedLog : List (Nat × Event) := []
  replyChannel : Bytes := []
  diagnostics : List Bytes := []
  disclosed : Option (Nat × Bytes) := none
  delivered : Option (Nat × Bytes) := none

def ExecutionState.events (s : ExecutionState) : List Event :=
  s.timedLog.map Prod.snd

def ExecutionState.appendEvent (s : ExecutionState) (e : Event) : ExecutionState :=
  { s with timedLog := s.timedLog ++ [(s.now, e)] }

/-- Executes one manager command transition in the ideal world. -/
def ExecutionState.performCommand (T : Task) (s : ExecutionState) (r : PlatformReply) :
    ExecutionState :=
  match recordReply T s.events r with
  | .disclose x => { s.appendEvent (.disclose x) with disclosed := some (s.now, x) }
  | .receive y => { s.appendEvent (.receive y) with delivered := some (s.now, y) }
  | e => s.appendEvent e

/-- Actions available to the untrusted isolated worker. -/
inductive WorkerAction
  | wait (ticks : Nat)
  | writeReply (bytes : Bytes)
  | emitDiagnostic (msg : Bytes)

def ExecutionState.applyWorker (s : ExecutionState) : WorkerAction → ExecutionState
  | .wait d => { s with now := s.now + d }
  | .writeReply b => { s with replyChannel := b }
  | .emitDiagnostic m => { s with diagnostics := s.diagnostics ++ [m] }

/-- One step of the coupled manager + isolated worker system. -/
inductive Transition (T : Task) (s : ExecutionState) : ExecutionState → Prop
  | worker (a : WorkerAction) : Transition T s (s.applyWorker a)
  | manager (r : PlatformReply) :
      nextCommand T s.events ≠ .halt →
      (∀ y, r = .reply y → y = s.replyChannel) →
      Transition T s (s.performCommand T r)

inductive Reachable (T : Task) : ExecutionState → Prop
  | init (t₀ : Nat) : Reachable T { now := t₀ }
  | step {s s' : ExecutionState} : Reachable T s → Transition T s s' → Reachable T s'

/-- Per-reading clock accuracy: every start or stop reading recorded on `clockId` lies within
`ε` ticks of the true instant at which it was taken (`|r - t| ≤ ε`). -/
def ClockErrorBounded (clockId : Bytes) (ε : Nat) (s : ExecutionState) : Prop :=
  ∀ t r, (t, Event.startClock clockId r) ∈ s.timedLog ∨ (t, Event.stopClock clockId r) ∈ s.timedLog →
    r ≤ t + ε ∧ t ≤ r + ε

/-- **Clock assumption A2 on a trial:** every start reading and stop reading recorded on `clockId`
satisfy the interval model `c`. -/
def ClockIntervalBounded (clockId : Bytes) (c : ClockModel) (s : ExecutionState) : Prop :=
  ∀ t₀ r₀ t₁ r₁, (t₀, Event.startClock clockId r₀) ∈ s.timedLog →
    (t₁, Event.stopClock clockId r₁) ∈ s.timedLog → c.Holds t₀ r₀ t₁ r₁

/-- The interval hypothesis generalizes the per-reading one. -/
theorem ClockErrorBounded.interval {clockId : Bytes} {ε : Nat} {s : ExecutionState}
    (h : ClockErrorBounded clockId ε s) : ClockIntervalBounded clockId ⟨0, ε⟩ s :=
  fun t₀ r₀ t₁ r₁ h₀ h₁ => ClockModel.holds_of_reading_errors (h t₀ r₀ (.inl h₀)) (h t₁ r₁ (.inr h₁))

theorem performCommand_timedLog (T : Task) (s : ExecutionState) (r : PlatformReply) :
    (s.performCommand T r).timedLog = s.timedLog ++ [(s.now, recordReply T s.events r)] := by
  unfold ExecutionState.performCommand; split <;> simp_all [ExecutionState.appendEvent]

theorem performCommand_events (T : Task) (s : ExecutionState) (r : PlatformReply) :
    (s.performCommand T r).events = s.events ++ [recordReply T s.events r] := by
  simp [ExecutionState.events, performCommand_timedLog]

/-- The manager records completed I/O or a successful seal only upon matching evidence. -/
theorem recordReply_requires_completion (T : Task) (events : List Event) (r : PlatformReply) :
    (recordReply T events r = .ready → r = .done) ∧
    (∀ x, recordReply T events r = .disclose x → r = .done) ∧
    (∀ y, recordReply T events r = .receive y → r = .reply y ∧ isCompleteReply y = true) ∧
    (recordReply T events r = .seal true → r = .done) := by
  cases hn : nextCommand T events <;> cases r <;>
    simp only [recordReply, hn] <;> (try split) <;> simp_all

/-- Every event log produced by `runProtocol` is realized by a reachable execution. -/
theorem runProtocol_reachable_from (T : Task) :
    ∀ (rs : List PlatformReply) (s : ExecutionState),
      Reachable T s → ∃ s', Reachable T s' ∧ s'.events = runProtocol T s.events rs
  | [], s, h => ⟨s, h, rfl⟩
  | r :: rs, s, h => by
    simp only [runProtocol]
    split
    · exact ⟨s, h, rfl⟩
    · rename_i hn
      obtain ⟨s₁, h₁, ho₁, hc₁⟩ : ∃ s₁, Reachable T s₁ ∧ s₁.events = s.events ∧
          ∀ y, r = .reply y → y = s₁.replyChannel := by
        cases r with
        | reply y =>
          exact ⟨s.applyWorker (.writeReply y), h.step (.worker _), rfl,
            fun _ hy => by cases hy; rfl⟩
        | _ => exact ⟨s, h, rfl, fun _ hy => by cases hy⟩
      obtain ⟨s', h', ho⟩ :=
        runProtocol_reachable_from T rs _ (h₁.step (.manager r (ho₁ ▸ hn) hc₁))
      exact ⟨s', h', by rw [ho, performCommand_events, ho₁]⟩

theorem runProtocol_reachable (T : Task) (t₀ : Nat) (rs : List PlatformReply) :
    ∃ s, Reachable T s ∧ s.events = runProtocol T [] rs :=
  runProtocol_reachable_from T rs _ (.init t₀)

/-! ## Single-Trial Checker and Candidate Upper Bound (`U_i`) -/

/-- Outcome of one candidate case: disclosed input, delivered reply, correctness, and duration.
For a checked trial, `duration` is the certified upper bound `U_i = ⌈(r₁ - r₀ + 2g) / (1 - ρ)⌉`.
For an ideal execution, `duration` is the actual duration `t_cand(i) = τ(reply) - τ(disclose)`. -/
structure CandidateResult where
  input : Bytes
  reply : Bytes
  correct : Bool
  duration : Nat
  deriving DecidableEq, Repr

/-- Checks a single trial's recorded events against its policy and binding.
Returns the certified upper bound `U_i = ⌈(r₁ - r₀ + 2g) / (1 - ρ)⌉`, rejecting reversed readings
before subtraction and a rate bound of 100% or more. -/
def checkTrial (T : Task) (π : TimingPolicy) (b : TrialBinding) :
    List Event → Option CandidateResult
  | [.issue n, .bind artifact, .ready, .startClock clk₀ r₀, .disclose x,
      .receive y, .stopClock clk₁ r₁, .seal true] =>
    if n = b.caseId ∧ artifact = b.candidateArtifact ∧ clk₀ = b.clockId ∧ clk₁ = b.clockId ∧
        x = T.generateInput n ∧ r₀ ≤ r₁ ∧ isCompleteReply y ∧ π.clock.ratePpm < ppm then
      some ⟨x, y, T.isCorrect x y, π.clock.upperBound (r₁ - r₀)⟩
    else none
  | _ => none

/-- True candidate outcome read directly from the ideal execution's disclosure and delivery
instants (`t_cand = t_delivered - t_disclosed`). -/
def actualResult (T : Task) (s : ExecutionState) : Option CandidateResult :=
  match s.disclosed, s.delivered with
  | some (tDisclosed, x), some (tDelivered, y) =>
    some ⟨x, y, T.isCorrect x y, tDelivered - tDisclosed⟩
  | _, _ => none

/-- `certified.UpperBounds actual` means they agree on input, reply, and correctness, and the
certified candidate time upper-bounds the actual duration: `t_cand ≤ U`. -/
def CandidateResult.UpperBounds (certified actual : CandidateResult) : Prop :=
  certified.input = actual.input ∧
  certified.reply = actual.reply ∧
  certified.correct = actual.correct ∧
  actual.duration ≤ certified.duration

/-! ## Execution Invariants -/

structure StateInv (s : ExecutionState) : Prop where
  timestampsMonotone : (s.timedLog.map Prod.fst).Pairwise (· ≤ ·)
  timestampsInPast : ∀ p ∈ s.timedLog, p.1 ≤ s.now
  disclosedMatches : ∀ t x, (t, Event.disclose x) ∈ s.timedLog → s.disclosed = some (t, x)
  deliveredMatches : ∀ t y, (t, Event.receive y) ∈ s.timedLog → s.delivered = some (t, y)

private theorem nextCommand_disclose {T : Task} {es : List Event} {x : Bytes}
    (h : nextCommand T es = .disclose x) :
    ∃ n d c t, es = [.issue n, .bind d, .ready, .startClock c t] := by
  unfold nextCommand at h; split at h <;> simp_all

private theorem nextCommand_receive {T : Task} {es : List Event}
    (h : nextCommand T es = .receive) :
    ∃ n d c t x, es = [.issue n, .bind d, .ready, .startClock c t, .disclose x] := by
  unfold nextCommand at h; split at h <;> simp_all

private theorem recordReply_disclose {T : Task} {es : List Event} {r : PlatformReply} {x : Bytes}
    (h : recordReply T es r = .disclose x) :
    ∃ n d c t, es = [.issue n, .bind d, .ready, .startClock c t] := by
  cases hn : nextCommand T es <;> cases r <;> simp only [recordReply, hn, reduceCtorEq] at h
  all_goals first | exact nextCommand_disclose hn | (split at h <;> cases h)

private theorem recordReply_receive {T : Task} {es : List Event} {r : PlatformReply} {y : Bytes}
    (h : recordReply T es r = .receive y) :
    ∃ n d c t x, es = [.issue n, .bind d, .ready, .startClock c t, .disclose x] := by
  cases hn : nextCommand T es <;> cases r <;> simp only [recordReply, hn, reduceCtorEq] at h
  split at h
  · exact nextCommand_receive hn
  · cases h

private theorem mem_events {s : ExecutionState} {t : Nat} {e : Event}
    (h : (t, e) ∈ s.timedLog) : e ∈ s.events :=
  List.mem_map.2 ⟨_, h, rfl⟩

private theorem appendEvent_times {s : ExecutionState} (hs : StateInv s) (e : Event) :
    ((s.appendEvent e).timedLog.map Prod.fst).Pairwise (· ≤ ·) ∧
    ∀ p ∈ (s.appendEvent e).timedLog, p.1 ≤ s.now := by
  simp only [ExecutionState.appendEvent, List.map_append, List.map_cons, List.map_nil,
    List.pairwise_append, List.pairwise_singleton, List.mem_singleton, true_and, List.mem_append]
  refine ⟨⟨hs.timestampsMonotone, fun a ha b hb => ?_⟩, fun p hp => ?_⟩
  · obtain ⟨p, hp, rfl⟩ := List.mem_map.1 ha
    exact hb ▸ hs.timestampsInPast p hp
  · rcases hp with hp | rfl
    · exact hs.timestampsInPast p hp
    · exact Nat.le_refl _

private theorem stateInv_appendEvent {s : ExecutionState} (hs : StateInv s) (e : Event)
    (hd : ∀ x, e ≠ .disclose x) (hr : ∀ y, e ≠ .receive y) : StateInv (s.appendEvent e) where
  timestampsMonotone := (appendEvent_times hs e).1
  timestampsInPast := (appendEvent_times hs e).2
  disclosedMatches t x h := by
    simp only [ExecutionState.appendEvent, List.mem_append, List.mem_singleton, Prod.mk.injEq] at h
    rcases h with h | ⟨-, h⟩
    · exact hs.disclosedMatches t x h
    · exact absurd h.symm (hd x)
  deliveredMatches t y h := by
    simp only [ExecutionState.appendEvent, List.mem_append, List.mem_singleton, Prod.mk.injEq] at h
    rcases h with h | ⟨-, h⟩
    · exact hs.deliveredMatches t y h
    · exact absurd h.symm (hr y)

private theorem stateInv_performCommand {T : Task} {s : ExecutionState} (hs : StateInv s)
    (r : PlatformReply) : StateInv (s.performCommand T r) := by
  unfold ExecutionState.performCommand
  split
  · rename_i x hx
    obtain ⟨n, d, c, t, hos⟩ := recordReply_disclose hx
    refine ⟨(appendEvent_times hs _).1, (appendEvent_times hs _).2,
      fun t x' h => ?_, fun t y h => ?_⟩
    · simp only [ExecutionState.appendEvent, List.mem_append, List.mem_singleton,
        Prod.mk.injEq] at h
      rcases h with h | ⟨rfl, h⟩
      · have := mem_events h; simp [hos] at this
      · cases h; rfl
    · simp only [ExecutionState.appendEvent, List.mem_append, List.mem_singleton,
        Prod.mk.injEq] at h
      rcases h with h | ⟨-, h⟩
      · exact hs.deliveredMatches t y h
      · cases h
  · rename_i y hy
    obtain ⟨n, d, c, t, x, hos⟩ := recordReply_receive hy
    refine ⟨(appendEvent_times hs _).1, (appendEvent_times hs _).2,
      fun t x' h => ?_, fun t y' h => ?_⟩
    · simp only [ExecutionState.appendEvent, List.mem_append, List.mem_singleton,
        Prod.mk.injEq] at h
      rcases h with h | ⟨-, h⟩
      · exact hs.disclosedMatches t x' h
      · cases h
    · simp only [ExecutionState.appendEvent, List.mem_append, List.mem_singleton,
        Prod.mk.injEq] at h
      rcases h with h | ⟨rfl, h⟩
      · have := mem_events h; simp [hos] at this
      · cases h; rfl
  · rename_i hd hr
    exact stateInv_appendEvent hs _ (fun x h => hd x h) (fun y h => hr y h)

theorem reachable_inv {T : Task} {s : ExecutionState} (h : Reachable T s) : StateInv s := by
  induction h with
  | init t₀ => exact ⟨by simp, by simp, by simp, by simp⟩
  | step _ hs ih =>
    cases hs with
    | worker a =>
      cases a <;>
        exact ⟨ih.timestampsMonotone,
          fun p hp => by simp [ExecutionState.applyWorker]; have := ih.timestampsInPast p hp; omega,
          ih.disclosedMatches, ih.deliveredMatches⟩
    | manager r => exact stateInv_performCommand ih r

/-! ## Single-Trial Soundness (`U_i ≥ t_cand(i)`) -/

/-- No isolated worker action can alter the task manager's event log or the true disclosure and
delivery instants. -/
theorem workerAction_preserves_manager_record (s : ExecutionState) (a : WorkerAction) :
    (s.applyWorker a).timedLog = s.timedLog ∧
    (s.applyWorker a).disclosed = s.disclosed ∧
    (s.applyWorker a).delivered = s.delivered := by
  cases a <;> exact ⟨rfl, rfl, rfl⟩

/-- An accepted trial pins down the execution: the start reading precedes input disclosure and
the stop reading follows delivery of the complete reply. -/
theorem accepted_trial_matches_execution {T : Task} {π : TimingPolicy} {b : TrialBinding}
    {s : ExecutionState} {res : CandidateResult}
    (hr : Reachable T s) (hc : checkTrial T π b s.events = some res) :
    ∃ t₀ t₁ t₂ t₃ t₄ t₅ t₆ t₇ r₀ r₁,
      s.timedLog = [(t₀, .issue b.caseId), (t₁, .bind b.candidateArtifact), (t₂, .ready),
        (t₃, .startClock b.clockId r₀), (t₄, .disclose res.input), (t₅, .receive res.reply),
        (t₆, .stopClock b.clockId r₁), (t₇, .seal true)] ∧
      s.disclosed = some (t₄, res.input) ∧ s.delivered = some (t₅, res.reply) ∧
      isCompleteReply res.reply = true ∧
      t₃ ≤ t₄ ∧ t₅ ≤ t₆ ∧ res.input = T.generateInput b.caseId ∧
      res.correct = T.isCorrect res.input res.reply ∧
      r₀ ≤ r₁ ∧ res.duration = π.clock.upperBound (r₁ - r₀) ∧ π.clock.ratePpm < ppm := by
  have hi := reachable_inv hr
  unfold ExecutionState.events at hc
  match hl : s.timedLog, hc with
  | [(t₀, .issue n), (t₁, .bind d), (t₂, .ready), (t₃, .startClock c r₀), (t₄, .disclose x),
      (t₅, .receive y), (t₆, .stopClock c' r₁), (t₇, .seal true)], hc =>
    simp only [List.map_cons, List.map_nil, checkTrial] at hc
    split at hc
    · rename_i h
      obtain ⟨rfl, rfl, rfl, rfl, rfl, h, hf, hrate⟩ := h
      cases hc
      have hs := hi.timestampsMonotone
      simp only [hl, List.map_cons, List.map_nil, List.pairwise_cons, List.mem_cons,
        List.not_mem_nil, or_false, forall_eq_or_imp, forall_eq] at hs
      exact ⟨t₀, t₁, t₂, t₃, t₄, t₅, t₆, t₇, r₀, r₁, rfl,
        hi.disclosedMatches t₄ _ (by simp [hl]), hi.deliveredMatches t₅ _ (by simp [hl]),
        hf, hs.2.2.2.1.1, hs.2.2.2.2.2.1.1, rfl, rfl, h, rfl, hrate⟩
    · cases hc

/-- **Candidate upper bound (Paper Section 3, Theorem):**
For an accepted trial under the interval clock model (`ClockIntervalBounded`), the certified
duration `U_i = ⌈(r₁ - r₀ + 2g) / (1 - ρ)⌉` upper-bounds the actual duration
`t_cand(i) = t_delivered - t_disclosed`, with identical input, reply, and correctness. -/
theorem candidate_upper_bound_sound {T : Task} {π : TimingPolicy} {b : TrialBinding}
    {s : ExecutionState} {certified : CandidateResult}
    (hr : Reachable T s) (hc : checkTrial T π b s.events = some certified)
    (hclock : ClockIntervalBounded b.clockId π.clock s) :
    ∃ actual, actualResult T s = some actual ∧ certified.UpperBounds actual := by
  obtain ⟨t₀, t₁, t₂, t₃, t₄, t₅, t₆, t₇, r₀, r₁, hl, hd, hv, -, h34, h56, -, hcor, -, hdur, hrate⟩ :=
    accepted_trial_matches_execution hr hc
  have hU := ClockModel.upperBound_sound hrate (hclock t₃ r₀ t₆ r₁ (by simp [hl]) (by simp [hl]))
  refine ⟨⟨certified.input, certified.reply, T.isCorrect certified.input certified.reply, t₅ - t₄⟩,
    by simp [actualResult, hd, hv], rfl, rfl, hcor, ?_⟩
  simp only [hdur]
  omega

/-! ## Multi-Trial Checking (`Pointwise`, `checkAllTrials`) -/

/-- `Pointwise R xs ys` holds when `xs` and `ys` have equal length and `R` holds element by
element. -/
inductive Pointwise {α β : Type} (R : α → β → Prop) : List α → List β → Prop
  | nil : Pointwise R [] []
  | cons {a b as bs} : R a b → Pointwise R as bs → Pointwise R (a :: as) (b :: bs)

def checkEachTrial (T : Task) (π : TimingPolicy) :
    List TrialBinding → List (List Event) → Option (List CandidateResult)
  | [], [] => some []
  | b :: bs, es :: ess => do
    let r ← checkTrial T π b es
    let rs ← checkEachTrial T π bs ess
    pure (r :: rs)
  | _, _ => none

/-- Checks every case of an evaluation: case identifiers must be distinct and each case must appear
exactly once in order. -/
def checkAllTrials (T : Task) (π : TimingPolicy) (bs : List TrialBinding) (ess : List (List Event)) :
    Option (List CandidateResult) :=
  if (bs.map (·.caseId)).Nodup then checkEachTrial T π bs ess else none

theorem checkEachTrial_upper_bounds {T : Task} {π : TimingPolicy} :
    ∀ {bs : List TrialBinding} {ss : List ExecutionState} {certified : List CandidateResult},
      (∀ s ∈ ss, Reachable T s) →
      checkEachTrial T π bs (ss.map ExecutionState.events) = some certified →
      Pointwise (fun b s => ClockIntervalBounded b.clockId π.clock s) bs ss →
      ∃ actuals, ss.mapM (actualResult T) = some actuals ∧
        Pointwise CandidateResult.UpperBounds certified actuals
  | [], [], certified, _, hc, _ => by cases hc; exact ⟨[], rfl, .nil⟩
  | b :: bs, s :: ss, certified, hr, hc, .cons hcl hcls => by
    simp only [List.map_cons, checkEachTrial, Option.bind_eq_bind, Option.bind_eq_some_iff,
      Option.pure_def, Option.some.injEq] at hc
    obtain ⟨r, hr1, rs', hrs, rfl⟩ := hc
    obtain ⟨a, ha, hcov⟩ := candidate_upper_bound_sound (hr s (by simp)) hr1 hcl
    obtain ⟨as, has, hcovs⟩ :=
      checkEachTrial_upper_bounds (fun s h => hr s (by simp [h])) hrs hcls
    exact ⟨a :: as, by simp [List.mapM_cons, ha, has], .cons hcov hcovs⟩

/-! ## Completeness: Honest Runs Exist -/

local macro "step_ok" : tactic =>
  `(tactic| simp [ExecutionState.performCommand, recordReply, nextCommand,
    ExecutionState.appendEvent, ExecutionState.events, ExecutionState.applyWorker, *])

/-- Event log of a compliant candidate trial. -/
def compliantEvents (T : Task) (b : TrialBinding) (y : Bytes) (r₀ r₁ : Nat) : List Event :=
  [.issue b.caseId, .bind b.candidateArtifact, .ready, .startClock b.clockId r₀,
    .disclose (T.generateInput b.caseId), .receive y, .stopClock b.clockId r₁, .seal true]

/-- Honest runs exist: a worker emitting arbitrary diagnostics and answering in `d` ticks
produces a reachable state with zero clock error and actual duration `d`. -/
theorem compliant_trial_reachable (T : Task) (b : TrialBinding) (y diag : Bytes) (t₀ d : Nat)
    (hy : isCompleteReply y = true) :
    ∃ s, Reachable T s ∧ s.events = compliantEvents T b y t₀ (t₀ + d) ∧
      s.diagnostics = [diag] ∧ ClockErrorBounded b.clockId 0 s ∧
      actualResult T s = some ⟨T.generateInput b.caseId, y, T.isCorrect (T.generateInput b.caseId) y, d⟩ := by
  have h₁ := (Reachable.init (T := T) t₀).step (.manager (.value b.caseId) (by step_ok) (by simp))
  have h₂ := h₁.step (.manager (.value b.candidateArtifact) (by step_ok) (by simp))
  have h₃ := h₂.step (.manager .done (by step_ok) (by simp))
  have h₄ := h₃.step (.manager (.reading b.clockId t₀) (by step_ok) (by simp))
  have h₅ := (((h₄.step (.manager .done (by step_ok) (by simp))).step
    (.worker (.emitDiagnostic diag))).step (.worker (.writeReply y))).step (.worker (.wait d))
  have h₆ := h₅.step (.manager (.reply y) (by step_ok) (by step_ok))
  have h₇ := h₆.step (.manager (.reading b.clockId (t₀ + d)) (by step_ok) (by simp))
  have h := h₇.step (.manager .done (by step_ok) (by simp))
  refine ⟨_, h, ?_, ?_, fun t' r hm => ?_, ?_⟩
  · simp [ExecutionState.performCommand, recordReply, nextCommand, ExecutionState.appendEvent,
      ExecutionState.events, ExecutionState.applyWorker, hy, compliantEvents]
  · step_ok
  · simp [ExecutionState.performCommand, recordReply, nextCommand, ExecutionState.appendEvent,
      ExecutionState.events, ExecutionState.applyWorker, hy] at hm
    omega
  · simp [ExecutionState.performCommand, recordReply, nextCommand, ExecutionState.appendEvent,
      ExecutionState.events, ExecutionState.applyWorker, hy, actualResult]

/-! ## Line-Protocol Codec and Live Controller (`timing-verifier drive`) -/

def line (words : List Bytes) : Bytes :=
  List.intercalate [32] words ++ [10]

def hexDigit (v : Nat) : Nat :=
  if v < 10 then 48 + v else 87 + v

def encodeHex : Bytes → Bytes
  | [] => []
  | b :: bs => hexDigit (b / 16) :: hexDigit (b % 16) :: encodeHex bs

def hexValue (c : Nat) : Option Nat :=
  if 48 ≤ c ∧ c < 58 then some (c - 48)
  else if 97 ≤ c ∧ c < 103 then some (c - 87)
  else none

def decodeHex : Bytes → Option Bytes
  | [] => some []
  | [_] => none
  | hi :: lo :: rest => do
    pure (((← hexValue hi) * 16 + (← hexValue lo)) :: (← decodeHex rest))

def parseDecimal (b : Bytes) : Option Nat :=
  if b.isEmpty then none
  else b.foldl (fun acc c =>
    acc.bind fun v => if 48 ≤ c ∧ c < 58 then some (v * 10 + (c - 48)) else none) (some 0)

/-- Safe ASCII identifiers: letters, digits, `.`, `_`, `:`, and `-`. -/
def isSafeToken (b : Bytes) : Bool :=
  !b.isEmpty && b.all fun c =>
    (48 ≤ c && c ≤ 57) || (65 ≤ c && c ≤ 90) || (97 ≤ c && c ≤ 122) ||
      c == 45 || c == 46 || c == 58 || c == 95

def Command.encode : Command → Bytes
  | .issue => line [ascii "issue"]
  | .bind => line [ascii "bind"]
  | .ready => line [ascii "ready"]
  | .startClock => line [ascii "start"]
  | .disclose x => line [ascii "disclose", encodeHex x]
  | .receive => line [ascii "receive"]
  | .stopClock => line [ascii "stop"]
  | .seal => line [ascii "seal"]
  | .halt => line [ascii "halt"]

/-- Parses one platform response line. Any malformed line yields `broken`, which aborts the trial. -/
def PlatformReply.parse : List Bytes → PlatformReply
  | [k] => if k = ascii "done" then .done else .broken
  | [k, v] =>
    if k = ascii "value" then ((decodeHex v).map .value).getD .broken
    else if k = ascii "reply" then ((decodeHex v).map .reply).getD .broken
    else if k = ascii "failed" ∧ isSafeToken v then .failed v
    else .broken
  | [k, c, t] =>
    if k = ascii "reading" ∧ isSafeToken c then
      ((parseDecimal t).map (.reading c)).getD .broken
    else .broken
  | _ => .broken

def bytesToString (b : Bytes) : String :=
  String.ofList (b.map Char.ofNat)

/-- Platform reply transcript collected by the live controller loop. -/
structure ProtocolTranscript where
  replies : List PlatformReply

def ProtocolTranscript.events (tr : ProtocolTranscript) (T : Task) : List Event :=
  runProtocol T [] tr.replies

theorem live_transcript_reachable (tr : ProtocolTranscript) (T : Task) (t₀ : Nat) :
    ∃ s, Reachable T s ∧ s.events = tr.events T :=
  runProtocol_reachable T t₀ tr.replies

/-- Runs the formally verified task-manager state machine over stdin/stdout for one case. -/
def driveProtocolIO (T : Task) : IO ProtocolTranscript := do
  let mut replies := []
  -- A complete trial has eight protocol steps; any failure halts earlier.
  for _ in [:8] do
    let cmd := nextCommand T (runProtocol T [] replies)
    if cmd == .halt then break
    let out ← IO.getStdout
    out.putStr (bytesToString cmd.encode)
    out.flush
    let raw := ascii (← (← IO.getStdin).getLine)
    let stripped := if raw.getLast? = some 10 then raw.dropLast else raw
    replies := replies ++ [PlatformReply.parse (stripped.splitOn 32)]
  return ⟨replies⟩

#print axioms ClockModel.upperBound_sound
#print axioms ClockModel.lowerBound_sound
#print axioms ClockModel.holds_of_reading_errors
#print axioms ClockModel.bounds_at_zero_rate
#print axioms ClockErrorBounded.interval
#print axioms recordReply_requires_completion
#print axioms runProtocol_reachable
#print axioms workerAction_preserves_manager_record
#print axioms accepted_trial_matches_execution
#print axioms candidate_upper_bound_sound
#print axioms compliant_trial_reachable
#print axioms live_transcript_reachable

end CertifiedTiming
