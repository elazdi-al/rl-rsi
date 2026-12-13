import CertifiedTiming.Verifier
import CertifiedTiming.Platform
import Lean.Data.Json

/-!
# Native Compiled Task Manager (`timing-verifier run`)

Executes the certified timing workflow directly from compiled Lean -> C -> native machine code:

0. **Preconditions.** Lock the log directory, delete the files of any earlier run and decide whether
   the platform isolates the worker and whether the file-system view can be put in force. Without
   isolation the manager stops before it runs anything, unless `--allow-unisolated` asks for a
   development run, whose archive pays 0. Without the view it stops as well, unless
   `--allow-timing-only` permits a timing-only certificate, which the plan and the report then name.
1. **Plan.** The trusted driver's `--prepare` stage hashes the whole artifact directory, reads the
   spec's parameters and fixes the reference-phase budget `B`, from the spec or from a calibration
   pass over freshly drawn cases that it discards. The manager adds its own fields (clocks, clock
   model, envelope). An empty or oversize artifact is refused with payout 0. The stage also lists
   what it loaded, and the manager checks that the sandbox account can replace none of it, nor the
   log directory: if it can, isolation is absent. With the digest stored, the manager reads the
   envelope and then the candidate clock. That reading is the anchor of the schedule, and the
   manager waits until `anchor + W`, the settle period.
2. **Reference phase.** The `--reference` stage draws the cases, with a seed the driver draws now
   when the spec's generator takes one, and times the reference before any candidate code is
   imported. It hands the case payloads and reference outputs to the manager, which keeps the
   payloads in memory, stores both in the root-only log directory and completes the plan with the
   reference record. If the candidate clock then reads more than `anchor + W + B`, the run is
   refused with payout 0. Otherwise the manager waits until `anchor + 2W + B` before it starts the
   first worker. After the candidate phase the reference is timed once more per case. The certified
   reference bound is the minimum over all runs.
3. **Candidate phase.** One fresh sandboxed worker per case, stepped by the proved `nextCommand` /
   `runProtocol` state machine. The manager draws a 256-bit nonce per trial, after the worker's
   ready signal. Nonce and case are disclosed strictly after the start reading, the reply inside the clock is the SHA-256 commitment
   to nonce and output, and the output itself is revealed after the stop reading, bounded in size
   and time.
4. **Check.** A trusted checker process, which never loads candidate code, decides each case on the
   revealed bytes. The manager records its verdict per commitment, together with the digests of
   everything the post-pass and the checker loaded.
5. **Veto.** The archive is written with the veto bit unset, which pays 0. Only then does the task's
   ordinary test suite run, sandboxed, with a bare environment and its output confined to `veto.log`.
   Its exit status sets the veto bit in the rewritten archive and can only withhold the payout.
6. **Payout.** `verifyRun`, the function proved sound in `Verifier.lean`, evaluated in-process.

Every driver stage reads its inputs from the manager on stdin and returns its results on stdout
(`Platform.runChild`). The stages run in the worker's sandbox under a second unprivileged account,
with the same system-call filter and CPU set. Every child, trusted stage, worker and veto alike, starts with the environment
the manager constructs (`childEnvironment` in the plan, then `HOME` and `TMPDIR`) and inherits no
variable, so the reference runs and the workers cannot differ in one. Each has a private working
directory that is removed after it, and where the kernel offers Landlock each runs under the same
file-system view, without process, system or control-group state. The archive records whether it
did. The resource envelope is read at the start and at the end of the reference phase, of every
trial and of the post-pass. A reading that differs from the first, or that does not meet the
envelope the spec declares, withholds the payout.
-/

namespace CertifiedTiming.Runner
open CertifiedTiming CertifiedTiming.Verifier CertifiedTiming.Platform Lean

def unprivilegedUid : UInt32 := 65534
/-- The account of the trusted driver stages (prepare, reference, post-pass, checker): unprivileged and
distinct from the worker's, so no trusted process handles worker bytes as root and no worker can
signal or trace a trusted process. -/
def trustedUid : UInt32 := 65533
def readyFrameBytes : UInt32 := 256
/-- A commitment frame is 64 hex digits and a newline. Reading no further leaves the reveal that
follows it in the pipe. -/
def commitmentFrameBytes : UInt32 := 65
/-- Bound on the prepare stage, which runs before the plan exists. -/
def prepareTimeoutMs : Nat := 3600000

