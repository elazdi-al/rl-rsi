import CertifiedTiming.Runner

/-!
# The Manager's Trial Against an Abstract Platform

`Runner.trial` is the trial procedure of the manager, written once against the interface
`Runner.TrialPlatform`. The binary runs it in `IO` on `Runner.realPlatform`. This file runs the same
definition in a second monad, `Prog`, whose semantics puts every operation on a true-time axis:

* `Exec x w a w'` holds when program `x`, started in world `w`, can return `a` and leave world `w'`.
  Every operation has a call instant and a return instant. Its `Outcome` is arbitrary: the delays, the
  answers of the platform and the bytes of the worker are not constrained.
* **K1, sequential execution**, is a property of the semantics (`Exec.sequential`): operations are
  performed one at a time, each called after the previous one has returned.
* **K2**, a clock reading is taken between the call and the return (`ClockReadsInside`), and **K3**, no
  byte reaches the worker before the send is called (`SendsNotEarly`), are hypotheses on the trace.
  **K4** has no formal content here: a receive returns the status and the bytes of its outcome, which
  are arbitrary, as the worker is.
-/

namespace CertifiedTiming.Refinement
open CertifiedTiming CertifiedTiming.Verifier CertifiedTiming.Runner

/-! ## Trace semantics -/

/-- An operation the manager asks of the platform. Only `send` carries data to the worker. -/
inductive Request
  | startWorker
  | send (data : String)
  | receiveFrame
  | drawNonce
  | readClock
  | receiveReveal
  | stopWorker
  deriving DecidableEq, Repr

/-- What the platform and the worker make of one operation. Each operation reads the fields that
concern it. -/
structure Outcome where
  /-- True time between the return of the previous operation and the call of this one. -/
  gap : Nat := 0
  /-- True time between the call and the return. -/
  duration : Nat := 0
  /-- `send`: whether all bytes left. -/
  ok : Bool := true
  /-- `receiveFrame` and `receiveReveal`: the status. -/
  status : String := ""
  /-- `receiveFrame`: the bytes received. `drawNonce`: the nonce. -/
  text : String := ""
  /-- `readClock`: the reading. -/
  reading : Nat := 0
  /-- `readClock`: the true instant at which the reading is taken. -/
  instant : Nat := 0
  /-- `send`: the true instant at which the first byte reaches the worker. -/
  arrival : Nat := 0
  deriving Repr

/-- One performed operation on the true-time axis. -/
structure Performed where
  call : Nat
  ret : Nat
  request : Request
  outcome : Outcome
  deriving Repr

/-- A program over the platform operations: it returns, or performs an operation and continues with
its outcome. -/
inductive Prog (α : Type)
  | done (a : α)
  | op (request : Request) (next : Outcome → Prog α)

def Prog.bind {α β : Type} : Prog α → (α → Prog β) → Prog β
  | .done a, f => f a
  | .op request next, f => .op request fun o => (next o).bind f

instance : Monad Prog where
  pure := .done
  bind := Prog.bind

/-- No operation raises in this semantics, so the finalizer runs after the body. -/
instance : MonadFinally Prog where
  tryFinally' x h := x.bind fun a => (h (some a)).bind fun b => .done (a, b)

/-- The interface of the trial in the trace semantics. The worker handle carries nothing. -/
def tracePlatform : TrialPlatform Prog Unit where
  startWorker := .op .startWorker fun _ => .done ()
  send _ data _ := .op (.send data) fun o => .done o.ok
  receiveFrame _ _ _ _ := .op .receiveFrame fun o => .done (o.status, o.text)
  drawNonce := .op .drawNonce fun o => .done o.text
  readClock := .op .readClock fun o => .done o.reading
  receiveReveal _ _ _ _ := .op .receiveReveal fun o => .done o.status
  stopWorker := .op .stopWorker fun _ => .done ()

/-- The true instant reached and the operations performed so far. -/
structure World where
  now : Nat
  trace : List Performed

/-- The world after one more operation with outcome `o`. -/
def World.step (w : World) (request : Request) (o : Outcome) : World :=
  ⟨w.now + o.gap + o.duration,
    w.trace ++ [⟨w.now + o.gap, w.now + o.gap + o.duration, request, o⟩]⟩

