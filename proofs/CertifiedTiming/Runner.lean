import CertifiedTiming.Verifier
import CertifiedTiming.Platform
import Lean.Data.Json

/-!
# Native Compiled Task Manager (`timing-verifier run`)

Executes the certified timing workflow directly from compiled Lean -> C -> native machine code:

1. **Preconditions.** Lock the log directory and decide whether the platform isolates the worker.
   Without isolation the run continues for development and the archive pays 0. The resource
   envelope is read here and again after every phase; a recorded change withholds the payout.
2. **Reference phase.** The trusted driver times the reference before any candidate code is
   imported and stores each case payload and reference output in the root-only log directory.
   After the candidate phase it times the reference once more per case. The certified reference
   bound is the minimum over all runs.
3. **Candidate phase.** One fresh sandboxed worker per case, stepped by the proved `nextCommand` /
   `runProtocol` state machine. The case is disclosed strictly after the start reading, the reply
   inside the clock is the SHA-256 commitment to the output, and the output itself is revealed
   after the stop reading, bounded in size and time.
4. **Check.** A trusted checker process, which never loads candidate code, decides each case on the
   revealed bytes. The manager records its verdict per commitment.
5. **Veto.** The task's ordinary test suite runs sandboxed and can only withhold the payout.
6. **Payout.** `verifyRun`, the function proved sound in `Verifier.lean`, evaluated in-process.
-/

namespace CertifiedTiming.Runner
open CertifiedTiming CertifiedTiming.Verifier CertifiedTiming.Platform Lean

def unprivilegedUid : UInt32 := 65534
def readyFrameBytes : UInt32 := 256
/-- A commitment frame is 64 hex digits and a newline. Reading no further leaves the reveal that
follows it in the pipe. -/
def commitmentFrameBytes : UInt32 := 65

/-- Output emitted by `python_driver.py --reference` after timing the clean reference. -/
structure ReferenceStage where
  plan : EvaluationPlan
  workerInit : String
  deriving FromJson

/-- One entry of the output emitted by `python_driver.py --check`. -/
structure CheckResult where
  accept : Bool
  referenceAccept : Bool
  deriving FromJson

def isCommitment (s : String) : Bool :=
  s.length == 64 && s.all fun c => c.isDigit || ('a' ≤ c && c ≤ 'f')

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

private def readGpu : IO String := do
  try
    let out ← IO.Process.output {
      cmd := "/usr/bin/nvidia-smi"
      args := #["--query-gpu=index,power.limit,enforced.power.limit,clocks.max.graphics,clocks.max.memory",
        "--format=csv,noheader"]
    }
    return if out.exitCode == 0 && !(words out.stdout).isEmpty then " ".intercalate (words out.stdout)
      else "unreadable"
  catch _ => return "unreadable"

