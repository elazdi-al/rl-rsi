#!/usr/bin/env python3
"""Record, verify and prove receipts for timed grading.

  receipt.py record POLICY SUBMISSION OUT            run SUBMISSION once, write OUT/{attempt,bundle,bundle.sig}
  receipt.py verify POLICY ATTEMPT BUNDLE SIG TRUST  offline verdict, without the submission
  receipt.py prove POLICY ATTEMPT BUNDLE             kernel-check the verdict, and the soundness theorem if accepted
  receipt.py demo                                    record, verify and prove every fixture and failure mode
  receipt.py check                                   checker verdicts on edited copies of the sample bundle

lean/Receipt.lean makes every decision. `receipt drive` asks for one effect at a time, and this script
performs it and reports what happened. It also signs, checks signatures and renders the per-run Lean
statement. It never imports submitted code.
"""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import select
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LEAN = ROOT / "lean"
EXE = LEAN / ".lake/build/bin/receipt"
KEY = Path.home() / ".config/rl-rsi/monitor.pem"
TRUST = KEY.with_name("monitor.pub.pem")
MAGIC = b"rl-rsi-receipt/1"
MAX_FRAME = 256
SETUP_SECONDS = 10
WORKER_UIDS = range(61234, 61234 + 64)
STANDARD_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}

if sys.platform == "linux":
    CLOCK, CLOCK_KIND = time.CLOCK_BOOTTIME, "boottime-ns"  # counts suspend
else:
    CLOCK, CLOCK_KIND = time.CLOCK_MONOTONIC, "monotonic-ns"  # on macOS, counts sleep


def clock_id():
    if sys.platform == "linux":
        boot = Path("/proc/sys/kernel/random/boot_id").read_text()
    else:
        boot = subprocess.check_output(["sysctl", "-n", "kern.bootsessionuuid"], text=True)
    return f"{CLOCK_KIND}:{boot.strip()}".encode()


def line(*words):
    return b" ".join(words) + b"\n"


def lean(*args):
    return subprocess.run([EXE, *map(str, args)], check=True, capture_output=True).stdout.decode()


def read_frame(fd, seconds, one_byte=False):
    """The bytes through the first newline, and why reading ended: frame, eof, limit or timeout."""
    deadline, buf = time.monotonic() + seconds, b""
    while b"\n" not in buf:
        if len(buf) >= MAX_FRAME:
            return buf, b"limit"
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([fd], [], [], left)[0]:
            return buf, b"timeout"
        chunk = os.read(fd, 1 if one_byte else MAX_FRAME - len(buf))
        if not chunk:
            return buf, b"eof"
        buf += chunk
    return buf[:buf.index(b"\n") + 1], b"frame"


def keys(root, public_name="monitor.pub"):
    """Publish complete keys atomically, including on concurrent first use."""
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    key, pub = root / "monitor.pem", root / public_name
    with (root / "key.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for dest, cmd in ((key, ["genpkey", "-algorithm", "ed25519"]),
                          (pub, ["pkey", "-in", key, "-pubout"])):
            if not dest.exists():
                with tempfile.NamedTemporaryFile(dir=root) as tmp:
                    subprocess.run(["openssl", *cmd, "-out", tmp.name], check=True)
                    os.link(tmp.name, dest)
    return key, pub


def ed25519(key, data, sig=None):
    """Sign exact bytes, or raise CalledProcessError if their signature fails."""
    with tempfile.TemporaryDirectory() as tmp:
        msg = Path(tmp) / "message"
        msg.write_bytes(data)
        cmd = ["openssl", "pkeyutl", "-rawin", "-inkey", key, "-in", msg]
        if sig is None:
            return subprocess.check_output([*cmd, "-sign"])
        signature = Path(tmp) / "signature"
        signature.write_bytes(sig)
        subprocess.run([*cmd, "-verify", "-pubin", "-sigfile", signature], check=True, capture_output=True)


