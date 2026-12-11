import CertifiedTiming.Verifier
import CertifiedTiming.Platform
import Lean.Data.Json

/-!
# Native Compiled Task Manager (`timing-verifier run`)

Executes the formally verified timing workflow directly from compiled Lean -> C -> native machine
code, eliminating the separate Python orchestration layer and closing the three runtime gaps
identified in `AUDIT.md`:

1. **No pre-clock case leakage:** during `bind`, the isolated worker receives only `workerInit`
   (spec source + optional dummy warmup). The secret test-case payload is disclosed strictly
   *after* Lean calls `Platform.clockBoottimeNs` (`startClock`).
2. **Unprivileged veto test execution:** the task's ordinary correctness suite executes via
   `Platform.runUnprivileged` as UID `65534` (`nobody`) with `logsDir` locked to `0700`, and all
   `nobody` processes are reaped immediately afterward.
3. **Zero protocol drift:** the live timing loop steps directly over the proved `nextCommand` and
   `runProtocol` state machine and evaluates `verifyRun` directly in-process.
-/

namespace CertifiedTiming.Runner
open CertifiedTiming CertifiedTiming.Verifier CertifiedTiming.Platform Lean

def unprivilegedUid : UInt32 := 65534
def maxReplyUInt32 : UInt32 := 256

/-- Output emitted by `python_driver.py --reference` after timing the clean reference. -/
structure ReferenceStage where
  plan : EvaluationPlan
  payloads : List String
  workerInit : String
  deriving FromJson

/-- Formats a `PlatformReply` into the canonical archive line parsed by `PlatformReply.parse`. -/
def formatReplyLine : PlatformReply → String
  | .value bs => "value " ++ bytesToString (encodeHex bs)
  | .reading clk t => "reading " ++ bytesToString clk ++ " " ++ toString t
  | .done => "done"
  | .reply bs => "reply " ++ bytesToString (encodeHex bs)
  | .failed reason => "failed " ++ bytesToString reason
  | .broken => "broken"

/-- Runs one candidate trial directly under the proved Lean protocol (`nextCommand` / `runProtocol`),
with native C `CLOCK_BOOTTIME` readings and strictly post-clock disclosure of `secretPayload`. -/
def runIsolatedTrial (plan : EvaluationPlan) (driverPath appDir clockId workerInit : String)
    (strict : Bool) (tc : TestCase) (secretPayload : String) : IO (List String) := do
  let task := plan.toTask
  let mut replies : List PlatformReply := []
  let mut lines : List String := []
  let mut workerOpt : Option Worker := none
  try
    for _ in [:8] do
      let cmd := nextCommand task (runProtocol task [] replies)
      if cmd == .halt then break
      let rep ← match cmd with
        | .issue =>
          pure (PlatformReply.value (ascii tc.nonce))
        | .bind =>
          let w ← workerSpawn #["python3", "-I", driverPath, "--worker", appDir] "/tmp" unprivilegedUid strict
          workerOpt := some w
          -- Only static init (spec source + optional dummy warmup). ZERO secret test-case data!
          let _ ← workerWrite w (workerInit ++ "\n") 30000
          pure (PlatformReply.value (ascii plan.candidateArtifact))
        | .ready =>
          match workerOpt with
          | some w =>
            let (status, frame) ← workerReadFrame w maxReplyUInt32 120000 true
            if status == "frame" && frame == "ready\n" then
              pure PlatformReply.done
            else
              pure (PlatformReply.failed (ascii ("ready-" ++ status)))
          | none => pure (PlatformReply.failed (ascii "no-worker"))
        | .startClock =>
          let t ← clockBoottimeNs
          pure (PlatformReply.reading (ascii clockId) t.toNat)
        | .disclose _ =>
          -- Disclose the actual secret test-case payload strictly AFTER startClock!
          match workerOpt with
          | some w =>
            let ok ← workerWrite w (secretPayload ++ "\n") 10000
            pure (if ok then PlatformReply.done else PlatformReply.failed (ascii "input"))
          | none => pure (PlatformReply.failed (ascii "no-worker"))
        | .receive =>
          match workerOpt with
          | some w =>
            let (status, frame) ← workerReadFrame w maxReplyUInt32 60000 false
            if status == "frame" then
              pure (PlatformReply.reply (ascii frame))
            else
              pure (PlatformReply.failed (ascii ("reply-" ++ status)))
          | none => pure (PlatformReply.failed (ascii "no-worker"))
        | .stopClock =>
          let t ← clockBoottimeNs
          pure (PlatformReply.reading (ascii clockId) t.toNat)
        | .seal =>
          pure PlatformReply.done
        | .halt =>
          pure PlatformReply.broken
      replies := replies ++ [rep]
      lines := lines ++ [formatReplyLine rep]
  finally
    if let some w := workerOpt then
      workerKill w
    reapUid unprivilegedUid
  return lines

private def parseReadingLine (s : String) : Option Nat :=
  match s.splitOn " " with
  | ["reading", _, ticks] => ticks.toNat?
  | _ => none

private def formatFixed (x : Float) (decimals : Nat) : String :=
  let scale := (10 : Float) ^ decimals.toFloat
  let rounded := ((x * scale).round / scale)
  let s := toString rounded
  s