/-- `Exec x w a w'`: program `x`, started in world `w`, can return `a` in world `w'`. An operation is
called at or after the instant the previous one returned, returns at or after its call, and has an
arbitrary outcome. -/
inductive Exec {α : Type} : Prog α → World → α → World → Prop
  | done (a : α) (w : World) : Exec (.done a) w a w
  | op {request : Request} {next : Outcome → Prog α} {w w' : World} {a : α} (o : Outcome) :
      Exec (next o) (w.step request o) a w' → Exec (.op request next) w a w'

/-- A platform together with a worker: the outcome of every operation as a function of what has
happened so far. -/
abbrev Platform := List Performed → Request → Outcome

/-- Runs a program on one platform. -/
def Prog.run {α : Type} (π : Platform) : Prog α → World → α × World
  | .done a, w => (a, w)
  | .op request next, w => (next (π w.trace request)).run π (w.step request (π w.trace request))

/-- A run on a platform is an execution, so what holds of every execution holds on every platform. -/
theorem Prog.exec_run {α : Type} (π : Platform) (x : Prog α) (w : World) :
    Exec x w (x.run π w).1 (x.run π w).2 := by
  induction x generalizing w with
  | done a => exact .done a w
  | op request next ih => exact .op _ (ih _ _)

/-- **K1, sequential execution.** The operations of a world are ordered on the true-time axis: each
is called at or after the return of every earlier one, returns at or after its own call, and has
returned by now. -/
def World.Sequential (w : World) : Prop :=
  w.trace.Pairwise (fun a b => a.ret ≤ b.call) ∧ ∀ r ∈ w.trace, r.call ≤ r.ret ∧ r.ret ≤ w.now

theorem World.Sequential.step {w : World} (h : w.Sequential) (request : Request) (o : Outcome) :
    (w.step request o).Sequential := by
  obtain ⟨hPair, hEach⟩ := h
  refine ⟨List.pairwise_append.2 ⟨hPair, List.pairwise_singleton _ _, fun a ha b hb => ?_⟩,
    fun r hr => ?_⟩
  · rw [List.mem_singleton] at hb
    subst hb
    exact Nat.le_trans (hEach a ha).2 (Nat.le_add_right _ _)
  · simp only [World.step, List.mem_append, List.mem_singleton] at hr
    rcases hr with hr | rfl
    · exact ⟨(hEach r hr).1, Nat.le_trans (hEach r hr).2 (by simp only [World.step]; omega)⟩
    · simp only [World.step]; omega

/-- **Every execution is sequential (K1).** Whatever the program and whatever the outcomes, an
execution that starts in a sequential world ends in one, and it only appends operations. -/
theorem Exec.sequential {α : Type} {x : Prog α} {w w' : World} {a : α} (h : Exec x w a w')
    (hw : w.Sequential) : w'.Sequential ∧ ∃ performed, w'.trace = w.trace ++ performed := by
  induction h with
  | done a w => exact ⟨hw, [], by simp⟩
  | @op request _ w _ _ o _ ih =>
    obtain ⟨hSeq, performed, hTrace⟩ := ih (hw.step request o)
    exact ⟨hSeq, (w.step request o).trace.drop w.trace.length ++ performed, by simp [hTrace, World.step]⟩

/-- **K2.** Every clock reading of the trace is taken between the call and the return of its read. -/
def ClockReadsInside (trace : List Performed) : Prop :=
  ∀ r ∈ trace, r.request = .readClock → r.call ≤ r.outcome.instant ∧ r.outcome.instant ≤ r.ret

/-- **K3.** No byte of a send reaches the worker before the send is called. -/
def SendsNotEarly (trace : List Performed) : Prop :=
  ∀ r ∈ trace, ∀ data, r.request = .send data → r.call ≤ r.outcome.arrival

/-- **A2(b) on a trace.** Any two clock readings of the trace, in order, satisfy the interval model at
the true instants at which they were taken. -/
def ClockModelOn (c : ClockModel) (trace : List Performed) : Prop :=
  trace.Pairwise fun a b => a.request = .readClock → b.request = .readClock →
    c.Holds a.outcome.instant a.outcome.reading b.outcome.instant b.outcome.reading

#print axioms Prog.exec_run
#print axioms Exec.sequential

end CertifiedTiming.Refinement
