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

def Request.isSend : Request → Bool
  | .send _ => true
  | _ => false

/-- **K3.** No byte of a send reaches the worker before the send is called. -/
def SendsNotEarly (trace : List Performed) : Prop :=
  ∀ r ∈ trace, r.request.isSend = true → r.call ≤ r.outcome.arrival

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
  have hArrival := hSend d (by simp) (by rw [hd]; rfl)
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

/-! ## Composition with the soundness theorem -/

local macro "dead" h:ident rs:ident : tactic =>
  `(tactic| first
    | (simp [runProtocol, recordReply, nextCommand] at $h:ident; done)
    | (cases $rs:ident <;> simp [runProtocol, recordReply, nextCommand] at $h:ident; done)
    | skip)

/-- **A log with a stop reading comes from seven well-formed answers.** -/
theorem stop_reading_inversion (T : Task) {rs : List PlatformReply} {c : Bytes} {r : Nat}
    (h : Event.stopClock c r ∈ runProtocol T [] rs) :
    ∃ n a clk r₀ y rest, rs = .value n :: .value a :: .done :: .reading clk r₀ :: .done :: .reply y ::
      .reading c r :: rest ∧ isCompleteReply y = true := by
  rcases rs with _ | ⟨r1, rs⟩
  · simp [runProtocol] at h
  cases r1 <;> dead h rs
  rename_i n
  rcases rs with _ | ⟨r2, rs⟩
  · simp [runProtocol, recordReply, nextCommand] at h
  cases r2 <;> dead h rs
  rename_i a
  rcases rs with _ | ⟨r3, rs⟩
  · simp [runProtocol, recordReply, nextCommand] at h
  cases r3 <;> dead h rs
  rcases rs with _ | ⟨r4, rs⟩
  · simp [runProtocol, recordReply, nextCommand] at h
  cases r4 <;> dead h rs
  rename_i clk r₀
  rcases rs with _ | ⟨r5, rs⟩
  · simp [runProtocol, recordReply, nextCommand] at h
  cases r5 <;> dead h rs
  rcases rs with _ | ⟨r6, rs⟩
  · simp [runProtocol, recordReply, nextCommand] at h
  cases r6 <;> dead h rs
  rename_i y
  by_cases hy : isCompleteReply y = true
  rotate_left
  · cases rs <;> simp [runProtocol, recordReply, nextCommand, hy] at h
  rcases rs with _ | ⟨r7, rs⟩
  · simp [runProtocol, recordReply, nextCommand, hy] at h
  cases r7 <;> first
    | (simp [runProtocol, recordReply, nextCommand, hy] at h; done)
    | (cases rs <;> simp [runProtocol, recordReply, nextCommand, hy] at h; done)
    | skip
  rename_i c' r'
  have hEq : c' = c ∧ r' = r := by
    rcases rs with _ | ⟨r8, rs⟩
    · simpa [runProtocol, recordReply, nextCommand, hy, eq_comm] using h
    · cases r8 <;> cases rs <;> simpa [runProtocol, recordReply, nextCommand, hy, eq_comm] using h
  obtain ⟨rfl, rfl⟩ := hEq
  exact ⟨n, a, clk, r₀, y, rs, rfl, hy⟩

section timed
attribute [local simp] ExecutionState.performCommand recordReply nextCommand ExecutionState.appendEvent
  ExecutionState.events ExecutionState.applyWorker runProtocol

/-- A complete trial of the model whose start reading is taken at `σ₀`, whose input is disclosed `k₁`
later, whose reply is delivered `k₂` after that and whose stop reading is taken `k₃` after that. -/
private theorem timed_trial_reachable (T : Task) (n a clk clk' y : Bytes) (r₀ r₁ σ₀ k₁ k₂ k₃ : Nat)
    (hy : isCompleteReply y = true) :
    ∃ s, Reachable T s ∧
      s.events = runProtocol T [] [.value n, .value a, .done, .reading clk r₀, .done, .reply y,
        .reading clk' r₁, .done] ∧
      (∀ id (c : ClockModel), c.Holds σ₀ r₀ (σ₀ + k₁ + k₂ + k₃) r₁ → ClockIntervalBounded id c s) ∧
      s.disclosed = some (σ₀ + k₁, T.generateInput n) ∧ s.delivered = some (σ₀ + k₁ + k₂, y) := by
  have h₁ := (Reachable.init (T := T) σ₀).step (.manager (.value n) (by simp) (by simp))
  have h₂ := h₁.step (.manager (.value a) (by simp) (by simp))
  have h₃ := h₂.step (.manager .done (by simp) (by simp))
  have h₄ := h₃.step (.manager (.reading clk r₀) (by simp) (by simp))
  have h₅ := ((h₄.step (.worker (.wait k₁))).step (.manager .done (by simp) (by simp))).step
    (.worker (.writeReply y))
  have h₆ := ((h₅.step (.worker (.wait k₂))).step (.manager (.reply y) (by simp) (by simp))).step
    (.worker (.wait k₃))
  have h₇ := h₆.step (.manager (.reading clk' r₁) (by simp [hy]) (by simp))
  refine ⟨_, h₇.step (.manager .done (by simp [hy]) (by simp)), by simp [hy], ?_, by simp [hy], by simp [hy]⟩
  intro id c hc t₀ r₀' t₁ r₁' hm₀ hm₁
  simp [hy] at hm₀ hm₁
  obtain ⟨rfl, -, rfl⟩ := hm₀
  obtain ⟨rfl, -, rfl⟩ := hm₁
  exact hc

end timed

/-- What the verifier reads back from the transcript line of a recorded answer. -/
def reparse (r : PlatformReply) : PlatformReply :=
  PlatformReply.parse ((ascii (formatReplyLine r)).splitOn 32)

/-- The model state `s` charges the candidate the true time from the call of the disclosing send `d`
to the return of the commitment receive `v` of the trace, and no byte of `d` reaches the worker
before that call. -/
def ChargesInterval (payload : String) (trace : List Performed) (s : ExecutionState) : Prop :=
  ∃ w i f n c₀ d v c₁ rest, trace = [w, i, f, n, c₀, d, v, c₁] ++ rest ∧
    d.request = .send (n.outcome.text ++ " " ++ payload ++ "\n") ∧ v.request = .receiveFrame ∧
    d.call ≤ d.outcome.arrival ∧
    (∃ x, s.disclosed = some (d.call, x)) ∧ s.delivered = some (v.ret, ascii v.outcome.text)

/-- **Candidate-side faithfulness of one trial.** Take any execution of the trial whose clock reads
meet K2, whose sends meet K3 and whose clock meets the interval model `c`, and let every recorded
answer be read back from its transcript line as itself or as `broken`. Then the log the verifier
replays from the transcript is the log of a reachable execution of the model whose clock readings
satisfy `c`. If that log has a stop reading, the model execution discloses the input at the call of
the disclosing send and receives the reply at the return of the commitment receive. -/
theorem trial_faithful {plan : EvaluationPlan} {init : String} {index : Nat} {tc : TestCase}
    {payload : String} {t₀ : Nat} {w' : World} {replies : List PlatformReply} {verdict : Verdict}
    (h : Exec (trial tracePlatform plan init index tc payload) ⟨t₀, []⟩ (replies, verdict) w')
    (hClock : ClockReadsInside w'.trace) (hSend : SendsNotEarly w'.trace)
    (c : ClockModel) (hModel : ClockModelOn c w'.trace)
    (hCodec : ∀ r ∈ replies, reparse r = r ∨ reparse r = .broken) (T : Task) :
    ∃ s, Reachable T s ∧ s.events = runProtocol T [] (replies.map reparse) ∧
      (∀ id, ClockIntervalBounded id c s) ∧
      ((∃ clk r, Event.stopClock clk r ∈ s.events) → ChargesInterval payload w'.trace s) := by
  by_cases hStop : ∃ clk r, Event.stopClock clk r ∈ runProtocol T [] (replies.map reparse)
  · obtain ⟨clk, r, hStop⟩ := hStop
    obtain ⟨n, a, clk₀, r₀, y, rest, hEq, -⟩ := stop_reading_inversion T hStop
    have hShape := trial_shape h
    generalize hTrace : w'.trace = trace at hShape
    cases hShape with
    | noReady => simp at hEq
    | noDisclosure => simp at hEq
    | noCommitment => simp at hEq
    | badFrame => simp at hEq
    | complete w i f n' c₀ d v c₁ rest' commitment reveal hReq hComplete hRest =>
      simp only [List.map_cons, List.map_nil, List.cons.injEq] at hEq
      obtain ⟨e1, e2, e3, e4, -, e6, e7, -⟩ := hEq
      have g1 := (hCodec (.value (ascii tc.input)) (by simp)).resolve_right (by rw [e1]; simp)
      have g2 := (hCodec (.value (ascii plan.candidateArtifact)) (by simp)).resolve_right (by rw [e2]; simp)
      have g3 := (hCodec .done (by simp)).resolve_right (by rw [e3]; simp)
      have g4 := (hCodec (.reading (ascii plan.candidateClock) c₀.outcome.reading) (by simp)).resolve_right
        (by rw [e4]; simp)
      have g6 := (hCodec (.reply (ascii v.outcome.text)) (by simp)).resolve_right (by rw [e6]; simp)
      have g7 := (hCodec (.reading (ascii plan.candidateClock) c₁.outcome.reading) (by simp)).resolve_right
        (by rw [e7]; simp)
      simp only [List.map_cons, List.map_nil, g1, g2, g3, g4, g6, g7]
      simp only [List.map_cons, List.map_nil, List.cons.injEq, and_true] at hReq
      obtain ⟨-, -, -, -, hc₀, hd, hv, hc₁⟩ := hReq
      obtain ⟨hStart, hArrival, -, hAfter⟩ := trial_interval h hClock hSend
        (show w'.trace = [w, i, f, n', c₀, d] ++ (v :: c₁ :: rest') from hTrace)
      obtain ⟨-, hdv, -, hStopAfter⟩ := hAfter v (c₁ :: rest') rfl
      obtain ⟨hvc, -⟩ := hStopAfter c₁ rest' rfl hc₁
      rw [hTrace] at hModel
      simp only [ClockModelOn, List.cons_append, List.nil_append, List.pairwise_cons] at hModel
      have hHolds := hModel.2.2.2.2.1 c₁ (by simp) hc₀ hc₁
      obtain ⟨s, hs, hEvents, hClk, hDisclosed, hDelivered⟩ := timed_trial_reachable T (ascii tc.input)
        (ascii plan.candidateArtifact) (ascii plan.candidateClock) (ascii plan.candidateClock)
        (ascii v.outcome.text) c₀.outcome.reading c₁.outcome.reading c₀.outcome.instant
        (d.call - c₀.outcome.instant) (v.ret - d.call) (c₁.outcome.instant - v.ret) hComplete
      have e₁ : c₀.outcome.instant + (d.call - c₀.outcome.instant) = d.call := by omega
      have e₂ : d.call + (v.ret - d.call) = v.ret := by omega
      have e₃ : v.ret + (c₁.outcome.instant - v.ret) = c₁.outcome.instant := by omega
      rw [e₁] at hDisclosed hDelivered hClk
      rw [e₂] at hDelivered hClk
      rw [e₃] at hClk
      exact ⟨s, hs, hEvents, fun id => hClk id c hHolds, fun _ =>
        ⟨w, i, f, n', c₀, d, v, c₁, rest', rfl, hd, hv, hArrival, ⟨_, hDisclosed⟩, hDelivered⟩⟩
  · obtain ⟨s, hs, hEvents⟩ := runProtocol_reachable T 0 (replies.map reparse)
    have hNone : ¬∃ clk r, Event.stopClock clk r ∈ s.events := hEvents ▸ hStop
    exact ⟨s, hs, hEvents, fun id t₀ r₀ t₁ r₁ _ hm => (hNone ⟨id, r₁, List.mem_map.2 ⟨_, hm, rfl⟩⟩).elim,
      fun hSome => (hNone hSome).elim⟩

private theorem pointwise_choose {β γ : Type} {R : β → γ → Prop} :
    ∀ xs : List β, (∀ x ∈ xs, ∃ y, R x y) → ∃ ys, Pointwise R xs ys
  | [], _ => ⟨[], .nil⟩
  | x :: xs, h => by
    obtain ⟨y, hy⟩ := h x (by simp)
    obtain ⟨ys, hys⟩ := pointwise_choose xs fun x' hx' => h x' (by simp [hx'])
    exact ⟨y :: ys, .cons hy hys⟩

private theorem pointwise_map_eq {β γ δ : Type} {R : β → γ → Prop} {f : β → δ} {g : γ → δ}
    {xs : List β} {ys : List γ} (h : Pointwise R xs ys) (hfg : ∀ x y, R x y → f x = g y) :
    xs.map f = ys.map g := by
  induction h with
  | nil => rfl
  | cons hr _ ih => simp [hfg _ _ hr, ih]

private theorem pointwise_right {β γ : Type} {R : β → γ → Prop} {P : γ → Prop} {xs : List β}
    {ys : List γ} (h : Pointwise R xs ys) (hP : ∀ x y, R x y → P y) : ∀ y ∈ ys, P y := by
  induction h with
  | nil => simp
  | cons hr _ ih =>
    intro y hy
    rcases List.mem_cons.1 hy with rfl | hy
    · exact hP _ _ hr
    · exact ih y hy

private theorem pointwise_imp {β γ : Type} {R R' : β → γ → Prop} {xs : List β} {ys : List γ}
    (h : Pointwise R xs ys) (himp : ∀ x ∈ xs, ∀ y, R x y → R' x y) : Pointwise R' xs ys := by
  induction h with
  | nil => exact .nil
  | cons hr _ ih => exact .cons (himp _ (by simp) _ hr) (ih fun x hx => himp x (by simp [hx]))

private theorem pointwise_relabel {β γ δ : Type} {R : β → γ → Prop} {R' : δ → γ → Prop} {xs : List β}
    {ys : List γ} (h : Pointwise R xs ys) (hall : ∀ x y z, R x y → R' z y) :
    ∀ zs : List δ, zs.length = xs.length → Pointwise R' zs ys := by
  induction h with
  | nil =>
    intro zs hl
    cases zs with
    | nil => exact .nil
    | cons => simp at hl
  | cons hr _ ih =>
    intro zs hl
    cases zs with
    | nil => simp at hl
    | cons z zs => exact .cons (hall _ _ z hr) (ih zs (by simpa using hl))

private theorem caseSpecs_length (cs : List TestCase) (post : List (List ReferenceRun)) :
    (caseSpecs cs post).length = cs.length := by
  induction cs generalizing post with
  | nil => rfl
  | cons c cs ih => simp [caseSpecs, ih]

/-- One trial of a run in the trace semantics: what the manager passes to the procedure, the instant at
which it starts, what the procedure returns and the world it leaves. -/
structure TrialRun where
  init : String
  index : Nat
  testCase : TestCase
  payload : String
  start : Nat
  replies : List PlatformReply
  verdict : Verdict
  world : World

/-- **End to end: the trial the binary runs, on any platform that meets the contracts.** Let every
trial of a run be an execution of the manager's trial procedure in the trace semantics, on a platform
whose clock reads meet K2, whose sends meet K3 and whose clock meets the plan's interval model. Let
the archive hold, per trial, the transcript lines of the answers the procedure returned, one trial per
case, and let every such answer be read back from its line as itself or as `broken`. Let the
reference side be faithful. Then there are executions of the model with which the payout is at most
the earned reward. Whenever the payout is positive, each of them charges the candidate the true time
from the call of the disclosing send to the return of the commitment receive of its trial. -/
theorem trial_run_sound (p : EvaluationPlan) (a : RunArchive) (runs : List TrialRun)
    (refs : List (List ReferenceExecution))
    (hExec : ∀ run ∈ runs, Exec (trial tracePlatform p run.init run.index run.testCase run.payload)
      ⟨run.start, []⟩ (run.replies, run.verdict) run.world)
    (hK2 : ∀ run ∈ runs, ClockReadsInside run.world.trace)
    (hK3 : ∀ run ∈ runs, SendsNotEarly run.world.trace)
    (hA2 : ∀ run ∈ runs, ClockModelOn p.clock run.world.trace)
    (hArchive : a.trialEvents = runs.map fun run => run.replies.map formatReplyLine)
    (hCount : runs.length = p.cases.length)
    (hCodec : ∀ run ∈ runs, ∀ r ∈ run.replies, reparse r = r ∨ reparse r = .broken)
    (hRefs : Pointwise (FaithfulReference (p.toTask a.verdicts) (p.toManifest a.postReference))
      (p.toManifest a.postReference).cases refs) :
    ∃ states,
      (0 < verifyRun p a →
        Pointwise (fun run s => ChargesInterval run.payload run.world.trace s) runs states) ∧
      verifyRun p a ≤
        earnedReward 0 (p.toEvaluator a.verdicts) (p.toManifest a.postReference) refs states := by
  have hEach : ∀ run ∈ runs, ∃ s, Reachable (p.toTask a.verdicts) s ∧
      s.events = runProtocol (p.toTask a.verdicts) [] (run.replies.map reparse) ∧
      (∀ id, ClockIntervalBounded id p.clock s) ∧
      ((∃ clk r, Event.stopClock clk r ∈ s.events) →
        ChargesInterval run.payload run.world.trace s) :=
    fun run hr => trial_faithful (hExec run hr) (hK2 run hr) (hK3 run hr) p.clock (hA2 run hr)
      (hCodec run hr) _
  obtain ⟨states, hStates⟩ := pointwise_choose runs hEach
  have hMap := pointwise_map_eq
    (f := fun run : TrialRun => runProtocol (p.toTask a.verdicts) [] (run.replies.map reparse))
    (g := ExecutionState.events) hStates fun _ _ hP => hP.2.1.symm
  have hLogs : (a.toBundle p).trialLogs = states.map ExecutionState.events := by
    rw [← hMap]
    show a.trialEvents.map _ = _
    rw [hArchive, List.map_map]
    refine List.map_congr_left fun run _ => ?_
    show runProtocol _ [] ((run.replies.map formatReplyLine).map _) = _
    rw [List.map_map]
    rfl
  have hBound : Pointwise (fun (tb : TrialBinding) s => ClockIntervalBounded tb.clockId p.clock s)
      (p.toManifest a.postReference).trialBindings states :=
    pointwise_relabel hStates (fun _ _ tb hP => hP.2.2.1 tb.clockId) _
      (by simp [EvaluationManifest.trialBindings, EvaluationPlan.toManifest, caseSpecs_length, hCount])
  refine ⟨states, fun hPos => ?_, verifyRun_sound p a states refs hRefs
    ⟨hLogs, pointwise_right hStates fun _ _ hP => hP.1, hBound⟩⟩
  refine pointwise_imp hStates fun run hr s hP => hP.2.2.2 ?_
  rw [hP.2.1]
  apply Classical.byContradiction
  intro hNo
  have hZero := missing_stop_reading_pays_zero p a ⟨run.replies.map formatReplyLine,
    by rw [hArchive]; exact List.mem_map.2 ⟨run, hr, rfl⟩,
    fun clk t hm => hNo ⟨clk, t, by rw [List.map_map] at hm; exact hm⟩⟩
  omega

/-! ## One platform and one honest worker

`demoPlatform` has an exact clock and a worker that answers the ready frame, commits to a digest and
reveals. The checks below run a trial on it when the file is built and fail the build if a hypothesis
of the theorems above does not hold on its trace. They are evaluations, not kernel proofs. -/

instance (trace : List Performed) : Decidable (ClockReadsInside trace) := by
  unfold ClockReadsInside; infer_instance
instance (trace : List Performed) : Decidable (SendsNotEarly trace) := by
  unfold SendsNotEarly; infer_instance
instance (c : ClockModel) (trace : List Performed) : Decidable (ClockModelOn c trace) := by
  unfold ClockModelOn ClockModel.Holds; infer_instance

def demoPlatform : Platform := fun trace request =>
  let now := (trace.getLast?.map (·.ret)).getD 0
  match request with
  | .receiveFrame =>
    if trace.length == 2 then { duration := 5, status := "frame", text := "ready\n" }
    else { duration := 40, status := "frame", text := "".pushn 'a' 64 ++ "\n" }
  | .drawNonce => { duration := 1, text := "".pushn 'b' 64 }
  | .readClock => { duration := 2, reading := now + 1, instant := now + 1 }
  | .send _ => { duration := 3, arrival := now + 1 }
  | .receiveReveal => { duration := 7, status := "ok" }
  | _ => { duration := 1 }

def demoPlan : EvaluationPlan :=
  { schema := "certified-timing/3", runId := "demo", consumer := "demo", candidateArtifact := "a1",
    referenceVersion := "r1", candidateClock := "boot", referenceClock := "mono", managerDigest := "m",
    verifierDigest := "v", clockRatePpm := 200, clockGranularityNs := 1000, rule := "speedup",
    speedupNum := 10, speedupDen := 1, deadlineNs := 5010000, readyTimeoutMs := 1000,
    replyTimeoutMs := 1000, revealTimeoutMs := 1000, maxRevealBytes := 1000, maxArtifactBytes := 1000,
    settleMs := 0, referenceBudgetMs := 200, anchor := some 100, allowTimingOnly := false,
    caseRandomness := "manager", checkTimeoutMs := 1000, vetoTimeoutMs := 1000, queryTimeoutMs := 1000,
    childEnvironment := [], envelope := ⟨"0-3", "max", "max", "unreadable", "unreadable"⟩,
    declared := ⟨"0-3", "", "", "", ""⟩, cases := [⟨"x1", "d1", []⟩] }

def demoTrial : (List PlatformReply × Verdict) × World :=
  (trial tracePlatform demoPlan "init" 0 ⟨"x1", "d1", []⟩ "payload").run demoPlatform ⟨0, []⟩

#guard demoTrial.1.1.length == 8 && demoTrial.1.2.reveal == "ok"
#guard ClockReadsInside demoTrial.2.trace ∧ SendsNotEarly demoTrial.2.trace ∧
  ClockModelOn demoPlan.clock demoTrial.2.trace
#guard demoTrial.1.1.all fun r => reparse r == r
#guard sent demoTrial.2.trace == ["init\n", "".pushn 'b' 64 ++ " payload\n"]

#print axioms Prog.exec_run
#print axioms Exec.sequential
#print axioms trial_shape
#print axioms trial_interval
#print axioms trial_sends
#print axioms stop_reading_inversion
#print axioms trial_faithful
#print axioms trial_run_sound

/-! ## Reference-Side Refinement (Theorem 6 and Full Refinement)

Models one reference run (R1–R4: read reference clock, decode/prepare/run/encode `R`, read
reference clock) in the same sequential trace semantics with call and return instants. Proves that
under K1 (sequential execution) and K2 (clock read between call and return), the two reference clock
readings lie strictly inside the reference region `[τ⁰, τ¹]` (`refRun_readings_inside`), and under
A2(b) directly inhabit `FaithfulRun` (`refRun_faithful`), composing with `trial_run_sound` to give
an end-to-end refinement theorem for both the reference and candidate sides (`full_refinement_sound`). -/

/-- Operations performed by the reference runner during one timed reference run (R1–R3). -/
inductive RefRequest
  | readClock
  | runReference (caseId : Bytes)
  deriving DecidableEq, Repr

/-- One performed operation of a reference run on the true-time axis. -/
structure RefPerformed where
  call : Nat
  ret : Nat
  request : RefRequest
  reading : Nat := 0
  instant : Nat := 0
  deriving Repr

/-- Sequential trace world for the reference runner. -/
structure RefWorld where
  now : Nat
  trace : List RefPerformed

/-- Appends one reference operation with arbitrary gap and duration. -/
def RefWorld.step (w : RefWorld) (req : RefRequest) (gap dur reading instant : Nat) : RefWorld :=
  ⟨w.now + gap + dur, w.trace ++ [⟨w.now + gap, w.now + gap + dur, req, reading, instant⟩]⟩

/-- Program over `RefRequest`. -/
inductive RefProg (α : Type)
  | done (a : α)
  | op (req : RefRequest) (next : Nat → RefProg α)

def RefProg.bind {α β : Type} : RefProg α → (α → RefProg β) → RefProg β
  | .done a, f => f a
  | .op req next, f => .op req fun r => (next r).bind f

/-- Execution semantics of a reference run (K1 built in: every op starts at or after the previous
return and returns at or after its call). -/
inductive RefExec {α : Type} : RefProg α → RefWorld → α → RefWorld → Prop
  | done (a : α) (w : RefWorld) : RefExec (.done a) w a w
  | op {req : RefRequest} {next : Nat → RefProg α} {w w' : RefWorld} {a : α}
      (gap dur reading instant : Nat) :
      RefExec (next reading) (w.step req gap dur reading instant) a w' →
      RefExec (.op req next) w a w'

/-- **Procedure R1–R3:** read reference clock (`r⁰`), execute the reference region on `caseId`, read
reference clock (`r¹`), and return `⟨r⁰, r¹⟩`. -/
def refRun (caseId : Bytes) : RefProg ReferenceRun :=
  .op .readClock fun r₀ =>
    .op (.runReference caseId) fun _ =>
      .op .readClock fun r₁ =>
        .done ⟨r₀, r₁⟩

/-- **K2 for the reference clock:** every clock reading is taken between its call and its return. -/
def RefClockReadsInside (trace : List RefPerformed) : Prop :=
  ∀ r ∈ trace, r.request = .readClock → r.call ≤ r.instant ∧ r.instant ≤ r.ret

/-- **A2(b) on a reference trace:** ordered clock readings satisfy the interval clock model `c`. -/
def RefClockModelOn (c : ClockModel) (trace : List RefPerformed) : Prop :=
  trace.Pairwise fun a b => a.request = .readClock → b.request = .readClock →
    c.Holds a.instant a.reading b.instant b.reading

/-- **Theorem 6 (Reference readings lie inside the region):**
Every execution of `refRun` produces exactly three sequential operations `[c₀, comp, c₁]`. Under K2
the two readings lie strictly inside `[τ⁰, τ¹]` where `τ⁰ = c₀.call` is the start of the reference
region and `τ¹ = c₁.ret` is its end: `τ⁰ ≤ s⁰ ≤ s¹ ≤ τ¹`. -/
theorem refRun_readings_inside {caseId : Bytes} {t₀ : Nat} {run : ReferenceRun} {w' : RefWorld}
    (hExec : RefExec (refRun caseId) ⟨t₀, []⟩ run w')
    (hK2 : RefClockReadsInside w'.trace) :
    ∃ c₀ comp c₁ : RefPerformed,
      w'.trace = [c₀, comp, c₁] ∧
      c₀.request = .readClock ∧ comp.request = .runReference caseId ∧ c₁.request = .readClock ∧
      run = ⟨c₀.reading, c₁.reading⟩ ∧
      c₀.call ≤ c₀.instant ∧ c₀.instant ≤ c₁.instant ∧ c₁.instant ≤ c₁.ret := by
  cases hExec with
  | op g₀ d₀ r₀ s₀ h1 =>
    cases h1 with
    | op g₁ d₁ r₁ s₁ h2 =>
      cases h2 with
      | op g₂ d₂ r₂ s₂ h3 =>
        cases h3 with
        | done =>
          simp only [RefWorld.step, List.nil_append, List.cons_append] at hK2 ⊢
          have hk0 := hK2 ⟨t₀ + g₀, t₀ + g₀ + d₀, .readClock, r₀, s₀⟩ (by simp) rfl
          have hk2 := hK2 ⟨t₀ + g₀ + d₀ + g₁ + d₁ + g₂, t₀ + g₀ + d₀ + g₁ + d₁ + g₂ + d₂,
            .readClock, r₂, s₂⟩ (by simp) rfl
          dsimp only at hk0 hk2
          refine ⟨_, _, _, rfl, rfl, rfl, rfl, rfl, hk0.1, ?_, hk2.2⟩
          dsimp only
          omega

/-- **Bridge from Reference Refinement to `FaithfulRun`:**
Under K1, K2, and A2(b), any execution of `refRun` for a scheduled case produces a `ReferenceExecution`
whose recorded readings equal `run` and which satisfies `FaithfulRun`. -/
theorem refRun_faithful {T : Task} {m : EvaluationManifest} {c : CaseSpec}
    {t₀ : Nat} {run : ReferenceRun} {w' : RefWorld}
    (hExec : RefExec (refRun c.caseId) ⟨t₀, []⟩ run w')
    (hK2 : RefClockReadsInside w'.trace)
    (hA2 : RefClockModelOn m.referenceClockModel w'.trace) :
    ∃ exec : ReferenceExecution,
      exec.run = run ∧ FaithfulRun T m c exec ∧
      ∃ c₀ comp c₁, w'.trace = [c₀, comp, c₁] ∧
        exec.callBegan = c₀.call ∧ exec.callEnded = c₁.ret := by
  obtain ⟨c₀, comp, c₁, hTrace, hc₀, hcomp, hc₁, hRun, h1, h2, h3⟩ :=
    refRun_readings_inside hExec hK2
  rw [hTrace] at hA2
  simp only [RefClockModelOn, List.pairwise_cons] at hA2
  have hClock : m.referenceClockModel.Holds c₀.instant c₀.reading c₁.instant c₁.reading :=
    hA2.1 c₁ (by simp) hc₀ hc₁
  refine ⟨{
    runId := m.runId
    artifact := m.referenceArtifact
    clockId := m.referenceClock
    caseId := c.caseId
    input := T.generateInput c.caseId
    callBegan := c₀.call
    firstSample := ⟨c₀.instant, c₀.reading⟩
    lastSample := ⟨c₁.instant, c₁.reading⟩
    callEnded := c₁.ret
  }, hRun.symm, ⟨rfl, rfl, rfl, rfl, rfl, ⟨h1, h2, h3⟩, hClock⟩, c₀, comp, c₁, hTrace, rfl, rfl⟩

/-- One case's pre-trial reference runs in the trace semantics. -/
structure RefRunTrace where
  start : Nat
  run : ReferenceRun
  world : RefWorld

/-- **Full Refinement (Theorem 6 composed with Theorem 9):**
When EVERY pre-trial reference run is an execution of `refRun` meeting K2 and A2(b), AND EVERY
candidate trial is an execution of `Runner.trial` meeting K2, K3, and A2(b), the binary's payout
`verifyRun p a` never exceeds the earned reward on the true reference and candidate durations. -/
theorem full_refinement_sound (p : EvaluationPlan) (a : RunArchive)
    (refTraces : List (List RefRunTrace)) (candRuns : List TrialRun)
    (hRefMatch : Pointwise (fun (c : TestCase) (ts : List RefRunTrace) =>
      ts.map (·.run) = c.referenceRuns ∧
      ∀ t ∈ ts, RefExec (refRun (ascii c.input)) ⟨t.start, []⟩ t.run t.world ∧
        RefClockReadsInside t.world.trace ∧ RefClockModelOn p.clock t.world.trace)
      p.cases refTraces)
    (hCandExec : ∀ run ∈ candRuns, Exec (trial tracePlatform p run.init run.index run.testCase run.payload)
      ⟨run.start, []⟩ (run.replies, run.verdict) run.world)
    (hK2 : ∀ run ∈ candRuns, ClockReadsInside run.world.trace)
    (hK3 : ∀ run ∈ candRuns, SendsNotEarly run.world.trace)
    (hA2 : ∀ run ∈ candRuns, ClockModelOn p.clock run.world.trace)
    (hArchive : a.trialEvents = candRuns.map fun run => run.replies.map formatReplyLine)
    (hCount : candRuns.length = p.cases.length)
    (hCodec : ∀ run ∈ candRuns, ∀ r ∈ run.replies, reparse r = r ∨ reparse r = .broken) :
    ∃ (refs : List (List ReferenceExecution)) (states : List ExecutionState),
      Pointwise (FaithfulReference (p.toTask a.verdicts) (p.toManifest a.postReference))
        (p.toManifest a.postReference).cases refs ∧
      (0 < verifyRun p a →
        Pointwise (fun run s => ChargesInterval run.payload run.world.trace s) candRuns states) ∧
      verifyRun p a ≤
        earnedReward 0 (p.toEvaluator a.verdicts) (p.toManifest a.postReference) refs states := by
  have hBuildRefs : ∀ (cs : List TestCase) (post : List (List ReferenceRun))
      (rts : List (List RefRunTrace)),
      Pointwise (fun (c : TestCase) (ts : List RefRunTrace) =>
        ts.map (·.run) = c.referenceRuns ∧
        ∀ t ∈ ts, RefExec (refRun (ascii c.input)) ⟨t.start, []⟩ t.run t.world ∧
          RefClockReadsInside t.world.trace ∧ RefClockModelOn p.clock t.world.trace)
        cs rts →
      ∃ refs : List (List ReferenceExecution),
        Pointwise (FaithfulReference (p.toTask a.verdicts) (p.toManifest a.postReference))
          (caseSpecs cs post) refs := by
    intro cs post rts hPw
    induction hPw generalizing post with
    | nil => exact ⟨[], .nil⟩
    | @cons c ts cs rts hHead _ ih =>
      obtain ⟨hRunsEq, hEach⟩ := hHead
      have hExecList : ∀ (l : List RefRunTrace),
          (∀ t ∈ l, RefExec (refRun (ascii c.input)) ⟨t.start, []⟩ t.run t.world ∧
            RefClockReadsInside t.world.trace ∧ RefClockModelOn p.clock t.world.trace) →
          ∃ execs : List ReferenceExecution,
            execs.map ReferenceExecution.run = l.map (·.run) ∧
            ∀ r ∈ execs, FaithfulRun (p.toTask a.verdicts) (p.toManifest a.postReference)
              ⟨ascii c.input, ⟨c.referenceRuns, post.headD [], replyFrame c.referenceDigest⟩⟩ r := by
        intro l hl
        induction l with
        | nil => exact ⟨[], rfl, by simp⟩
        | cons t l ihl =>
          obtain ⟨hE, hK, hM⟩ := hl t (List.mem_cons_self ..)
          obtain ⟨exec, hRun, hFaith, -⟩ :=
            refRun_faithful (T := p.toTask a.verdicts) (m := p.toManifest a.postReference)
              (c := ⟨ascii c.input, ⟨c.referenceRuns, post.headD [], replyFrame c.referenceDigest⟩⟩)
              hE hK hM
          obtain ⟨execs, hRuns', hFaiths⟩ := ihl fun t' ht' => hl t' (List.mem_cons_of_mem _ ht')
          refine ⟨exec :: execs, by simp [hRun, hRuns'], fun r hr => ?_⟩
          rcases List.mem_cons.1 hr with rfl | hr
          · exact hFaith
          · exact hFaiths r hr
      obtain ⟨execs, hMapEq, hFaiths⟩ := hExecList ts hEach
      obtain ⟨rest, hRest⟩ := ih post.tail
      exact ⟨execs :: rest, .cons ⟨hMapEq.trans hRunsEq, hFaiths⟩ hRest⟩
  obtain ⟨refs, hRefs⟩ := hBuildRefs p.cases a.postReference refTraces hRefMatch
  obtain ⟨states, hCharges, hBound⟩ :=
    trial_run_sound p a candRuns refs hCandExec hK2 hK3 hA2 hArchive hCount hCodec hRefs
  exact ⟨refs, states, hRefs, hCharges, hBound⟩

#print axioms refRun_readings_inside
#print axioms refRun_faithful
#print axioms full_refinement_sound

end CertifiedTiming.Refinement
