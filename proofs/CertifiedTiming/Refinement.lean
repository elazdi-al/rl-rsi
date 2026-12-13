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

/-! ## The trial in the trace semantics -/

section model
variable (T : Task)

private theorem next0 : nextCommand T (runProtocol T [] []) = .issue := rfl
private theorem next1 (n : Bytes) : nextCommand T (runProtocol T [] [.value n]) = .bind := by
  simp [runProtocol, nextCommand, recordReply]
private theorem next2 (n a : Bytes) : nextCommand T (runProtocol T [] [.value n, .value a]) = .ready := by
  simp [runProtocol, nextCommand, recordReply]
private theorem next3 (n a : Bytes) :
    nextCommand T (runProtocol T [] [.value n, .value a, .done]) = .startClock := by
  simp [runProtocol, nextCommand, recordReply]
private theorem next3f (n a r : Bytes) :
    nextCommand T (runProtocol T [] [.value n, .value a, .failed r]) = .halt := by
  simp [runProtocol, nextCommand, recordReply]
private theorem next4 (n a c : Bytes) (t : Nat) :
    nextCommand T (runProtocol T [] [.value n, .value a, .done, .reading c t]) =
      .disclose (T.generateInput n) := by
  simp [runProtocol, nextCommand, recordReply]
private theorem next5 (n a c : Bytes) (t : Nat) :
    nextCommand T (runProtocol T [] [.value n, .value a, .done, .reading c t, .done]) = .receive := by
  simp [runProtocol, nextCommand, recordReply]
private theorem next5f (n a c r : Bytes) (t : Nat) :
    nextCommand T (runProtocol T [] [.value n, .value a, .done, .reading c t, .failed r]) = .halt := by
  simp [runProtocol, nextCommand, recordReply]
private theorem next6 (n a c y : Bytes) (t : Nat) :
    nextCommand T (runProtocol T [] [.value n, .value a, .done, .reading c t, .done, .reply y]) =
      if isCompleteReply y then .stopClock else .halt := by
  by_cases h : isCompleteReply y <;> simp [runProtocol, nextCommand, recordReply, h]
private theorem next6f (n a c r : Bytes) (t : Nat) :
    nextCommand T (runProtocol T [] [.value n, .value a, .done, .reading c t, .done, .failed r]) =
      .halt := by
  simp [runProtocol, nextCommand, recordReply]
private theorem next7 (n a c y c' : Bytes) (t t' : Nat) (h : isCompleteReply y = true) :
    nextCommand T (runProtocol T []
      [.value n, .value a, .done, .reading c t, .done, .reply y, .reading c' t']) = .seal := by
  simp [runProtocol, nextCommand, recordReply, h]
private theorem next8 (n a c y c' : Bytes) (t t' : Nat) (h : isCompleteReply y = true) :
    nextCommand T (runProtocol T []
      [.value n, .value a, .done, .reading c t, .done, .reply y, .reading c' t', .done]) = .halt := by
  simp [runProtocol, nextCommand, recordReply, h]

end model

section prog
variable {α β : Type}

private theorem Prog.pure_eq (a : α) : (pure a : Prog α) = .done a := rfl
private theorem Prog.done_bind (a : α) (f : α → Prog β) : (Prog.done a >>= f) = f a := rfl
private theorem Prog.op_bind (q : Request) (k : Outcome → Prog α) (f : α → Prog β) :
    (Prog.op q k >>= f) = .op q fun o => k o >>= f := rfl
private theorem Prog.map_done (f : α → β) (a : α) : f <$> Prog.done a = .done (f a) := rfl
private theorem Prog.map_op (f : α → β) (q : Request) (k : Outcome → Prog α) :
    f <$> Prog.op q k = .op q fun o => f <$> k o := rfl
private theorem Prog.tryFinally_eq (x : Prog α) (f : Prog Unit) :
    tryFinally x f = Prod.fst <$> (x >>= fun a => f >>= fun b => Prog.done (a, b)) := rfl