/-- Prints a concise human-readable timing report matching Harbor's expected grep markers. Without
isolation the score is printed as uncertified: `uncertified` is what the same archive would pay had
the platform isolated the worker, shown for development only. -/
def printReport (plan : EvaluationPlan) (trialEvents : List (List String)) (isolation : String)
    (reward uncertified : Nat) : IO Unit := do
  IO.println "\n=== Certified Timing Report ==="
  let mut logSum : Float := 0.0
  let mut measured : Nat := 0
  let mut idx : Nat := 0
  for (tc, evs) in plan.cases.zip trialEvents do
    let readings := evs.filterMap parseReadingLine
    let refLower := tc.referenceEndNs - tc.referenceStartNs - 2 * plan.clockErrorBound
    match readings, evs.getLast? with
    | [r0, r1], some "done" =>
      if refLower > 0 && r0 ≤ r1 then
        let candUpper := r1 - r0 + 2 * plan.clockErrorBound
        let effCand := max 1 candUpper
        let speedup := refLower.toFloat / effCand.toFloat
        logSum := logSum + Float.log speedup
        measured := measured + 1
        let refSec := refLower.toFloat / 1e9
        let candSec := effCand.toFloat / 1e9
        IO.println s!"  Case {idx}: reference_lower={formatFixed refSec 4}s, candidate_upper={formatFixed candSec 7}s, speedup={formatFixed speedup 1}x"
      else
        IO.println s!"  Case {idx}: no certified measurement (non-positive bound)"
    | _, last =>
      IO.println s!"  Case {idx}: no certified measurement ({last.getD "empty"})"
    idx := idx + 1
  if measured > 0 && measured == plan.cases.length then
    let geomean := Float.exp (logSum / measured.toFloat)
    IO.println s!"  Geomean speedup:      {formatFixed geomean 1}x"
  let threshold := if plan.batchSize == 1 then toString plan.speedupTarget
    else s!"{plan.speedupTarget}/{plan.batchSize}"
  IO.println s!"  Threshold:            {threshold}x"
  if isolation == "ok" then
    let verdict := if reward == 1 then "PASS" else "FAIL"
    IO.println s!"  Result:               {verdict} (Lean payout {reward})"
  else
    IO.println s!"  Result:               UNCERTIFIED (isolation absent: {isolation}; Lean payout {reward}; uncertified score {uncertified})"

structure RunConfig where
  specPath : String
  logsDir : String := "/logs/verifier"
  appDir : String := "/app"
  driverPath : String := "/verifier/python_driver.py"
  vetoCmd : Array String := #[]

/-- Full certified timing workflow executed directly by the compiled native Lean binary. -/
def runWorkflow (cfg : RunConfig) : IO UInt32 := do
  -- Step 0: Lock logs directory so unprivileged candidate code cannot read plans or forge archives,
  -- then decide whether this platform can isolate the worker. Without isolation the run continues
  -- for development, but the archive records it and `verifyRun` pays 0.
  IO.FS.createDirAll cfg.logsDir
  chmod0700 cfg.logsDir
  reapUid unprivilegedUid
  let isolation ← isolationCheck cfg.logsDir unprivilegedUid
  let strict := isolation == "ok"

  let clkId ← clockId
  let selfPath ← IO.appPath

  -- Step 1: Run clean reference before any candidate code is ever imported or executed
  let refOut ← IO.Process.output {
    cmd := "python3"
    args := #["-I", cfg.driverPath, "--reference", cfg.specPath, cfg.appDir, clkId, selfPath.toString]
  }
  if refOut.exitCode != 0 then
    IO.eprintln s!"certified timing verifier failed closed: clean reference failed:\n{refOut.stderr}"
    return 1

  let some stage := decodeJson refOut.stdout ReferenceStage | do
    IO.eprintln "certified timing verifier failed closed: could not decode reference plan"
    return 1

  if stage.plan.cases.length != stage.payloads.length then
    IO.eprintln "certified timing verifier failed closed: case/payload count mismatch"
    return 1

  -- Step 2: Run ordinary correctness tests strictly UNPRIVILEGED (UID 65534) as a pure veto
  let vetoPassed ←
    if cfg.vetoCmd.isEmpty then
      pure true
    else do
      let rc ← runUnprivileged cfg.vetoCmd "/tmp" unprivilegedUid strict
      reapUid unprivilegedUid
      pure (rc == 0)

  -- Step 3: Commit evaluation-plan.json (inside 0700 logsDir)
  let planPath := System.FilePath.mk cfg.logsDir / "evaluation-plan.json"
  IO.FS.writeFile planPath (toJson stage.plan).compress

  -- Step 4: Execute each case in a fresh isolated unprivileged worker under Lean's proved protocol
  let mut trialEvents : List (List String) := []
  for (tc, payload) in stage.plan.cases.zip stage.payloads do
    let lines ← runIsolatedTrial stage.plan cfg.driverPath cfg.appDir clkId stage.workerInit strict tc payload
    trialEvents := trialEvents ++ [lines]

  -- Step 5: Write run-archive.json and invoke the formally proved `verifyRun` directly in-process
  let archive : RunArchive := {
    plan := stage.plan
    isolation := isolation
    trialEvents := trialEvents
    vetoTestsPassed := vetoPassed
  }
  let archivePath := System.FilePath.mk cfg.logsDir / "run-archive.json"
  IO.FS.writeFile archivePath (toJson archive).compress

  let reward := verifyRun stage.plan archive
  printReport stage.plan trialEvents isolation reward
    (verifyRun stage.plan { archive with isolation := "ok" })
  return if reward == 1 then 0 else 1

end CertifiedTiming.Runner
