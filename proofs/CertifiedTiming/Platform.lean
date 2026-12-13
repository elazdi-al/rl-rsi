/-!
# Native POSIX Platform FFI (`proofs/c/platform.c`)

Minimal trusted OS bindings statically linked into the compiled `timing-verifier` native binary:
* Candidate clock readings (`CLOCK_BOOTTIME`, which counts suspend) and the measured granularity of
  the candidate and reference clocks
* Directory locking (`chmod 0700`) so `/logs/verifier` is inaccessible to `nobody`
* The isolation precondition check (Linux, root, root-only log directory, verified privilege drop,
  effective seccomp filter)
* One environment for every child, constructed by the manager: its list, then `HOME` and `TMPDIR`,
  which name a private working directory that is removed after the child
* The file-system view (Landlock) of every process that runs task code: no process, system or
  control-group state, writes only under `/tmp` and `/dev`
* The check that the sandbox account can replace nothing a trusted process loads
* Sandboxed process execution: no inherited descriptors, `setsid` + `setgroups([])` +
  `setgid`/`setuid` (verified when `strict`), no-new-privileges, and a seccomp filter that fails,
  without killing, sockets outside the local family, CPU-affinity changes, clock setting, namespace
  changes, ptrace, cross-process memory access and perf events
* Unprivileged process reaping (`kill(-1, SIGKILL)` as `nobody`)
* Non-blocking pipe I/O with deadlines, bounded newline reply framing, and a bounded reveal to a file
* One runner for every other child: framed input from the manager, framed output, a deadline
* Random bytes for the per-trial nonce
-/

namespace CertifiedTiming.Platform

opaque WorkerPointed : NonemptyType
def Worker : Type := WorkerPointed.type

instance : Nonempty Worker := WorkerPointed.property

/-- The candidate clock in nanoseconds. A read the kernel refuses raises instead of returning 0. -/
@[extern "ct_clock_boottime_ns"]
opaque clockBoottimeNs : IO UInt64

/-- The larger of the smallest positive steps seen on the candidate and reference clocks. -/
@[extern "ct_clock_granularity_ns"]
opaque clockGranularityNs : IO UInt64

/-- Identifies the boot whose clocks the readings come from. -/
@[extern "ct_boot_id"]
opaque bootId : IO String

/-- The CPUs the calling thread may run on, which every child it starts inherits, as the affinity
call reports them, in the kernel's list format (`0-3,8`). `"unreadable"` where the call fails or
does not exist. -/
@[extern "ct_cpu_set"]
opaque cpuSet : IO String

@[extern "ct_chmod_0700"]
opaque chmod0700 (path : @& String) : IO Unit

/-- `"ok"` iff the platform can isolate the worker; otherwise the name of the missing precondition. -/
@[extern "ct_isolation_check"]
opaque isolationCheck (logsDir : @& String) (uid : UInt32) : IO String

/-- `"restricted"` iff a probe child in the sandbox, under the file-system view, can open neither the
system-wide counters, nor its parent's process entry, nor `/sys`. `"unavailable"` when the kernel
offers no Landlock. Any other result names what failed. -/
@[extern "ct_filesystem_view"]
opaque filesystemView (uid : UInt32) : IO String

/-- `""` iff the account `uid` can replace none of `paths`: it neither owns nor may write any of them
or any directory above them, a sticky directory with another account's entry excepted. Otherwise the
first entry it could replace. -/
@[extern "ct_write_probe"]
opaque writeProbe (paths : @& Array String) (uid : UInt32) : IO String

@[extern "ct_reap_uid"]
opaque reapUid (uid : UInt32) : IO Unit

/-- `nbytes` bytes (at most 64) from the kernel's random generator, as lowercase hex. -/
@[extern "ct_random_hex"]
opaque randomHex (nbytes : UInt32) : IO String

/-- Runs a child to completion or to the deadline and returns `(status, head)`. A frame is an 8-byte
big-endian length followed by that many bytes. The child's whole environment is `env` followed by
`HOME` and `TMPDIR`. It inherits no variable. Both name its working directory, a fresh directory
under `/tmp` that only its account can enter and that is removed after it. With `view` the child
runs under the file-system view, and fails if that cannot be put in force.
* Framed mode (`raw = 0`): the child reads `input` as frame 0 of its stdin, then one frame per
  file of `inputFiles`. Frame 0 of its stdout is returned as `head` (ASCII only) and frame `j ≥ 1` is
  written to `<outPrefix><j-1>.bin`. The child keeps the manager's stderr.
* Raw mode: stdin is `/dev/null` and at most 1 MiB of output goes to the file `outPrefix`. The child is
  complete when it exits itself. Whatever it left running is killed, even if it holds the output.
  With `raw = 1` the output is stdout and stderr together. With `raw = 2` it is stdout alone and
  stderr stays the manager's, so a diagnostic never becomes part of what the manager reads back.
* `status` is `"ok"` iff the child exited 0 before the deadline with well-formed output; otherwise
  `"exit-<n>"`, `"signal"`, `"timeout"`, `"bad-output"` or `"io"`, and `head` is empty.
* `uid = 0` keeps the manager's uid and puts the child in no sandbox, which is for the hardware query
  alone. Any other uid enters the worker sandbox as that uid. -/
@[extern "ct_run_child"]
opaque runChild (args : @& Array String) (env : @& Array String) (uid : UInt32) (strict view : Bool)
    (input : @& String) (inputFiles : @& Array String) (outPrefix : @& String) (raw : UInt8)
    (timeoutMs : UInt64) : IO (String × String)

/-- Starts a worker with the same environment, private working directory and file-system view as
every other child. The directory is removed when the worker is killed. -/
@[extern "ct_worker_spawn"]
opaque workerSpawn (args : @& Array String) (env : @& Array String) (uid : UInt32)
    (strict view : Bool) : IO Worker

@[extern "ct_worker_write"]
opaque workerWrite (w : @& Worker) (data : @& String) (timeoutMs : UInt32) : IO Bool

/-- Reads the worker's output through the first newline, at most `maxBytes`. Returns the status and
the frame: `"frame"`, or `"eof"`, `"limit"`, `"timeout"`, or `"bytes"` when the frame holds a byte
outside ASCII, whose text is then withheld. -/
@[extern "ct_worker_read_frame"]
opaque workerReadFrame (w : @& Worker) (maxBytes : UInt32) (timeoutMs : UInt32) (oneByte : Bool) :
    IO (String × String)

/-- Reads the worker's reveal (8-byte big-endian length, then the bytes) into `path`. Returns `"ok"`,
or `"limit"`, `"timeout"`, `"eof"`, `"io"`. -/
@[extern "ct_worker_reveal"]
opaque workerReveal (w : @& Worker) (path : @& String) (maxBytes : UInt64) (timeoutMs : UInt32) :
    IO String

@[extern "ct_worker_kill"]
opaque workerKill (w : @& Worker) : IO Unit

end CertifiedTiming.Platform
