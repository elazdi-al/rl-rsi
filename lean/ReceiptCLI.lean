import TimingComparison.Harbor

open TimingComparison.Harbor

def main : List String → IO UInt32
  | ["campaign-grade", expected, archive] => do
    let some p := decode (← IO.FS.readFile expected) Plan | IO.println "0"; return 1
    IO.println (gradeFiles p (← IO.FS.readFile archive))
    return 0
  | ["campaign-drive", expected] => do
    let some p := decode (← IO.FS.readFile expected) Plan | return 1
    let _ ← Receipt.driveIO p.task
    return 0
  | args => Receipt.cli args
