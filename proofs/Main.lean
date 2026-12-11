import CertifiedTiming.Verifier
import CertifiedTiming.Runner

open CertifiedTiming
open CertifiedTiming.Verifier
open CertifiedTiming.Runner

private def parseRunArgs (args : List String) (cfg : RunConfig) : Option RunConfig :=
  match args with
  | [] => some cfg
  | "--" :: rest => some { cfg with vetoCmd := rest.toArray }
  | "--logs-dir" :: v :: rest => parseRunArgs rest { cfg with logsDir := v }
  | "--app-dir" :: v :: rest => parseRunArgs rest { cfg with appDir := v }
  | "--driver" :: v :: rest => parseRunArgs rest { cfg with driverPath := v }
  | "--rate-ppm" :: v :: rest => v.toNat?.bind fun n => parseRunArgs rest { cfg with ratePpm := n }
  | "--granularity-floor-ns" :: v :: rest =>
    v.toNat?.bind fun n => parseRunArgs rest { cfg with granularityFloorNs := n }
  | other => some { cfg with vetoCmd := other.toArray }

/-- CLI entry point for the compiled native Lean timing verifier.

Usage:
* `timing-verifier run <timing_spec.py> [--logs-dir DIR] [--app-dir DIR] [--driver PATH] [-- <veto cmd...>]`
    Executes the full certified timing workflow (clean reference, unprivileged veto tests,
    post-clock isolated workers, and proved Lean payout verification).
* `timing-verifier verify <evaluation-plan.json> <run-archive.json>`
    Verifies a recorded archive offline against the expected plan and prints `0` or `1`.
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
      IO.eprintln "usage: timing-verifier run <timing_spec.py> [--logs-dir DIR] [--app-dir DIR] [--driver PATH] [-- <veto cmd...>]"
      return 2
  | ["verify", planPath, archivePath] => do
    let some plan := decodeJson (← IO.FS.readFile planPath) EvaluationPlan |
      IO.println "0"; return 1
    IO.println (verifyArchiveJson plan (← IO.FS.readFile archivePath))
    return 0
  | ["drive", planPath] => do
    let some plan := decodeJson (← IO.FS.readFile planPath) EvaluationPlan | return 1
    let _ ← driveProtocolIO (plan.toTask [])
    return 0
  | _ => do
    IO.eprintln "usage: timing-verifier run <spec.py> [...] | verify <plan.json> <archive.json> | drive <plan.json>"
    return 2