def scrub(uid):
    """End every process of UID, atomically with respect to fork, then delete its files."""
    subprocess.run(["setpriv", f"--reuid={uid}", f"--regid={uid}", "--clear-groups", sys.executable, "-Ic",
                    "import os, signal\ntry: os.kill(-1, signal.SIGKILL)\nexcept ProcessLookupError: pass"])
    subprocess.run(["find", "/tmp", "/var/tmp", "/dev/shm", "-xdev", "-user", str(uid), "-delete"],
                   stderr=subprocess.DEVNULL)


@contextlib.contextmanager
def sandbox(work):
    """The command prefix that keeps a worker in WORK, away from the network, the monitor's files and key, and
    other processes. On Linux the worker gets a uid no concurrent attempt holds, so cleanup touches only it."""
    if sys.platform == "darwin":
        work = os.path.realpath(work)
        yield ["sandbox-exec", "-p",
               f'(version 1)(allow default)(deny network*)(deny process-info* (target others))'
               f'(deny signal (target others))(deny file-read* file-write* (subpath "{Path.home()}"))'
               f'(deny file-write*)(allow file-write* (subpath "{work}") (literal "/dev/null"))']
        return
    if sys.platform != "linux" or os.geteuid() != 0:
        raise SystemExit("record: cannot isolate the worker here; run on macOS, or as root on Linux")
    for uid in WORKER_UIDS:
        with open(f"/run/rl-rsi-worker-{uid}.lock", "w") as lease:
            try:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            scrub(uid)
            os.chown(work, uid, uid)
            try:
                yield ["unshare", "--net", "setpriv", f"--reuid={uid}", f"--regid={uid}", "--clear-groups"]
            finally:
                scrub(uid)
            return
    raise SystemExit("record: every worker uid is leased")


def stop_worker(worker):
    with contextlib.suppress(ProcessLookupError, PermissionError):  # macOS: EPERM once only zombies remain
        os.killpg(worker.pid, signal.SIGKILL)
    worker.wait()


