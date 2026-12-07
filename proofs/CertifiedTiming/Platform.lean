/-!
# Native POSIX Platform FFI (`proofs/c/platform.c`)

Minimal trusted OS bindings statically linked into the compiled `timing-verifier` native binary:
* Monotonic boot-time clock readings (`CLOCK_BOOTTIME` on Linux, `CLOCK_UPTIME_RAW` on macOS)
* Directory locking (`chmod 0700`) so `/logs/verifier` is inaccessible to `nobody`
* Privilege-dropped process execution (`setsid` + `setgroups([])` + `setgid`/`setuid`)
* Unprivileged process reaping (`kill(-1, SIGKILL)` as `nobody`)
* Non-blocking pipe I/O with deadlines and bounded newline reply framing
-/

namespace CertifiedTiming.Platform

opaque WorkerPointed : NonemptyType
def Worker : Type := WorkerPointed.type

instance : Nonempty Worker := WorkerPointed.property

@[extern "ct_clock_boottime_ns"]
opaque clockBoottimeNs : IO UInt64

@[extern "ct_clock_id"]
opaque clockId : IO String

@[extern "ct_chmod_0700"]
opaque chmod0700 (path : @& String) : IO Unit

@[extern "ct_reap_uid"]
opaque reapUid (uid : UInt32) : IO Unit

@[extern "ct_run_unprivileged"]
opaque runUnprivileged (args : @& Array String) (cwd : @& String) (uid : UInt32) : IO UInt32

@[extern "ct_worker_spawn"]
opaque workerSpawn (args : @& Array String) (cwd : @& String) (uid : UInt32) : IO Worker

@[extern "ct_worker_write"]
opaque workerWrite (w : @& Worker) (data : @& String) (timeoutMs : UInt32) : IO Bool

@[extern "ct_worker_read_frame"]
opaque workerReadFrame (w : @& Worker) (maxBytes : UInt32) (timeoutMs : UInt32) (oneByte : Bool) :
    IO (String × String)

@[extern "ct_worker_kill"]
opaque workerKill (w : @& Worker) : IO Unit

end CertifiedTiming.Platform
