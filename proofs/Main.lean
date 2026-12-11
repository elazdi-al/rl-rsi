import CertifiedTiming.Verifier
import CertifiedTiming.Runner

open CertifiedTiming
open CertifiedTiming.Verifier
open CertifiedTiming.Runner

private def parseRunArgs (args : List String) (cfg : RunConfig) : Option RunConfig :=
  match args with
  | [] => some cfg
  | "--" :: rest => some { cfg with vetoCmd := rest.toArray }
  | "--allow-unisolated" :: rest => parseRunArgs rest { cfg with allowUnisolated := true }
  | "--logs-dir" :: v :: rest => parseRunArgs rest { cfg with logsDir := v }
  | "--app-dir" :: v :: rest => parseRunArgs rest { cfg with appDir := v }
  | "--driver" :: v :: rest => parseRunArgs rest { cfg with driverPath := v }
  | "--python" :: v :: rest => parseRunArgs rest { cfg with python := v }
  | "--rate-ppm" :: v :: rest => v.toNat?.bind fun n => parseRunArgs rest { cfg with ratePpm := n }
  | "--granularity-floor-ns" :: v :: rest =>
    v.toNat?.bind fun n => parseRunArgs rest { cfg with granularityFloorNs := n }
  | _ => none

/-- CLI entry point for the compiled native Lean timing verifier.

Usage:
* `timing-verifier run <timing_spec.py> [--logs-dir DIR] [--app-dir DIR] [--driver PATH]
    [--python ABSOLUTE_PATH] [--rate-ppm N] [--granularity-floor-ns N] [--allow-unisolated]
    [-- <ABSOLUTE_PATH veto cmd...>]`
    Executes the full certified timing workflow (clean reference, isolated workers with post-clock
    disclosure, commit and reveal, trusted check, sandboxed veto tests, proved Lean payout). Exits
    0 iff the certified payout is 1, and 2 on an unknown argument or a relative `--python` or veto
    command. On a platform that does not isolate the worker it stops before running anything, unless
    `--allow-unisolated` asks for a development run that pays 0. Defaults: `/logs/verifier`, `/app`,
    `/verifier/python_driver.py`, `/usr/bin/python3`, 1000 ppm, 1000 ns.
* `timing-verifier verify <evaluation-plan.json> <run-archive.json>`
    Verifies a recorded archive offline against the expected plan. Prints the payout, `0` or `1`,
    on the first line and the certified geometric-mean speedup in thousandths on the second. Exits
    0 iff the payout is 1.
* `timing-verifier drive <evaluation-plan.json>`
    Runs the formally verified protocol state machine over stdin/stdout for one case.
-/
def main : List String → IO UInt32
  | "run" :: specPath :: rest => do
    match parseRunArgs rest { specPath := specPath } with
    | some cfg =>
      try
        runWorkflow cfg
      catch e =>
        IO.eprintln s!"certified timing verifier failed closed: {e}"
        return 1
    | none =>
      IO.eprintln "usage: timing-verifier run <timing_spec.py> [--logs-dir DIR] [--app-dir DIR] [--driver PATH] [--python ABSOLUTE_PATH] [--rate-ppm N] [--granularity-floor-ns N] [--allow-unisolated] [-- <ABSOLUTE_PATH veto cmd...>]"
      return 2
  | ["verify", planPath, archivePath] => do
    let some plan := decodeJson (← IO.FS.readFile planPath) EvaluationPlan |
      IO.println "0"; return 1
    let archiveJson ← IO.FS.readFile archivePath
    let payout := verifyArchiveJson plan archiveJson
    IO.println payout
    let speedup := ((decodeJson archiveJson RunArchive).map (certifiedSpeedupMilli plan)).getD 0
    IO.println s!"certified speedup (thousandths): {speedup}"
    return if payout == 1 then 0 else 1
  | ["drive", planPath] => do
    let some plan := decodeJson (← IO.FS.readFile planPath) EvaluationPlan | return 1
    let _ ← driveProtocolIO (plan.toTask [])
    return 0
  | _ => do
    IO.eprintln "usage: timing-verifier run <spec.py> [...] | verify <plan.json> <archive.json> | drive <plan.json>"
    return 2