def record(policy, submission, out):
    """Answers each request of the Lean controller with what happened, then signs the record it emits. The
    attempt stays in memory until the worker is gone."""
    budget_seconds = int(Path(policy).read_bytes().split()[3]) / 1e9
    artifact = Path(submission).read_bytes()
    digest = hashlib.sha256(artifact).hexdigest().encode()
    nonce = os.urandom(16).hex().encode()
    clock = clock_id()
    out = Path(out)
    out.mkdir(parents=True)
    ctrl = subprocess.Popen([EXE, "drive", policy], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    request, worker = [], None
    with tempfile.TemporaryDirectory() as work, sandbox(work) as prefix, open(out / "worker.stderr", "wb") as stderr:

        def perform(effect, arg=b""):
            nonlocal worker
            if effect == b"issue":
                return b"value " + nonce
            if effect == b"bind":
                (Path(work) / "submission.py").write_bytes(artifact)
                worker = subprocess.Popen([*prefix, sys.executable, "-I", "submission.py"], cwd=work, env={},
                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
                                          start_new_session=True)
                return b"value " + digest
            if effect == b"ready":
                got, why = read_frame(worker.stdout.fileno(), SETUP_SECONDS, one_byte=True)
                return b"done" if got == b"ready\n" else b"failed ready-" + (b"mismatch" if why == b"frame" else why)
            if effect in (b"start", b"stop"):
                return b"reading %s %d" % (clock, time.clock_gettime_ns(CLOCK))
            if effect == b"disclose":
                data = bytes.fromhex(arg.decode())
                try:
                    while data:
                        data = data[os.write(worker.stdin.fileno(), data):]
                except BrokenPipeError:
                    return b"failed input"
                return b"done"
            if effect == b"receive":
                got, why = read_frame(worker.stdout.fileno(), 1 + 2 * budget_seconds)
                return b"reply " + got.hex().encode() if why == b"frame" else b"failed reply-" + why
            if effect == b"seal":
                return b"done"
            raise ValueError(f"unknown request {effect!r}")

        try:
            while (request := ctrl.stdout.readline().split()) and request[0] != b"bundle":
                try:
                    result = perform(*request)
                except BaseException as e:
                    print(f"platform failure, the controller will abort: {e!r}", file=sys.stderr)
                    result = b"broken"
                ctrl.stdin.write(result + b"\n")
                ctrl.stdin.flush()
        finally:
            if worker:
                stop_worker(worker)
    ctrl.wait()
    if not request:
        raise SystemExit("record: the controller exited without emitting a record")
    bundle = bytes.fromhex(request[1].decode())
    key, _ = keys(KEY.parent, TRUST.name)
    sig = ed25519(key, bundle)
    (out / "attempt").write_bytes(line(MAGIC, b"attempt", nonce, digest, clock))
    (out / "bundle").write_bytes(bundle)
    (out / "bundle.sig").write_bytes(sig)
    print(out)


def check_snapshot(policy, attempt, bundle):
    with tempfile.TemporaryDirectory() as tmp:
        paths = [Path(tmp) / name for name in ("policy", "attempt", "bundle")]
        for path, data in zip(paths, (policy, attempt, bundle)):
            path.write_bytes(data)
        return json.loads(lean(*paths))


def verify(policy, attempt, bundle, sig, trust):
    data = Path(bundle).read_bytes()
    try:
        ed25519(trust, data, Path(sig).read_bytes())
        signed = True
    except subprocess.CalledProcessError:
        signed = False
    checked = check_snapshot(Path(policy).read_bytes(), Path(attempt).read_bytes(), data)
    verdict = checked["verdict"] if signed else "infrastructure_invalid"
    return {
        "verdict": verdict,
        "reward": int(verdict == "accepted"),
        "claim": (f"ticks of clock {checked['clock']} from first disclosure of the input to receipt of the "
                  f"complete reply <= charge <= budget, and the reply is correct for task {checked['task']}")
        if verdict == "accepted" else None,
        "failure": checked["failure"],
        "charge": checked["charge"], "budget": checked["budget"], "allowance": checked["allowance"],
        "unit": "clock ticks",
        "case": {k: checked[k] for k in ("task", "nonce", "artifact", "clock")},
        "input": checked["input"], "reply": checked["reply"], "correct": checked["correct"],
        "bundle_sha256": hashlib.sha256(data).hexdigest(),
        "checked": {"signature by trust key (openssl Ed25519)": signed,
                    "Lean verifyBytes (compiled)": checked["verdict"],
                    "bundle canonical": checked["bundle_decoded"]},
        "platform_premises": [
            "Reachable: the monitor followed the controller in lean/Receipt.lean (Step); `receipt drive` runs it",
            "decodeBundle bundle = some w.obs: only the monitor holds the signing key and it signs its own record",
            "ClockLaw: every reading on the attempt's clock is within the allowance of the true time",
            "bind: the artifact digest is SHA-256 of the bytes the worker ran",
            "results: `done`, `reply` and `failed` report what the I/O actually did",
            "isolation: before disclosure the worker learns nothing about the nonce, and it cannot reach the key,"
            " the monitor's files or other processes",
        ],
    }


def lean_bytes(b):
    return "[" + ", ".join(map(str, b)) + "]"


def prove(policy, attempt, bundle):
    p, a, b = (Path(f).read_bytes() for f in (policy, attempt, bundle))
    c = check_snapshot(p, a, b)
    verdict = {"accepted": ".accepted", "candidate_failed": ".candidateFailed",
               "infrastructure_invalid": ".infrastructureInvalid"}[c["verdict"]]
    m = None if c["charge"] is None else (
        f"⟨{lean_bytes(bytes.fromhex(c['input']))}, {lean_bytes(bytes.fromhex(c['reply']))}, "
        f"{str(c['correct']).lower()}, {c['charge']}⟩")
    src = (f"import Receipt\nopen Receipt\n\ndef policy : Bytes := {lean_bytes(p)}\n"
           f"def attempt : Bytes := {lean_bytes(a)}\ndef bundle : Bytes := {lean_bytes(b)}\n\n"
           f"theorem verdict_eq : verifyBytes policy attempt bundle = ({verdict}, {'none' if m is None else f'some {m}'}) := by\n"
           f"  decide +kernel\n#print axioms verdict_eq\n")
    if c["verdict"] == "accepted":
        task, clock = c["task"].encode(), c["clock"].encode()
        t0, t1 = (int(l.split()[2]) for l in b.splitlines() if l.split()[0] in (b"start", b"stop"))
        att = (f"⟨{lean_bytes(bytes.fromhex(c['nonce']))}, {lean_bytes(bytes.fromhex(c['artifact']))}, "
               f"{lean_bytes(clock)}⟩")
        src += (f"\ntheorem decoded : decodePolicy policy = some ⟨{lean_bytes(task)}, {c['budget']}, {c['allowance']}⟩ ∧\n"
                f"    decodeAttempt attempt = some {att} := by\n  decide +kernel\n\n"
                f"/-- External premises: the monitor ran the controller (`hr`), the signed bundle is this run's\n"
                f"record (`hauth`), and each reading on the attempt's clock is within the allowance (`hclock`). -/\n"
                f"theorem certified (T : Task) (hT : taskOf {lean_bytes(task)} = some T) (w : World)\n"
                f"    (hr : Reachable T w) (hauth : decodeBundle bundle = some w.obs)\n"
                f"    (hclock : ClockLaw {lean_bytes(clock)} {c['allowance']} w) :\n"
                f"    ∃ i, ideal T w = some i ∧ i.correct = true ∧ i.charge ≤ {c['budget']} ∧\n"
                f"      ({m} : Measurement).Covers i :=\n"
                f"  verifyBytes_sound verdict_eq decoded.1 decoded.2 hT hr hauth hclock\n#print axioms certified\n"
                f"\n/-- Some run satisfies all premises of `certified` at once. -/\n"
                f"theorem satisfiable : ∃ T, taskOf {lean_bytes(task)} = some T ∧ ∃ w, Reachable T w ∧\n"
                f"    decodeBundle bundle = some w.obs ∧ ClockLaw {lean_bytes(clock)} {c['allowance']} w := by\n"
                f"  refine ⟨_, rfl, ?_⟩\n"
                f"  obtain ⟨w, hr, ho, -, hcl, -⟩ := compliant_reachable _ {att}\n"
                f"    {lean_bytes(bytes.fromhex(c['reply']))} [] {t0} {t1 - t0} (by decide +kernel)\n"
                f"  exact ⟨w, hr, by rw [ho]; decide +kernel, fun t r h => by have := hcl t r h; omega⟩\n"
                f"#print axioms satisfiable\n")
    out = Path(bundle).with_name("Run.lean")
    out.write_text(src)
    started = time.monotonic()
    run = subprocess.run(["lake", "env", "lean", out.resolve()], cwd=LEAN, capture_output=True, text=True)
    axioms = {n: (a.split(", ") if a else []) for n, a in
              re.findall(r"'(\w+)' (?:depends on axioms: \[(.*)\]|does not depend on any axioms)", run.stdout)}
    expected = ["verdict_eq"] + (["certified", "satisfiable"] if c["verdict"] == "accepted" else [])
    ok = (run.returncode == 0 and sorted(axioms) == sorted(expected)
          and all(set(a) <= STANDARD_AXIOMS for a in axioms.values()))
    print(json.dumps({"kernel_checked": ok, "verdict": c["verdict"], "file": str(out), "axioms": axioms,
                      "seconds": round(time.monotonic() - started, 2), "lean_output": run.stdout + run.stderr if not ok else None},
                     indent=1))
    return ok


def check():
    sample, policy = ROOT / "fixtures/factor/sample", ROOT / "fixtures/factor/policy"
    lines = (sample / "bundle").read_text().splitlines(keepends=True)
    _, _, _, start, _, receive, stop, seal = lines[1:]
    clock, t0, t1 = start.split()[1], int(start.split()[2]), int(stop.split()[2])
    _, _, _, budget, allowance = policy.read_text().split()
    edge = t0 + int(budget) - 2 * int(allowance)
    at = lambda i, new, ls=lines: "".join(ls[:i] + [new] + ls[i + 1:])
    failed, invalid = "candidate_failed", "infrastructure_invalid"
    cases = [
        ("sample", "".join(lines), "accepted"),
        ("wrong reply", at(6, f"receive {b'2 2\n'.hex()}\n"), failed),
        ("charge equals budget", at(7, f"stop {clock} {edge}\n"), "accepted"),
        ("one tick over budget", at(7, f"stop {clock} {edge + 1}\n"), failed),
        ("reversed readings", at(7, f"stop {clock} {t0 - 1}\n"), invalid),
        ("stop on another clock", at(7, f"stop other-clock {t1}\n"), invalid),
        ("another attempt's nonce", at(1, f"issue {'00' * 16}\n"), invalid),
        ("another artifact", at(2, f"bind {'00' * 32}\n"), invalid),
        ("never ready", "".join(lines[:3] + lines[4:]), invalid),
        ("another input", at(5, f"disclose {b'15\n'.hex()}\n"), invalid),
        ("reply without newline", at(6, f"receive {receive.split()[1][:-2]}\n"), invalid),
        ("unsealed", "".join(lines[:-1]), invalid),
        ("aborted", at(8, "seal abort\n"), invalid),
        ("reply received twice", "".join(lines[:7] + [receive] + lines[7:]), invalid),
        ("failed to become ready", "".join(lines[:3]) + "fail ready-eof\n", failed),
        ("failed to take input", "".join(lines[:5]) + "fail input\n", failed),
        ("failed to reply", "".join(lines[:6]) + "fail reply-timeout\n", failed),
        ("failure after the reply", "".join(lines[:8]) + "fail reply-eof\n", invalid),
        ("failure of another nonce", at(1, f"issue {'00' * 16}\n", lines[:3] + ["fail input\n"]), invalid),
        ("quote in failure reason", "".join(lines[:3]) + 'fail a"b\n', invalid),
        ("uppercase hex", at(6, "receive " + receive.split()[1].upper() + "\n"), invalid),
        ("leading zero", at(7, f"stop {clock} 0{t1}\n"), invalid),
        ("trailing space", at(8, seal[:-1] + " \n"), invalid),
        ("no final newline", "".join(lines)[:-1], invalid),
    ]
    failures = 0
    with tempfile.TemporaryDirectory() as d:
        for name, text, expected in cases:
            (Path(d) / "bundle").write_text(text)
            got = json.loads(lean(policy, sample / "attempt", Path(d) / "bundle"))["verdict"]
            failures += got != expected
            print(f"{'ok ' if got == expected else 'BAD'} {name:25} {got}")
        (Path(d) / "bundle").write_text(at(7, f"stop {clock} {t1 - 1}\n"))
        got = verify(policy, sample / "attempt", Path(d) / "bundle", sample / "bundle.sig",
                     ROOT / "fixtures/factor/trust.pem")["verdict"]
        failures += got != invalid
        print(f"{'ok ' if got == invalid else 'BAD'} {'signature mismatch':25} {got}")
        forged = (sample / "attempt").read_text().replace(clock, 'x","verdict":"accepted","z":"')
        (Path(d) / "attempt").write_text(forged)
        got = verify(policy, Path(d) / "attempt", sample / "bundle", sample / "bundle.sig",
                     ROOT / "fixtures/factor/trust.pem")
        failures += got["reward"] != 0
        print(f"{'ok ' if got['reward'] == 0 else 'BAD'} {'quote in attempt clock':25} {got['verdict']}")
    return failures == 0


def demo():
    """Records every case below while a slow honest job overlaps them, then verifies and kernel-checks each
    receipt. Fails unless every verdict, failure and kernel check is as expected and the jobs overlapped."""
    fixtures = ROOT / "fixtures/factor"
    honest = (fixtures / "honest.py").read_text()
    cases = {  # name: (submission, verdict, failure)
        "honest": (honest, "accepted", None),
        "late": ((fixtures / "late.py").read_text(), "candidate_failed", None),
        "wrong": ((fixtures / "wrong.py").read_text(), "candidate_failed", None),
        "crash": ("raise SystemExit(1)\n", "candidate_failed", "ready-eof"),
        "early": ("import os, time\nos.close(0)\nprint('ready', flush=True)\ntime.sleep(5)\n",
                  "candidate_failed", "input"),
        "partial": ("import sys\nprint('ready', flush=True)\nsys.stdin.readline()\nprint(7, end='', flush=True)\n",
                    "candidate_failed", "reply-eof"),
        "silent": ("import sys, time\nprint('ready', flush=True)\nsys.stdin.readline()\ntime.sleep(5)\n",
                   "candidate_failed", "reply-timeout"),
        "flood": ("import sys\nprint('ready', flush=True)\nsys.stdin.readline()\nprint('7' * 300, flush=True)\n",
                  "candidate_failed", "reply-limit"),
        "overlap": ("import os, time\nmark = f'/tmp/rl-rsi-overlap-{os.getpid()}'\ntry:\n    open(mark, 'w').close()\n"
                    "except OSError:\n    mark = os.path.abspath('mark')\n    open(mark, 'w').close()\ntime.sleep(3)\n"
                    "assert os.path.exists(mark), 'another attempt deleted this file'\n" + honest, "accepted", None),
    }
    base = ROOT / "runs/receipts" / time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    base.mkdir(parents=True)
    policy, me = ROOT / "fixtures/factor/policy", [sys.executable, __file__]
    for name, (source, _, _) in cases.items():
        (base / f"{name}.py").write_text(source)
    record_ = lambda name: [*me, "record", policy, base / f"{name}.py", base / name]
    slow = subprocess.Popen(record_("overlap"), stdout=subprocess.DEVNULL)
    time.sleep(0.5)
    overlapped = 0
    for name in cases:
        if name != "overlap":
            subprocess.run(record_(name), check=True, capture_output=True)
            overlapped += slow.poll() is None
    if slow.wait():
        raise SystemExit("demo: recording the overlapping job failed")
    proving = {name: subprocess.Popen([*me, "prove", policy, base / name / "attempt", base / name / "bundle"],
                                      stdout=subprocess.PIPE, text=True) for name in cases}
    bad = 0
    for name, (_, verdict, failure) in cases.items():
        out = base / name
        v = verify(policy, out / "attempt", out / "bundle", out / "bundle.sig", TRUST)
        k = json.loads(proving[name].communicate()[0])
        ok = (v["verdict"], v["failure"]) == (verdict, failure) and k["kernel_checked"]
        bad += not ok
        report = (out / "worker.stderr").read_text().strip().splitlines()[-1:] or ["-"]
        print(f"{'ok ' if ok else 'BAD'} {name:8} {v['verdict']:17} {v['failure'] or '-':14} "
              f"charge {v['charge'] or '-':>9} of {v['budget']} ns  kernel {k['kernel_checked']}  "
              f"worker says {report[0][:40]}")
    print(f"{'ok ' if overlapped else 'BAD'} overlap  {overlapped} of {len(cases) - 1} attempts finished and were "
          f"cleaned up while the overlap job ran  {base}")
    return bad == 0 and overlapped > 0


if __name__ == "__main__":
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "verify":
        print(json.dumps(verify(*args), indent=1))
    elif cmd in ("prove", "check", "demo"):
        sys.exit(0 if {"prove": prove, "check": check, "demo": demo}[cmd](*args) else 1)
    else:
        record(*args)