private theorem Prog.ite_bind (c : Prop) [Decidable c] (x y : Prog α) (f : α → Prog β) :
    ((if c then x else y) >>= f) = if c then x >>= f else y >>= f := by split <;> rfl
private theorem Prog.map_ite (c : Prop) [Decidable c] (x y : Prog α) (f : α → β) :
    (f <$> (if c then x else y)) = if c then f <$> x else f <$> y := by split <;> rfl

theorem Exec.done_iff {a b : α} {w w' : World} : Exec (.done a) w b w' ↔ b = a ∧ w' = w :=
  ⟨fun h => by cases h; exact ⟨rfl, rfl⟩, by rintro ⟨rfl, rfl⟩; exact .done _ _⟩

theorem Exec.op_iff {q : Request} {k : Outcome → Prog α} {a : α} {w w' : World} :
    Exec (.op q k) w a w' ↔ ∃ o, Exec (k o) (w.step q o) a w' :=
  ⟨fun h => by cases h with | op o h => exact ⟨o, h⟩, fun ⟨o, h⟩ => .op o h⟩

end prog

private theorem trialSteps_succ {m : Type → Type} {ω : Type} [Monad m] (P : TrialPlatform m ω)
    (plan : EvaluationPlan) (init : String) (tc : TestCase) (payload : String) (fuel : Nat)
    (s : TrialState ω) :
    trialSteps P plan init tc payload (fuel + 1) s =
      if nextCommand (plan.toTask []) (runProtocol (plan.toTask []) [] s.replies) == .halt then pure s
      else trialStep P plan init tc payload s
          (nextCommand (plan.toTask []) (runProtocol (plan.toTask []) [] s.replies)) >>= fun x =>
        trialSteps P plan init tc payload fuel { x.1 with replies := x.1.replies ++ [x.2] } := by
  rw [trialSteps]

private theorem trialSteps_zero {m : Type → Type} {ω : Type} [Monad m] (P : TrialPlatform m ω)
    (plan : EvaluationPlan) (init : String) (tc : TestCase) (payload : String) (s : TrialState ω) :
    trialSteps P plan init tc payload 0 s = pure s := by
  rw [trialSteps]

/-- The verdict record a trial returns: the checker's fields are still unset. -/
def pendingVerdict (nonce commitment reveal : String) : Verdict :=
  { nonce, commitment, reveal, accept := false, referenceAccept := false, input := "", reference := "" }

/-- The first line of a commitment frame, which is the commitment when it is a digest. -/
def frameLine (frame : String) : String := (frame.splitOn "\n").headD ""

/-- **Every way a trial can go**: the answers it records, the verdict record it returns and the
operations it performs, in order. `w` starts the worker, `i` sends the init line, `f` receives the
ready frame, `n` draws the nonce, `c₀` is the start reading, `d` the disclosing send, `v` the
commitment receive, `c₁` the stop reading, `e` the reveal and `z` stops the worker. -/
inductive TrialShape (plan : EvaluationPlan) (init : String) (tc : TestCase) (payload : String) :
    List PlatformReply → Verdict → List Performed → Prop
  | noReady (w i f z : Performed) :
      [w, i, f, z].map (·.request) = [.startWorker, .send (init ++ "\n"), .receiveFrame, .stopWorker] →
      (f.outcome.status == "frame" && f.outcome.text == "ready\n") = false →
      TrialShape plan init tc payload
        [.value (ascii tc.input), .value (ascii plan.candidateArtifact),
          .failed (ascii ("ready-" ++ f.outcome.status))]
        (pendingVerdict "" "" "no-commitment") [w, i, f, z]
  | noDisclosure (w i f n c₀ d z : Performed) :
      [w, i, f, n, c₀, d, z].map (·.request) = [.startWorker, .send (init ++ "\n"), .receiveFrame,
        .drawNonce, .readClock, .send (n.outcome.text ++ " " ++ payload ++ "\n"), .stopWorker] →
      d.outcome.ok = false →
      TrialShape plan init tc payload
        [.value (ascii tc.input), .value (ascii plan.candidateArtifact), .done,
          .reading (ascii plan.candidateClock) c₀.outcome.reading, .failed (ascii "input")]
        (pendingVerdict n.outcome.text "" "no-commitment") [w, i, f, n, c₀, d, z]
  | noCommitment (w i f n c₀ d v z : Performed) :
      [w, i, f, n, c₀, d, v, z].map (·.request) = [.startWorker, .send (init ++ "\n"), .receiveFrame,
        .drawNonce, .readClock, .send (n.outcome.text ++ " " ++ payload ++ "\n"), .receiveFrame,
        .stopWorker] →
      v.outcome.status ≠ "frame" →
      TrialShape plan init tc payload
        [.value (ascii tc.input), .value (ascii plan.candidateArtifact), .done,
          .reading (ascii plan.candidateClock) c₀.outcome.reading, .done,
          .failed (ascii ("reply-" ++ v.outcome.status))]
        (pendingVerdict n.outcome.text "" "no-commitment") [w, i, f, n, c₀, d, v, z]
  | badFrame (w i f n c₀ d v z : Performed) :
      [w, i, f, n, c₀, d, v, z].map (·.request) = [.startWorker, .send (init ++ "\n"), .receiveFrame,
        .drawNonce, .readClock, .send (n.outcome.text ++ " " ++ payload ++ "\n"), .receiveFrame,
        .stopWorker] →
      isCompleteReply (ascii v.outcome.text) = false →
      TrialShape plan init tc payload
        [.value (ascii tc.input), .value (ascii plan.candidateArtifact), .done,
          .reading (ascii plan.candidateClock) c₀.outcome.reading, .done, .reply (ascii v.outcome.text)]
        (pendingVerdict n.outcome.text
          (if isDigest (frameLine v.outcome.text) then frameLine v.outcome.text else "") "no-commitment")
        [w, i, f, n, c₀, d, v, z]
  | complete (w i f n c₀ d v c₁ : Performed) (rest : List Performed) (commitment reveal : String) :
      [w, i, f, n, c₀, d, v, c₁].map (·.request) = [.startWorker, .send (init ++ "\n"), .receiveFrame,
        .drawNonce, .readClock, .send (n.outcome.text ++ " " ++ payload ++ "\n"), .receiveFrame,
        .readClock] →
      isCompleteReply (ascii v.outcome.text) = true →
      ((isDigest (frameLine v.outcome.text) = false ∧ commitment = "" ∧ reveal = "no-commitment" ∧
          ∃ z : Performed, z.request = .stopWorker ∧ rest = [z]) ∨
        (isDigest (frameLine v.outcome.text) = true ∧ commitment = frameLine v.outcome.text ∧
          ∃ e z : Performed, e.request = .receiveReveal ∧ z.request = .stopWorker ∧
            reveal = e.outcome.status ∧ rest = [e, z])) →
      TrialShape plan init tc payload
        [.value (ascii tc.input), .value (ascii plan.candidateArtifact), .done,
          .reading (ascii plan.candidateClock) c₀.outcome.reading, .done, .reply (ascii v.outcome.text),
          .reading (ascii plan.candidateClock) c₁.outcome.reading, .done]
        (pendingVerdict n.outcome.text commitment reveal) ([w, i, f, n, c₀, d, v, c₁] ++ rest)

local macro "exec_simp" "[" ts:Lean.Parser.Tactic.simpLemma,* "]" " at " h:ident : tactic =>
  `(tactic| simp only [trialSteps_zero, trialStep, tracePlatform, Prog.pure_eq, Prog.done_bind, Prog.op_bind,
    Prog.map_done, Prog.map_op, Exec.op_iff, Exec.done_iff, next0, next1, next2, next3, next3f, next4, next5,
    next5f, next6, next6f, List.nil_append, List.cons_append, beq_iff_eq, reduceCtorEq, ↓reduceIte,
    List.length_cons, List.length_nil, Nat.reduceAdd, Nat.reduceBEq, Bool.false_and, Bool.true_and,
    Bool.false_eq_true, Prod.mk.injEq, ite_self, $ts,*] at $h:ident)

local macro "shape_goal" : tactic =>
  `(tactic| simp only [World.step, List.nil_append, List.cons_append, frameLine, pendingVerdict])

/-- **The operations of a trial.** Every execution of the manager's trial procedure in the trace
semantics has one of the five shapes of `TrialShape`, whatever the outcomes of its operations. -/
theorem trial_shape {plan : EvaluationPlan} {init : String} {index : Nat} {tc : TestCase}
    {payload : String} {t₀ : Nat} {w' : World} {replies : List PlatformReply} {verdict : Verdict}
    (h : Exec (trial tracePlatform plan init index tc payload) ⟨t₀, []⟩ (replies, verdict) w') :
    TrialShape plan init tc payload replies verdict w'.trace := by
  simp only [trial, Prog.tryFinally_eq] at h
  rw [trialSteps_succ] at h
  exec_simp [] at h
  rw [trialSteps_succ] at h
  exec_simp [] at h
  obtain ⟨o₁, o₂, h⟩ := h
  rw [trialSteps_succ] at h
  exec_simp [] at h
  obtain ⟨o₃, h⟩ := h
  rw [trialSteps_succ] at h
  cases hReady : (o₃.status == "frame" && o₃.text == "ready\n")
  · exec_simp [hReady] at h
    obtain ⟨oz, ⟨rfl, rfl⟩, rfl⟩ := h
    shape_goal
    exact .noReady ⟨_, _, _, o₁⟩ ⟨_, _, _, o₂⟩ ⟨_, _, _, o₃⟩ ⟨_, _, _, oz⟩ rfl hReady
  exec_simp [hReady] at h
  obtain ⟨o₄, o₅, h⟩ := h
  rw [trialSteps_succ] at h
  exec_simp [] at h
  obtain ⟨o₆, h⟩ := h
  rw [trialSteps_succ] at h
  cases hOk : o₆.ok
  · exec_simp [hOk] at h
    obtain ⟨oz, ⟨rfl, rfl⟩, rfl⟩ := h
    shape_goal
    exact .noDisclosure ⟨_, _, _, o₁⟩ ⟨_, _, _, o₂⟩ ⟨_, _, _, o₃⟩ ⟨_, _, _, o₄⟩ ⟨_, _, _, o₅⟩
      ⟨_, _, _, o₆⟩ ⟨_, _, _, oz⟩ rfl hOk
  exec_simp [hOk] at h
  obtain ⟨o₇, h⟩ := h
  by_cases hFrame : o₇.status = "frame"
  rotate_left
  · exec_simp [hFrame] at h
    rw [trialSteps_succ] at h
    exec_simp [] at h
    obtain ⟨oz, ⟨rfl, rfl⟩, rfl⟩ := h
    shape_goal
    exact .noCommitment ⟨_, _, _, o₁⟩ ⟨_, _, _, o₂⟩ ⟨_, _, _, o₃⟩ ⟨_, _, _, o₄⟩ ⟨_, _, _, o₅⟩
      ⟨_, _, _, o₆⟩ ⟨_, _, _, o₇⟩ ⟨_, _, _, oz⟩ rfl hFrame
  exec_simp [hFrame] at h
  rw [trialSteps_succ] at h
  cases hComplete : isCompleteReply (ascii o₇.text)
  · exec_simp [hComplete] at h
    obtain ⟨oz, ⟨rfl, rfl⟩, rfl⟩ := h
    shape_goal
    exact .badFrame ⟨_, _, _, o₁⟩ ⟨_, _, _, o₂⟩ ⟨_, _, _, o₃⟩ ⟨_, _, _, o₄⟩ ⟨_, _, _, o₅⟩
      ⟨_, _, _, o₆⟩ ⟨_, _, _, o₇⟩ ⟨_, _, _, oz⟩ rfl hComplete
  exec_simp [hComplete] at h
  obtain ⟨o₈, h⟩ := h
  rw [trialSteps_succ] at h
  exec_simp [next7 _ _ _ _ _ _ _ _ hComplete] at h
  cases hDigest : isDigest ((o₇.text.splitOn "\n").headD "")
  · exec_simp [hDigest] at h
    obtain ⟨oz, ⟨rfl, rfl⟩, rfl⟩ := h
    shape_goal
    exact .complete ⟨_, _, _, o₁⟩ ⟨_, _, _, o₂⟩ ⟨_, _, _, o₃⟩ ⟨_, _, _, o₄⟩ ⟨_, _, _, o₅⟩
      ⟨_, _, _, o₆⟩ ⟨_, _, _, o₇⟩ ⟨_, _, _, o₈⟩ [⟨_, _, _, oz⟩] _ _ rfl hComplete
      (.inl ⟨hDigest, rfl, rfl, _, rfl, rfl⟩)
  · exec_simp [hDigest] at h
    obtain ⟨o₉, oz, ⟨rfl, rfl⟩, rfl⟩ := h
    shape_goal
    exact .complete ⟨_, _, _, o₁⟩ ⟨_, _, _, o₂⟩ ⟨_, _, _, o₃⟩ ⟨_, _, _, o₄⟩ ⟨_, _, _, o₅⟩
      ⟨_, _, _, o₆⟩ ⟨_, _, _, o₇⟩ ⟨_, _, _, o₈⟩ [⟨_, _, _, o₉⟩, ⟨_, _, _, oz⟩] _ _ rfl hComplete
      (.inr ⟨hDigest, rfl, _, _, rfl, rfl, rfl, rfl⟩)

/-- **The timed interval of a trial (refinement, parts (ii) and (iv) for the manager).** Take any
execution of the trial whose clock reads meet K2 and whose sends meet K3, and let its trace begin with
the six operations up to the disclosing send `d`, as `trial_shape` says it does whenever a nonce was
drawn. Then the start reading is taken before `d` is called, no byte of `d` reaches the worker before
that call, and every earlier operation has returned by then. If a commitment receive `v` follows, it is
called after `d` returns and every later operation is called after `v` returns, so the manager performs
no other operation between the call of `d` and the return of `v`. If a stop reading `c₁` follows, it is
taken after `v` returns. -/
theorem trial_interval {plan : EvaluationPlan} {init : String} {index : Nat} {tc : TestCase}
    {payload : String} {t₀ : Nat} {w' : World} {replies : List PlatformReply} {verdict : Verdict}
    (h : Exec (trial tracePlatform plan init index tc payload) ⟨t₀, []⟩ (replies, verdict) w')
    (hClock : ClockReadsInside w'.trace) (hSend : SendsNotEarly w'.trace)
    {w i f n c₀ d : Performed} {post : List Performed} (hTrace : w'.trace = [w, i, f, n, c₀, d] ++ post) :
    c₀.outcome.instant ≤ d.call ∧ d.call ≤ d.outcome.arrival ∧ (∀ r ∈ [w, i, f, n, c₀], r.ret ≤ d.call) ∧
      ∀ v rest, post = v :: rest →
        d.ret ≤ v.call ∧ d.call ≤ v.ret ∧ (∀ r ∈ rest, v.ret ≤ r.call) ∧
          ∀ c₁ rest', rest = c₁ :: rest' → c₁.request = .readClock →
            v.ret ≤ c₁.outcome.instant ∧ c₀.outcome.instant ≤ c₁.outcome.instant := by
  have hShape := trial_shape h
  obtain ⟨⟨hPair, hEach⟩, -⟩ := h.sequential ⟨List.Pairwise.nil, by simp⟩
  rw [hTrace] at hShape hPair hEach hClock hSend
  have hc₀ : c₀.request = .readClock := by
    cases hShape <;> simp_all
  have hd : ∃ data, d.request = .send data := by
    cases hShape <;> simp_all
  obtain ⟨data, hd⟩ := hd
  have hStart := (hClock c₀ (by simp) hc₀).2
  have hArrival := hSend d (by simp) data hd
  simp only [List.cons_append, List.nil_append, List.pairwise_cons, List.mem_cons] at hPair
  have hcd : c₀.ret ≤ d.call := hPair.2.2.2.2.1 d (.inl rfl)
  refine ⟨Nat.le_trans hStart hcd, hArrival, ?_, ?_⟩
  · intro r hr
    simp only [List.mem_cons, List.not_mem_nil, or_false] at hr
    rcases hr with rfl | rfl | rfl | rfl | rfl
    · exact hPair.1 d (by simp)
    · exact hPair.2.1 d (by simp)
    · exact hPair.2.2.1 d (by simp)
    · exact hPair.2.2.2.1 d (by simp)
    · exact hcd
  · rintro v rest rfl
    have hdv : d.ret ≤ v.call := hPair.2.2.2.2.2.1 v (by simp)
    have hv := hEach v (by simp)
    have hdd := hEach d (by simp)
    simp only [List.pairwise_cons] at hPair
    refine ⟨hdv, by omega, fun r hr => hPair.2.2.2.2.2.2.1 r hr, ?_⟩
    rintro c₁ rest' rfl hc₁
    have hStop := (hClock c₁ (by simp) hc₁).1
    have hvc : v.ret ≤ c₁.call := hPair.2.2.2.2.2.2.1 c₁ (by simp)
    exact ⟨by omega, by omega⟩

/-- The data that the sends of a trace carry to the worker, in order. -/
def sent (trace : List Performed) : List String :=
  trace.filterMap fun r => match r.request with
    | .send data => some data
    | _ => none

/-- **What the worker is sent (refinement, part (ii), last sentence).** The sends of a trial carry the
init line and then, in a trial that reached the disclosing send, the nonce with the case payload.
No other operation carries data to the worker, so the nonce and the case reach it in that send only. -/
theorem trial_sends {plan : EvaluationPlan} {init : String} {index : Nat} {tc : TestCase}
    {payload : String} {t₀ : Nat} {w' : World} {replies : List PlatformReply} {verdict : Verdict}
    (h : Exec (trial tracePlatform plan init index tc payload) ⟨t₀, []⟩ (replies, verdict) w') :
    sent w'.trace = [init ++ "\n"] ∨
      sent w'.trace = [init ++ "\n", verdict.nonce ++ " " ++ payload ++ "\n"] := by
  have hShape := trial_shape h
  generalize w'.trace = trace at hShape
  cases hShape with
  | noReady w i f z hReq _ =>
    simp only [List.map_cons, List.map_nil, List.cons.injEq, and_true] at hReq
    simp [sent, hReq]
  | noDisclosure w i f n c₀ d z hReq _ =>
    simp only [List.map_cons, List.map_nil, List.cons.injEq, and_true] at hReq
    simp [sent, hReq, pendingVerdict]
  | noCommitment w i f n c₀ d v z hReq _ =>
    simp only [List.map_cons, List.map_nil, List.cons.injEq, and_true] at hReq
    simp [sent, hReq, pendingVerdict]
  | badFrame w i f n c₀ d v z hReq _ =>
    simp only [List.map_cons, List.map_nil, List.cons.injEq, and_true] at hReq
    simp [sent, hReq, pendingVerdict]
  | complete w i f n c₀ d v c₁ rest commitment reveal hReq _ hRest =>
    simp only [List.map_cons, List.map_nil, List.cons.injEq, and_true] at hReq
    rcases hRest with ⟨-, -, -, z, hz, rfl⟩ | ⟨-, -, e, z, he, hz, -, rfl⟩ <;>
      simp [sent, pendingVerdict, *]

#print axioms Prog.exec_run
#print axioms Exec.sequential
#print axioms trial_shape
#print axioms trial_interval
#print axioms trial_sends

end CertifiedTiming.Refinement