def clampUInt32 (n : Nat) : UInt32 := (min n 0xFFFFFFFF).toUInt32
def clampUInt64 (n : Nat) : UInt64 := (min n 0xFFFFFFFFFFFFFFFF).toUInt64

/-- Head emitted by `python_driver.py --prepare`: the draft plan, without the manager's fields, and
every path the stage loaded code from. -/
structure PrepareStage where
  plan : Json
  paths : List String
  deriving FromJson

/-- Head emitted by `python_driver.py --reference` after timing the clean reference. `payloads` holds
the case payloads in plan order. -/
structure ReferenceStage where
  cases : List TestCase
  referenceVersion : String
  payloads : List String
  workerInit : String
  deriving FromJson

/-- Head emitted by `python_driver.py --post`. -/
structure PostStage where
  managerDigest : String
  inputs : List String
  runs : List (List ReferenceRun)
  deriving FromJson

/-- One entry of the head emitted by `python_driver.py --check`. -/
structure CheckResult where
  accept : Bool
  referenceAccept : Bool
  input : String
  reference : String
  deriving FromJson

/-- Head emitted by `python_driver.py --check`. -/
structure CheckStage where
  managerDigest : String
  artifact : String
  verdicts : List CheckResult
  deriving FromJson

private def words (s : String) : List String :=
  ((String.ofList (s.toList.map fun c => if c.isWhitespace then ' ' else c)).splitOn " ").filter (· ≠ "")

private def readWords (path : System.FilePath) : IO (Option (List String)) := do
  try return some (words (← IO.FS.readFile path)) catch _ => return none

/-- The contents of the first group of files that is readable in full. -/
private def firstReadable (groups : List (List String)) : IO String := do
  for group in groups do
    let values ← group.mapM fun path => readWords (System.FilePath.mk path)
    if values.all Option.isSome then
      return " ".intercalate (values.filterMap id).flatten
  return "unreadable"

private def readCpuFrequency : IO String := do
  let root : System.FilePath := "/sys/devices/system/cpu"
  let mut parts : Array String := #[]
  let policies ← try (root / "cpufreq").readDir catch _ => pure #[]
  for policy in policies.qsort (·.fileName < ·.fileName) do
    if policy.fileName.startsWith "policy" then
      let limits ← ["scaling_governor", "scaling_min_freq", "scaling_max_freq"].mapM fun (file : String) =>
        return " ".intercalate ((← readWords (policy.path / file)).getD ["unreadable"])
      parts := parts.push s!"{policy.fileName}={"/".intercalate limits}"
  for (name, path) in [("boost", root / "cpufreq" / "boost"), ("no_turbo", root / "intel_pstate" / "no_turbo")] do
    if let some value ← readWords path then
      parts := parts.push s!"{name}={" ".intercalate value}"
  return if parts.isEmpty then "unreadable" else " ".intercalate parts.toList

/-- The hardware query. It is a fixed system program that runs no task code and reads no worker
bytes, so it keeps the manager's account and sees the whole file system. -/
def gpuQuery : String := "/usr/bin/nvidia-smi"

private def readGpu (logsDir : String) (env : Array String) (timeoutMs : Nat) : IO String := do
  if !(← (System.FilePath.mk gpuQuery).pathExists) then return "unreadable"
  let out := System.FilePath.mk logsDir / "gpu-query.txt"
  let (status, _) ← runChild #[gpuQuery,
    "--query-gpu=index,power.limit,enforced.power.limit,clocks.max.graphics,clocks.max.memory",
    "--format=csv,noheader"] env 0 false false "" #[] out.toString 2 (clampUInt64 timeoutMs)
  let values := (← readWords out).getD []
  return if status == "ok" && !values.isEmpty then " ".intercalate values else "unreadable"

/-- Reads the resource envelope of this process, which its children inherit. Every source is
readable without extra privilege where the platform exposes it. The GPU query writes to the log
directory and is bounded by `queryTimeoutMs`. Only its stdout is read. -/
def readEnvironment (logsDir : String) (env : Array String) (queryTimeoutMs : Nat) : IO EnvReading := do
  -- cgroup v2 at this process's own cgroup, then at the mount root, then cgroup v1.
  let own := ((← readWords "/proc/self/cgroup").getD []).findSome? fun line =>
    match line.splitOn "::" with
    | ["0", path] => some path
    | _ => none
  let v2 (file : String) := (own.toList.map fun path => [s!"/sys/fs/cgroup{path}/{file}"]) ++
    [[s!"/sys/fs/cgroup/{file}"]]
  return {
    cpuSet := ← cpuSet
    cgroupCpuMax := ← firstReadable (v2 "cpu.max" ++
      [["/sys/fs/cgroup/cpu/cpu.cfs_quota_us", "/sys/fs/cgroup/cpu/cpu.cfs_period_us"]])
    cgroupMemoryMax := ← firstReadable (v2 "memory.max" ++
      [["/sys/fs/cgroup/memory/memory.limit_in_bytes"]])
    cpuFrequency := ← readCpuFrequency
    gpu := ← readGpu logsDir env queryTimeoutMs
  }

