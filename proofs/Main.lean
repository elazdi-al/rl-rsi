import CertifiedTiming.Verifier

open CertifiedTiming
open CertifiedTiming.Verifier

/-- CLI entry point for the formally verified timing controller and offline verifier.

Usage:
* `timing-verifier drive <evaluation-plan.json>`
    Runs the formally verified task-manager protocol over stdin/stdout for one case.
* `timing-verifier verify <evaluation-plan.json> <run-archive.json>`
    Verifies a recorded archive against the expected plan and prints the certified reward (`0` or `1`).
-/
def main : List String → IO UInt32
  | ["verify", planPath, archivePath] => do
    let some plan := decodeJson (← IO.FS.readFile planPath) EvaluationPlan |
      IO.println "0"; return 1
    IO.println (verifyArchiveJson plan (← IO.FS.readFile archivePath))
    return 0
  | ["drive", planPath] => do
    let some plan := decodeJson (← IO.FS.readFile planPath) EvaluationPlan | return 1
    let _ ← driveProtocolIO plan.toTask
    return 0
  | _ => do
    IO.eprintln "usage: timing-verifier drive <plan.json> | timing-verifier verify <plan.json> <archive.json>"
    return 2