/-- Reads the resource envelope of this process, which its children inherit. Every source is
readable without extra privilege where the platform exposes it. -/
def readEnvironment : IO EnvReading := do
  let status := (← readWords "/proc/self/status").getD []
  let cpuSet := match status.dropWhile (· ≠ "Cpus_allowed_list:") with
    | _ :: cpus :: _ => cpus
    | _ => "unreadable"
  -- cgroup v2 at this process's own cgroup, then at the mount root, then cgroup v1.
  let own := ((← readWords "/proc/self/cgroup").getD []).findSome? fun line =>
    match line.splitOn "::" with
    | ["0", path] => some path
    | _ => none
  let v2 (file : String) := (own.toList.map fun path => [s!"/sys/fs/cgroup{path}/{file}"]) ++
    [[s!"/sys/fs/cgroup/{file}"]]
  return {
    cpuSet
    cgroupCpuMax := ← firstReadable (v2 "cpu.max" ++
      [["/sys/fs/cgroup/cpu/cpu.cfs_quota_us", "/sys/fs/cgroup/cpu/cpu.cfs_period_us"]])
    cgroupMemoryMax := ← firstReadable (v2 "memory.max" ++
      [["/sys/fs/cgroup/memory/memory.limit_in_bytes"]])
    cpuFrequency := ← readCpuFrequency
    gpu := ← readGpu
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
  vetoCmd : Array String := #[]

/-- Runs one candidate trial under the proved Lean protocol (`nextCommand` / `runProtocol`), with
native C `CLOCK_BOOTTIME` readings, then collects the reveal into `reveal-<index>.bin`. Returns the
transcript and the verdict record with the checker's fields still unset. -/
def runIsolatedTrial (plan : EvaluationPlan) (cfg : RunConfig) (workerInit : String)
    (strict : Bool) (index : Nat) (tc : TestCase) : IO (List String × Verdict) := do
  let task := plan.toTask []
  let logs := System.FilePath.mk cfg.logsDir
  let payload ← IO.FS.readFile (logs / s!"case-{index}.json")
  let mut replies : List PlatformReply := []
  let mut commitment := ""
  let mut reveal := "no-commitment"
  let mut workerOpt : Option Worker := none
  try
    for _ in [:8] do
      let cmd := nextCommand task (runProtocol task [] replies)
      if cmd == .halt then break
      let rep ← match cmd with
        | .issue =>
          pure (PlatformReply.value (ascii tc.nonce))
        | .bind =>
          let w ← workerSpawn #[cfg.python, "-I", cfg.driverPath, "--worker", cfg.appDir] "/tmp"
            unprivilegedUid strict
          workerOpt := some w
          let _ ← workerWrite w (workerInit ++ "\n") 30000
          pure (PlatformReply.value (ascii plan.candidateArtifact))
        | .ready =>
          match workerOpt with
          | some w =>
            let (status, frame) ← workerReadFrame w readyFrameBytes plan.readyTimeoutMs.toUInt32 true
            if status == "frame" && frame == "ready\n" then
              pure PlatformReply.done
            else
              pure (PlatformReply.failed (ascii ("ready-" ++ status)))
          | none => pure (PlatformReply.failed (ascii "no-worker"))
        | .startClock =>
          let t ← clockBoottimeNs
          pure (PlatformReply.reading (ascii plan.candidateClock) t.toNat)
        | .disclose _ =>
          match workerOpt with
          | some w =>
            let ok ← workerWrite w (payload ++ "\n") 10000
            pure (if ok then PlatformReply.done else PlatformReply.failed (ascii "input"))
          | none => pure (PlatformReply.failed (ascii "no-worker"))
        | .receive =>
          match workerOpt with
          | some w =>
            let (status, frame) ← workerReadFrame w commitmentFrameBytes
              plan.replyTimeoutMs.toUInt32 false
            if status == "frame" then
              commitment := (frame.splitOn "\n").headD ""
              pure (PlatformReply.reply (ascii frame))
            else
              pure (PlatformReply.failed (ascii ("reply-" ++ status)))
          | none => pure (PlatformReply.failed (ascii "no-worker"))
        | .stopClock =>
          let t ← clockBoottimeNs
          pure (PlatformReply.reading (ascii plan.candidateClock) t.toNat)
        | .seal =>
          pure PlatformReply.done
        | .halt =>
          pure PlatformReply.broken
      replies := replies ++ [rep]
    if let some w := workerOpt then
      if replies.length == 8 && isCommitment commitment then
        reveal ← workerReveal w (logs / s!"reveal-{index}.bin").toString
          plan.maxRevealBytes.toUInt64 plan.revealTimeoutMs.toUInt32
  finally
    if let some w := workerOpt then
      workerKill w
    reapUid unprivilegedUid
  return (replies.map formatReplyLine,
    { commitment := if isCommitment commitment then commitment else "", reveal,
      accept := false, referenceAccept := false })

/-- Times the reference region once more per case, after the candidate trials. A failed post-pass
records no run, which `verifyRun` pays 0. -/
def runPostPass (cfg : RunConfig) (plan : EvaluationPlan) : IO (List (List ReferenceRun)) := do
  let out ← IO.Process.output {
    cmd := cfg.python
    args := #["-I", cfg.driverPath, "--post", cfg.specPath, cfg.logsDir, toString plan.cases.length]
  }
  match if out.exitCode == 0 then decodeJson out.stdout (List (List ReferenceRun)) else none with
  | some runs => return runs
  | none =>
    IO.eprintln s!"certified timing verifier: reference post-pass failed, payout withheld:\n{out.stderr}"
    return []

/-- Asks the trusted checker for its verdict on every revealed output. A case with no complete
reveal is passed as `-` and rejected. If the checker fails, every case is rejected. -/
def runChecker (cfg : RunConfig) (pending : List Verdict) : IO (List Verdict) := do
  let commitments := pending.map fun v => if v.reveal == "ok" then v.commitment else "-"
  let out ← IO.Process.output {
    cmd := cfg.python
    args := #["-I", cfg.driverPath, "--check", cfg.specPath, cfg.logsDir] ++ commitments.toArray
  }
  let results := (decodeJson out.stdout (List CheckResult)).getD []
  if out.exitCode != 0 || results.length != pending.length then
    IO.eprintln s!"certified timing verifier: checker failed, every case rejected:\n{out.stderr}"
    return pending
  return List.zipWith (fun v r =>
    { v with accept := v.reveal == "ok" && r.accept, referenceAccept := r.referenceAccept })
    pending results

private def parseReadingLine (s : String) : Option Nat :=
  match s.splitOn " " with
  | ["reading", _, ticks] => ticks.toNat?
  | _ => none

private def formatFixed (x : Float) (decimals : Nat) : String :=
  let scale := (10 : Float) ^ decimals.toFloat
  toString ((x * scale).round / scale)

/-- Prints a concise human-readable timing report matching Harbor's expected grep markers. Without
isolation the score is printed as uncertified: `uncertified` is what the same archive would pay had
the platform isolated the worker, shown for development only. -/
def printReport (plan : EvaluationPlan) (trialEvents : List (List String))
    (post : List (List ReferenceRun)) (verdicts : List Verdict) (isolation : String)
    (environmentStable : Bool) (reward uncertified speedupMilli : Nat) : IO Unit := do
  IO.println "\n=== Certified Timing Report ==="
  let mut logSum : Float := 0.0
  let mut measured : Nat := 0
  let mut idx : Nat := 0
  for (tc, evs) in plan.cases.zip trialEvents do
    let check := match verdicts[idx]? with
      | some v => if v.accept then "accept" else if v.reveal == "ok" then "reject" else s!"reject (reveal {v.reveal})"
      | none => "reject"
    let readings := evs.filterMap parseReadingLine
    let refLower := (referenceRunsLowerBound plan.clock (tc.referenceRuns ++ (post[idx]?).getD [])).getD 0
    match readings, evs.getLast? with
    | [r0, r1], some "done" =>
      if refLower > 0 && r0 ≤ r1 then
        let candUpper := plan.clock.upperBound (r1 - r0)
        let effCand := max 1 candUpper
        let speedup := refLower.toFloat / effCand.toFloat
        logSum := logSum + Float.log speedup
        measured := measured + 1
        let refSec := refLower.toFloat / 1e9
        let candSec := effCand.toFloat / 1e9
        IO.println s!"  Case {idx}: reference_lower={formatFixed refSec 4}s, candidate_upper={formatFixed candSec 7}s, speedup={formatFixed speedup 1}x, check={check}"
      else
        IO.println s!"  Case {idx}: no certified measurement (non-positive bound)"
    | _, last =>
      IO.println s!"  Case {idx}: no certified measurement ({last.getD "empty"})"
    idx := idx + 1
  if measured > 0 && measured == plan.cases.length then
    let geomean := Float.exp (logSum / measured.toFloat)
    IO.println s!"  Geomean speedup:      {formatFixed geomean 1}x"
  let threshold :=
    if plan.rule == "deadline" then s!"every case within {formatFixed (plan.deadlineNs.toFloat / 1e9) 4}s"
    else if plan.speedupDen == 1 then s!"{plan.speedupNum}x"
    else s!"{plan.speedupNum}/{plan.speedupDen}x"
  let thousandths := toString (speedupMilli % 1000)
  IO.println s!"  Certified speedup:    {speedupMilli / 1000}.{"".pushn '0' (3 - thousandths.length)}{thousandths}x"
  IO.println s!"  Threshold:            {threshold}"
  if !environmentStable then
    IO.println "  Environment:          changed during the run (payout withheld)"
  if isolation == "ok" then
    let verdict := if reward == 1 then "PASS" else "FAIL"
    IO.println s!"  Result:               {verdict} (Lean payout {reward})"
  else
    IO.println s!"  Result:               UNCERTIFIED (isolation absent: {isolation}; Lean payout {reward}; uncertified score {uncertified})"

/-- Full certified timing workflow executed directly by the compiled native Lean binary. -/
def runWorkflow (cfg : RunConfig) : IO UInt32 := do
  -- The interpreter is executed exactly as named: a relative name would be resolved through PATH.
  if !(System.FilePath.mk cfg.python).isAbsolute then
    IO.eprintln s!"certified timing verifier failed closed: --python must be an absolute path, got {cfg.python}"
    return 2
  -- Step 0: Lock logs directory so unprivileged candidate code cannot read plans or forge archives,
  -- then decide whether this platform can isolate the worker. Without isolation the run continues
  -- for development, but the archive records it and `verifyRun` pays 0.
  IO.FS.createDirAll cfg.logsDir
  let absolute (path : String) : IO String := return (← IO.FS.realPath path).toString
  let cfg := { cfg with
    specPath := ← absolute cfg.specPath, logsDir := ← absolute cfg.logsDir,
    appDir := ← absolute cfg.appDir, driverPath := ← absolute cfg.driverPath }
  chmod0700 cfg.logsDir
  reapUid unprivilegedUid
  let isolation ← isolationCheck cfg.logsDir unprivilegedUid
  let strict := isolation == "ok"

  let boot ← bootId
  let managerFields := Json.mkObj [
    ("candidateClock", toJson s!"boottime:{boot}"),
    ("referenceClock", toJson s!"monotonic:{boot}"),
    ("clockRatePpm", toJson cfg.ratePpm),
    ("clockGranularityNs", toJson (max cfg.granularityFloorNs (← clockGranularityNs).toNat)),
    ("envelope", toJson (← readEnvironment))]
  let selfPath ← IO.appPath

  let reference ← IO.Process.output {
    cmd := cfg.python
    args := #["-I", cfg.driverPath, "--reference", cfg.specPath, cfg.appDir, cfg.logsDir,
      selfPath.toString, managerFields.compress]
  }
  if reference.exitCode != 0 then
    IO.eprintln s!"certified timing verifier failed closed: clean reference failed:\n{reference.stderr}"
    return 1
  let some stage := decodeJson reference.stdout ReferenceStage | do
    IO.eprintln "certified timing verifier failed closed: could not decode reference plan"
    return 1
  let plan := stage.plan
  IO.FS.writeFile (System.FilePath.mk cfg.logsDir / "evaluation-plan.json") (toJson plan).compress
  let afterReference ← readEnvironment

  let mut trialEvents : List (List String) := []
  let mut pending : List Verdict := []
  let mut index := 0
  for tc in plan.cases do
    let (lines, verdict) ← runIsolatedTrial plan cfg stage.workerInit strict index tc
    trialEvents := trialEvents ++ [lines]
    pending := pending ++ [verdict]
    index := index + 1

  let afterTrials ← readEnvironment
  let postReference ← runPostPass cfg plan
  let afterPostPass ← readEnvironment
  let verdicts ← runChecker cfg pending

  let vetoPassed ←
    if cfg.vetoCmd.isEmpty then
      pure true
    else do
      let rc ← runUnprivileged cfg.vetoCmd "/tmp" unprivilegedUid strict
      reapUid unprivilegedUid
      pure (rc == 0)

  let archive : RunArchive := {
    plan, isolation, trialEvents, postReference, verdicts
    environment := [afterReference, afterTrials, afterPostPass]
    vetoTestsPassed := vetoPassed
  }
  IO.FS.writeFile (System.FilePath.mk cfg.logsDir / "run-archive.json") (toJson archive).compress

  let reward := verifyRun plan archive
  printReport plan trialEvents postReference verdicts isolation (archive.environmentStable plan) reward
    (verifyRun plan { archive with isolation := "ok" }) (certifiedSpeedupMilli plan archive)
  return if reward == 1 then 0 else 1

end CertifiedTiming.Runner