/-- Formats a `PlatformReply` into the canonical archive line parsed by `PlatformReply.parse`. -/
def formatReplyLine : PlatformReply → String
  | .value bs => "value " ++ bytesToString (encodeHex bs)
  | .reading clk t => "reading " ++ bytesToString clk ++ " " ++ toString t
  | .done => "done"
  | .reply bs => "reply " ++ bytesToString (encodeHex bs)
  | .failed reason => "failed " ++ bytesToString reason
  | .broken => "broken"

structure RunConfig where
  specPath : String
  logsDir : String := "/logs/verifier"
  appDir : String := "/app"
  driverPath : String := "/verifier/python_driver.py"
  python : String := "/usr/bin/python3"
  ratePpm : Nat := 1000
  granularityFloorNs : Nat := 1000
  allowUnisolated : Bool := false
  allowTimingOnly : Bool := false
  vetoCmd : Array String := #[]
  /-- The environment of every child, without `HOME` and `TMPDIR`. Set by `runWorkflow`. -/
  childEnv : Array String := #[]
  /-- Whether every child that runs task code is put under the file-system view. Set by `runWorkflow`
  from its probe. -/
  restrictView : Bool := false
  /-- Whether the sandbox must come into force in every child, which is the case under isolation. Set
  by `runWorkflow`. -/
  strict : Bool := false

/-- Runs one trusted driver stage. `request` and then the files of `inputFiles` reach it as frames on
stdin, the first frame of its stdout is decoded as `α`, and later frames are stored as
`<outPrefix><j>.bin`. An error names what went wrong. -/
def runStage (cfg : RunConfig) (α : Type) [FromJson α] (mode : Array String)
    (request : List (String × Json)) (timeoutMs : Nat) (inputFiles : Array String := #[])
    (outPrefix : String := "") : IO (Except String α) := do
  let (status, head) ← runChild (#[cfg.python, "-I", "-B", cfg.driverPath] ++ mode) cfg.childEnv
    trustedUid cfg.strict cfg.restrictView (Json.mkObj request).compress inputFiles outPrefix 0
    (clampUInt64 timeoutMs)
  if status != "ok" then return .error status
  return match decodeJson head α with
    | some value => .ok value
    | none => .error "undecodable output"

/-- The platform operations of one trial, in a monad `m` with worker handle `ω`. The trial procedure
below is written once against this interface. The binary runs it on `realPlatform`, the foreign
functions of `Platform.lean`. `Refinement.lean` runs the same definition in a semantics where every
operation has a call instant and a return instant, and proves the refinement theorem for every platform
that meets the contracts. -/
structure TrialPlatform (m : Type → Type) (ω : Type) where
  /-- Starts a fresh sandboxed worker. -/
  startWorker : m ω
  /-- Sends bytes to the worker within a timeout in milliseconds. `false` iff they did not all leave. -/
  send : ω → String → UInt32 → m Bool
  /-- Receives the worker's next frame of at most the given number of bytes within a timeout, as
  `Platform.workerReadFrame` does: the status and the frame. -/
  receiveFrame : ω → UInt32 → UInt32 → Bool → m (String × String)
  /-- Draws a fresh 256-bit nonce, as 64 hex digits. -/
  drawNonce : m String
  /-- Reads the candidate clock, in ticks. -/
  readClock : m Nat
  /-- Receives the reveal of trial `index`, bounded in bytes and in milliseconds, into the manager's
  storage. Returns its status, as `Platform.workerReveal` does. -/
  receiveReveal : ω → Nat → UInt64 → UInt32 → m String
  /-- Stops every process of the sandbox account. -/
  stopWorker : m Unit

/-- What the manager holds during one trial: the answers recorded so far, the nonce it drew, the
commitment it received and the worker it started. -/
structure TrialState (ω : Type) where
  replies : List PlatformReply := []
  nonce : String := ""
  commitment : String := ""
  worker : Option ω := none

/-- Performs one command of the protocol and returns the answer the manager records for it. The nonce
is drawn after the ready signal, just before the start reading, and reaches the worker in the same
send as the case. -/
@[specialize] def trialStep {m : Type → Type} {ω : Type} [Monad m] (P : TrialPlatform m ω)
    (plan : EvaluationPlan) (workerInit : String) (tc : TestCase) (payload : String)
    (s : TrialState ω) : Command → m (TrialState ω × PlatformReply)
  | .issue => pure (s, .value (ascii tc.input))
  | .bind => do
    let w ← P.startWorker
    let _ ← P.send w (workerInit ++ "\n") (clampUInt32 plan.readyTimeoutMs)
    pure ({ s with worker := some w }, .value (ascii plan.candidateArtifact))
  | .ready =>
    match s.worker with
    | some w => do
      let (status, frame) ← P.receiveFrame w readyFrameBytes (clampUInt32 plan.readyTimeoutMs) true
      pure (s, if status == "frame" && frame == "ready\n" then .done else .failed (ascii ("ready-" ++ status)))
    | none => pure (s, .failed (ascii "no-worker"))
  | .startClock => do
    let nonce ← P.drawNonce
    let t ← P.readClock
    pure ({ s with nonce }, .reading (ascii plan.candidateClock) t)
  | .disclose _ =>
    match s.worker with
    | some w => do
      let ok ← P.send w (s.nonce ++ " " ++ payload ++ "\n") (clampUInt32 plan.replyTimeoutMs)
      pure (s, if ok then .done else .failed (ascii "input"))
    | none => pure (s, .failed (ascii "no-worker"))
  | .receive =>
    match s.worker with
    | some w => do
      let (status, frame) ← P.receiveFrame w commitmentFrameBytes (clampUInt32 plan.replyTimeoutMs) false
      if status == "frame" then
        pure ({ s with commitment := (frame.splitOn "\n").headD "" }, .reply (ascii frame))
      else
        pure (s, .failed (ascii ("reply-" ++ status)))
    | none => pure (s, .failed (ascii "no-worker"))
  | .stopClock => do
    let t ← P.readClock
    pure (s, .reading (ascii plan.candidateClock) t)
  | .seal => pure (s, .done)
  | .halt => pure (s, .broken)

/-- Steps the trial by the proved protocol: at most `fuel` times, it performs the command that
`nextCommand` prescribes for the answers recorded so far and records the answer. -/
@[specialize] def trialSteps {m : Type → Type} {ω : Type} [Monad m] (P : TrialPlatform m ω)
    (plan : EvaluationPlan) (workerInit : String) (tc : TestCase) (payload : String) :
    Nat → TrialState ω → m (TrialState ω)
  | 0, s => pure s
  | fuel + 1, s =>
    let cmd := nextCommand (plan.toTask []) (runProtocol (plan.toTask []) [] s.replies)
    if cmd == .halt then pure s
    else do
      let (s, reply) ← trialStep P plan workerInit tc payload s cmd
      trialSteps P plan workerInit tc payload fuel { s with replies := s.replies ++ [reply] }

/-- **The manager's trial procedure**, written once for every platform. It steps the eight commands
of the protocol, collects the reveal of a trial that recorded a commitment, and stops the worker
whatever happened. It returns the answers it recorded, in order, and the verdict record with the
checker's fields still unset. A trial that fails before the ready signal has no nonce. -/
@[specialize] def trial {m : Type → Type} {ω : Type} [Monad m] [MonadFinally m] (P : TrialPlatform m ω)
    (plan : EvaluationPlan) (workerInit : String) (index : Nat) (tc : TestCase) (payload : String) :
    m (List PlatformReply × Verdict) := do
  let (s, reveal) ← tryFinally (do
      let s ← trialSteps P plan workerInit tc payload 8 {}
      match s.worker with
      | some w =>
        if s.replies.length == 8 && isDigest s.commitment then
          pure (s, ← P.receiveReveal w index (clampUInt64 plan.maxRevealBytes) (clampUInt32 plan.revealTimeoutMs))
        else pure (s, "no-commitment")
      | none => pure (s, "no-commitment"))
    P.stopWorker
  return (s.replies,
    { nonce := s.nonce, commitment := if isDigest s.commitment then s.commitment else "", reveal,
      accept := false, referenceAccept := false, input := "", reference := "" })

/-- The real platform: native C `CLOCK_BOOTTIME` readings, the kernel's random generator and one
sandboxed worker process, whose reveal goes to `reveal-<index>.bin`. The handle of a stopped worker is
released when the trial returns. -/
def realPlatform (cfg : RunConfig) : TrialPlatform IO Worker where
  startWorker := workerSpawn #[cfg.python, "-I", "-B", cfg.driverPath, "--worker", cfg.appDir]
    cfg.childEnv unprivilegedUid cfg.strict cfg.restrictView
  send := workerWrite
  receiveFrame := workerReadFrame
  drawNonce := randomHex 32
  readClock := return (← clockBoottimeNs).toNat
  receiveReveal w index := workerReveal w (System.FilePath.mk cfg.logsDir / s!"reveal-{index}.bin").toString
  stopWorker := reapUid unprivilegedUid

/-- Runs one candidate trial on the real platform and returns its transcript and verdict record. -/
def runIsolatedTrial (plan : EvaluationPlan) (cfg : RunConfig) (workerInit : String)
    (index : Nat) (tc : TestCase) (payload : String) : IO (List String × Verdict) := do
  let (replies, verdict) ← trial (realPlatform cfg) plan workerInit index tc payload
  return (replies.map formatReplyLine, verdict)

/-- Times the reference region once more per case, after the candidate trials, on the payloads the
manager holds, within the reference-phase budget. A failed post-pass records no run, which
`verifyRun` pays 0. -/
def runPostPass (cfg : RunConfig) (plan : EvaluationPlan) (specSource : String)
    (payloads : List String) : IO PostStage := do
  match ← runStage cfg PostStage #["--post"]
      [("spec", toJson specSource), ("payloads", toJson payloads)] plan.referenceBudgetMs with
  | .ok stage => return stage
  | .error reason =>
    IO.eprintln s!"certified timing verifier: reference post-pass failed ({reason}), payout withheld"
    return { managerDigest := "", inputs := [], runs := [] }

/-- Asks the trusted checker for its verdict on every revealed output. It receives the payloads and
nonces from the manager and the stored reference output and reveal of each case as frames. A case
with no complete reveal is passed as `-` and rejected. If the checker fails, every case is rejected. -/
def runChecker (cfg : RunConfig) (plan : EvaluationPlan) (specSource : String)
    (payloads : List String) (pending : List Verdict) : IO (CheckStage × List Verdict) := do
  let logs := System.FilePath.mk cfg.logsDir
  let files := (List.range pending.length).flatMap fun i =>
    [(logs / s!"reference-{i}.bin").toString, (logs / s!"reveal-{i}.bin").toString]
  let request := [("spec", toJson specSource), ("payloads", toJson payloads),
    ("nonces", toJson (pending.map (·.nonce))),
    ("commitments", toJson (pending.map fun v => if v.reveal == "ok" then v.commitment else "-"))]
  match ← runStage cfg CheckStage #["--check", cfg.appDir] request plan.checkTimeoutMs files.toArray with
  | .ok stage =>
    if stage.verdicts.length == pending.length then
      return (stage, List.zipWith (fun v r =>
        { v with accept := v.reveal == "ok" && r.accept, referenceAccept := r.referenceAccept,
                 input := r.input, reference := r.reference }) pending stage.verdicts)
    IO.eprintln "certified timing verifier: checker returned a wrong number of verdicts, every case rejected"
    return (stage, pending)
  | .error reason =>
    IO.eprintln s!"certified timing verifier: checker failed ({reason}), every case rejected"
    return ({ managerDigest := "", artifact := "", verdicts := [] }, pending)

private def parseReadingLine (s : String) : Option Nat :=
  match s.splitOn " " with
  | ["reading", _, ticks] => ticks.toNat?
  | _ => none

/-- Prints the timing report. Every number is an exact integer: a bound in nanoseconds or a value of
the proved functions. `veto` is the manager's own account of the veto tests. -/
def printReport (plan : EvaluationPlan) (archive : RunArchive) (veto note : String) : IO Unit := do
  let reward := verifyRun plan archive
  let speedupMilli := certifiedSpeedupMilli plan archive
  let thousandths := toString (speedupMilli % 1000)
  let speedup := s!"{speedupMilli / 1000}.{"".pushn '0' (3 - thousandths.length)}{thousandths}x"
  IO.println "\n=== Certified Timing Report ==="
  let mut idx : Nat := 0
  for (tc, evs) in plan.cases.zip archive.trialEvents do
    let check := match archive.verdicts[idx]? with
      | some v => if v.accept then "accept" else if v.reveal == "ok" then "reject" else s!"reject (reveal {v.reveal})"
      | none => "reject"
    let refLower := (referenceRunsLowerBound plan.clock
      (tc.referenceRuns ++ (archive.postReference[idx]?).getD [])).getD 0
    match evs.filterMap parseReadingLine, evs.getLast? with
    | [r0, r1], some "done" =>
      if refLower > 0 && r0 ≤ r1 then
        IO.println s!"  Case {idx}: reference_lower_ns={refLower}, candidate_upper_ns={plan.clock.upperBound (r1 - r0)}, check={check}"
      else
        IO.println s!"  Case {idx}: no certified measurement (non-positive bound)"
    | [_, _], last =>
      IO.println s!"  Case {idx}: no certified measurement ({last.getD "empty"})"
    | _, last =>
      IO.println s!"  Case {idx}: candidate_upper_ns=unbounded, no stop reading ({last.getD "empty"})"
    idx := idx + 1
  let threshold :=
    if plan.rule == "deadline" then s!"every case within {plan.deadlineNs} ns"
    else if plan.speedupDen == 1 then s!"{plan.speedupNum}x"
    else s!"{plan.speedupNum}/{plan.speedupDen}x"
  -- Both labels carry the certified value: report consumers read the first.
  IO.println s!"  Geomean speedup:      {speedup}"
  IO.println s!"  Certified speedup:    {speedup}"
  IO.println s!"  Threshold:            {threshold}"
  IO.println s!"  Veto:                 {veto}"
  if note != "" then
    IO.println s!"  Note:                 {note}"
  if !archive.environmentStable plan then
    let met := (plan.envelope :: archive.environment).all plan.declared.meets
    IO.println s!"  Environment:          {if met then "changed during the run" else "declared envelope not met"} (payout withheld)"
  IO.println s!"  Certificate:          {archive.certificateLevel}{if archive.filesystemView == "restricted" then "" else s!" (file-system view {archive.filesystemView})"}"
  if archive.isolation == "ok" then
    let verdict := if reward == 1 then "PASS" else "FAIL"
    IO.println s!"  Result:               {verdict} (Lean payout {reward})"
  else
    IO.println s!"  Result:               UNCERTIFIED (isolation absent: {archive.isolation}; Lean payout {reward})"

/-- Writes the archive, prints the report and returns the exit code: 0 iff the payout is 1. -/
def finish (cfg : RunConfig) (plan : EvaluationPlan) (archive : RunArchive) (veto : String)
    (note : String := "") : IO UInt32 := do
  IO.FS.writeFile (System.FilePath.mk cfg.logsDir / "run-archive.json") (toJson archive).compress
  printReport plan archive veto note
  return if verifyRun plan archive == 1 then 0 else 1

/-- Stops before any trial with payout 0: writes the plan without cases and an archive without
records, which `verifyRun` pays 0. -/
def refuse (cfg : RunConfig) (plan : EvaluationPlan) (isolation filesystemView reason : String) :
    IO UInt32 := do
  let plan := { plan with cases := [] }
  IO.FS.writeFile (System.FilePath.mk cfg.logsDir / "evaluation-plan.json") (toJson plan).compress
  finish cfg plan (veto := "not run") (note := s!"refused, {reason}") {
    plan, isolation, filesystemView, referencePhase := {}, trialEvents := [], postReference := []
    postInputs := []
    postManagerDigest := "", checkManagerDigest := "", checkArtifact := "", environment := []
    verdicts := [], vetoTestsPassed := false
  }

/-- Waits until the candidate clock reads `instant` or more and returns that reading. -/
private def waitUntil (instant : Nat) : IO Nat := do
  let mut now := (← clockBoottimeNs).toNat
  while now < instant do
    IO.sleep (clampUInt32 ((instant - now) / 1000000 + 1))
    now := (← clockBoottimeNs).toNat
  return now

/-- Full certified timing workflow executed directly by the compiled native Lean binary. -/
def runWorkflow (cfg : RunConfig) : IO UInt32 := do
  -- Both programs are executed exactly as named: a relative name would be resolved through PATH.
  for (what, program) in [("--python", cfg.python)] ++ (cfg.vetoCmd.toList.take 1).map (("the veto command", ·)) do
    if !(System.FilePath.mk program).isAbsolute then
      IO.eprintln s!"certified timing verifier failed closed: {what} must be an absolute path, got {program}"
      return 2
  -- Step 0: Lock logs directory so unprivileged candidate code cannot read plans or forge archives,
  -- and delete the files of an earlier run, so a run that stops early leaves none behind. Then decide
  -- whether this platform can isolate the worker.
  IO.FS.createDirAll cfg.logsDir
  let absolute (path : String) : IO String := return (← IO.FS.realPath path).toString
  let cfg := { cfg with logsDir := ← absolute cfg.logsDir }
  let logs := System.FilePath.mk cfg.logsDir
  chmod0700 cfg.logsDir
  for entry in ← logs.readDir do
    if ["evaluation-plan.json", "run-archive.json", "veto.log"].contains entry.fileName ||
        ["case-", "reference-", "reveal-"].any (entry.fileName.startsWith ·) then
      IO.FS.removeFile entry.path
  let cfg := { cfg with
    specPath := ← absolute cfg.specPath, appDir := ← absolute cfg.appDir,
    driverPath := ← absolute cfg.driverPath
    childEnv := #["PATH=" ++ (← IO.getEnv "PATH").getD "/usr/local/bin:/usr/bin:/bin"] }
  reapUid unprivilegedUid
  reapUid trustedUid
  let isolation ← match ← isolationCheck cfg.logsDir unprivilegedUid with
    | "ok" => do
      let trusted ← isolationCheck cfg.logsDir trustedUid
      pure (if trusted == "ok" then "ok" else s!"trusted-account-{trusted}")
    | reason => pure reason
  if isolation != "ok" && !cfg.allowUnisolated then
    IO.eprintln s!"certified timing verifier stopped: isolation absent ({isolation}), nothing was run. \
      With --allow-unisolated the run proceeds for development and pays 0."
    return 1
  let filesystemView ← filesystemView unprivilegedUid
  if filesystemView != "restricted" && !cfg.allowTimingOnly then
    IO.eprintln s!"certified timing verifier stopped: the file-system view is not restricted \
      ({filesystemView}), nothing was run. With --allow-timing-only the run proceeds and its \
      certificate is timing only."
    return 1
  let cfg := { cfg with strict := isolation == "ok", restrictView := filesystemView == "restricted" }
  let specSource ← IO.FS.readFile cfg.specPath

  -- Step 1: the driver hashes the artifact and reads the spec's parameters; the manager's own fields
  -- override whatever the driver returned under the same names.
  let boot ← bootId
  let managerFields := Json.mkObj [
    ("candidateClock", toJson s!"boottime:{boot}"),
    ("referenceClock", toJson s!"monotonic:{boot}"),
    ("clockRatePpm", toJson cfg.ratePpm),
    ("clockGranularityNs", toJson (max cfg.granularityFloorNs (← clockGranularityNs).toNat)),
    ("childEnvironment", toJson cfg.childEnv),
    ("allowTimingOnly", toJson cfg.allowTimingOnly),
    ("envelope", toJson (⟨"unreadable", "unreadable", "unreadable", "unreadable", "unreadable"⟩ : EnvReading))]
  let prepared ← runStage cfg PrepareStage #["--prepare", cfg.appDir, (← IO.appPath).toString]
    [("spec", toJson specSource)] prepareTimeoutMs
  let (draft, loaded) ← match prepared with
    | .ok stage => match fromJson? (α := EvaluationPlan) (stage.plan.mergeObj managerFields) with
      | .ok plan => pure ({ plan with cases := [], referenceVersion := "" }, stage.paths)
      | .error reason =>
        IO.eprintln s!"certified timing verifier failed closed: could not decode the draft plan: {reason}"
        return 1
    | .error reason =>
      IO.eprintln s!"certified timing verifier failed closed: prepare stage failed ({reason})"
      return 1
  -- Whatever a trusted process loads or executes later, and the log directory, must be out of the
  -- sandbox account's reach, or a worker could have the manager's side run its bytes.
  let replaceable ← writeProbe (loaded ++ [cfg.logsDir, cfg.driverPath, cfg.python,
    (← IO.appPath).toString, gpuQuery]).toArray unprivilegedUid
  let isolation := if isolation == "ok" && replaceable != "" then s!"writable:{replaceable}" else isolation
  if isolation != "ok" && !cfg.allowUnisolated then
    IO.eprintln s!"certified timing verifier stopped: isolation absent ({isolation}), no submitted code \
      was run. With --allow-unisolated the run proceeds for development and pays 0."
    return 1
  if !isDigest draft.candidateArtifact then
    return ← refuse cfg draft isolation filesystemView draft.candidateArtifact
  IO.FS.writeFile (logs / "evaluation-plan.json") (toJson draft).compress
  -- The envelope read here is the plan's. It precedes the anchor, so the settle period holds no
  -- hardware query and the budget covers none.
  let readEnv := readEnvironment cfg.logsDir cfg.childEnv draft.queryTimeoutMs
  let envelope ← readEnv
  let anchor := (← clockBoottimeNs).toNat
  let draft := { draft with envelope, anchor := some anchor }
  let settleNs := draft.settleMs * 1000000
  let deadline := anchor + settleNs + draft.referenceBudgetMs * 1000000
  let drawn ← waitUntil (anchor + settleNs)

  -- Step 2: the reference stage draws the cases. Everything whose duration depends on them happens
  -- before the `done` reading, and no worker exists before the instant fixed from the anchor.
  let stage ← match ← runStage cfg ReferenceStage #["--reference"] [("spec", toJson specSource)]
      ((deadline - drawn) / 1000000) #[] (logs / "reference-").toString with
    | .ok stage => pure stage
    | .error "timeout" =>
      return ← refuse cfg draft isolation filesystemView
        s!"the reference phase exceeded its budget of {draft.referenceBudgetMs} ms"
    | .error reason =>
      IO.eprintln s!"certified timing verifier failed closed: clean reference failed ({reason})"
      return 1
  if stage.payloads.length != stage.cases.length then
    IO.eprintln "certified timing verifier failed closed: reference stage returned mismatched cases"
    return 1
  let plan := { draft with cases := stage.cases, referenceVersion := stage.referenceVersion }
  let mut index := 0
  for payload in stage.payloads do
    IO.FS.writeFile (logs / s!"case-{index}.json") payload
    index := index + 1
  IO.FS.writeFile (logs / "evaluation-plan.json") (toJson plan).compress
  let done := (← clockBoottimeNs).toNat
  if done > deadline then
    return ← refuse cfg draft isolation filesystemView
      s!"the reference phase exceeded its budget of {draft.referenceBudgetMs} ms"
  -- The reading that ends the phase is taken inside the wait, so the budget covers no hardware query.
  let mut environment := [← readEnv]
  let release ← waitUntil (deadline + settleNs)
  let referencePhase : ReferencePhase := { done := some done, release := some release }

  let mut trialEvents : List (List String) := []
  let mut pending : List Verdict := []
  index := 0
  for (tc, payload) in plan.cases.zip stage.payloads do
    let before ← readEnv
    let (lines, verdict) ← runIsolatedTrial plan cfg stage.workerInit index tc payload
    environment := environment ++ [before, ← readEnv]
    trialEvents := trialEvents ++ [lines]
    pending := pending ++ [verdict]
    index := index + 1

  let beforePostPass ← readEnv
  let post ← runPostPass cfg plan specSource stage.payloads
  environment := environment ++ [beforePostPass, ← readEnv]
  let (check, verdicts) ← runChecker cfg plan specSource stage.payloads pending

  -- The veto tests run last. While they run, the archive on disk has the veto bit unset and pays 0.
  let archive : RunArchive := {
    plan, isolation, filesystemView, referencePhase, trialEvents, verdicts
    postReference := post.runs, postInputs := post.inputs, postManagerDigest := post.managerDigest
    checkManagerDigest := check.managerDigest, checkArtifact := check.artifact
    environment, vetoTestsPassed := false
  }
  if cfg.vetoCmd.isEmpty then
    return ← finish cfg plan { archive with vetoTestsPassed := true } "none"
  IO.FS.writeFile (logs / "run-archive.json") (toJson archive).compress
  let (status, _) ← runChild cfg.vetoCmd cfg.childEnv unprivilegedUid cfg.strict cfg.restrictView "" #[]
    (logs / "veto.log").toString 1 (clampUInt64 plan.vetoTimeoutMs)
  finish cfg plan { archive with vetoTestsPassed := status == "ok" }
    (if status == "ok" then "passed" else s!"failed ({status}), output in veto.log")

end CertifiedTiming.Runner
