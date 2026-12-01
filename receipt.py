#!/usr/bin/env python3
"""Record, verify and prove receipts for timed grading.

  receipt.py record POLICY SUBMISSION OUT            run SUBMISSION once, write OUT/{attempt,bundle,bundle.sig}
  receipt.py verify POLICY ATTEMPT BUNDLE SIG TRUST  offline verdict, without the submission
  receipt.py prove POLICY ATTEMPT BUNDLE             kernel-check the verdict, and the soundness theorem if accepted
  receipt.py demo                                    record, verify and prove the three fixture submissions
  receipt.py check                                   checker verdicts on edited copies of the sample bundle

lean/Receipt.lean makes every decision. This script reads the clock, moves bytes, signs, checks
signatures and renders the per-run Lean statement. It never imports submitted code.
"""
import contextlib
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
WORKER_UID = 61234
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


def lean(*args, input=None):
    return subprocess.run([EXE, *map(str, args)], input=input, check=True, capture_output=True).stdout.decode()


def read_frame(fd, seconds, one_byte=False):
    """Bytes up to and including a newline, MAX_FRAME bytes, end of file or the timeout."""
    deadline, buf = time.monotonic() + seconds, b""
    while not buf.endswith(b"\n") and len(buf) < MAX_FRAME:
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([fd], [], [], left)[0]:
            break
        chunk = os.read(fd, 1 if one_byte else MAX_FRAME - len(buf))
        if not chunk:
            break
        buf += chunk
    return buf


def sign(data):
    if not KEY.exists():
        KEY.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", KEY], check=True)
        KEY.chmod(0o600)
    if not TRUST.exists():
        subprocess.run(["openssl", "pkey", "-in", KEY, "-pubout", "-out", TRUST], check=True)
    with tempfile.NamedTemporaryFile() as f:  # openssl signs Ed25519 only from a file
        f.write(data)
        f.flush()
        return subprocess.run(["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", KEY, "-in", f.name],
                              capture_output=True, check=True).stdout


def isolated(work, cmd):
    """The worker may not touch the monitor's files or key, see or signal other processes, or use the network."""
    if sys.platform == "darwin":
        work = os.path.realpath(work)
        return ["sandbox-exec", "-p",
                f'(version 1)(allow default)(deny network*)(deny process-info* (target others))'
                f'(deny signal (target others))(deny file-read* file-write* (subpath "{Path.home()}"))'
                f'(deny file-write*)(allow file-write* (subpath "{work}") (literal "/dev/null"))', *cmd]
    if sys.platform == "linux" and os.geteuid() == 0:
        os.chown(work, WORKER_UID, WORKER_UID)
        return ["unshare", "--net", "setpriv", f"--reuid={WORKER_UID}", f"--regid={WORKER_UID}", "--clear-groups",
                *cmd]
    raise SystemExit("record: cannot isolate the worker here; run on macOS, or as root on Linux")


def stop_worker(worker):
    with contextlib.suppress(ProcessLookupError, PermissionError):  # macOS: EPERM once only zombies remain
        os.killpg(worker.pid, signal.SIGKILL)
    worker.wait()
    if sys.platform == "linux":  # the uid is the monitor's: end its strays and delete its files
        subprocess.run(["pkill", "-KILL", "-U", str(WORKER_UID)])
        subprocess.run(["find", "/tmp", "/var/tmp", "/dev/shm", "-xdev", "-user", str(WORKER_UID), "-delete"],
                       stderr=subprocess.DEVNULL)


def record(policy, submission, out):
    """The attempt and challenge stay in memory until the worker is gone."""
    budget_seconds = int(Path(policy).read_bytes().split()[3]) / 1e9
    artifact = Path(submission).read_bytes()
    digest = hashlib.sha256(artifact).hexdigest().encode()
    nonce = os.urandom(16).hex().encode()
    clock = clock_id()
    attempt = line(MAGIC, b"attempt", nonce, digest, clock)
    challenge = bytes.fromhex(lean("gen", policy, "/dev/stdin", input=attempt))
    out = Path(out)
    out.mkdir(parents=True)
    obs, sealed = [line(b"issue", nonce)], b"abort"
    with tempfile.TemporaryDirectory() as work, open(out / "worker.stderr", "wb") as stderr:
        (Path(work) / "submission.py").write_bytes(artifact)
        worker = subprocess.Popen(isolated(work, [sys.executable, "-I", "submission.py"]), cwd=work, env={},
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr, start_new_session=True)
        try:
            obs.append(line(b"bind", digest))
            read_frame(worker.stdout.fileno(), SETUP_SECONDS, one_byte=True)
            t0 = time.clock_gettime_ns(CLOCK)
            with contextlib.suppress(BrokenPipeError):
                os.write(worker.stdin.fileno(), challenge)
            reply = read_frame(worker.stdout.fileno(), 1 + 2 * budget_seconds)
            t1 = time.clock_gettime_ns(CLOCK)
            obs += [line(b"start", clock, str(t0).encode()), line(b"disclose", challenge.hex().encode()),
                    line(b"receive", reply.hex().encode()), line(b"stop", clock, str(t1).encode())]
            sealed = b"ok"
        except BaseException as e:
            print(f"infrastructure failure, sealing as abort: {e!r}", file=sys.stderr)
        finally:
            stop_worker(worker)
    bundle = line(MAGIC, b"bundle") + b"".join(obs) + line(b"seal", sealed)
    sig = sign(bundle)
    (out / "attempt").write_bytes(attempt)
    (out / "bundle").write_bytes(bundle)
    (out / "bundle.sig").write_bytes(sig)
    print(out)


def verify(policy, attempt, bundle, sig, trust):
    names = ("policy", "attempt", "bundle", "bundle.sig", "trust.pem")
    files = {n: Path(p).read_bytes() for n, p in zip(names, (policy, attempt, bundle, sig, trust))}
    with tempfile.TemporaryDirectory() as d:
        for n, b in files.items():
            (Path(d) / n).write_bytes(b)
        signed = subprocess.run(["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", "trust.pem", "-rawin",
                                 "-in", "bundle", "-sigfile", "bundle.sig"], cwd=d, capture_output=True).returncode == 0
        checked = json.loads(lean(f"{d}/policy", f"{d}/attempt", f"{d}/bundle"))
    verdict = checked["verdict"] if signed else "infrastructure_invalid"
    return {
        "verdict": verdict,
        "reward": int(verdict == "accepted"),
        "claim": (f"ticks of clock {checked['clock']} from first disclosure of the input to receipt of the "
                  f"complete reply <= charge <= budget, and the reply is correct for task {checked['task']}")
        if verdict == "accepted" else None,
        "charge": checked["charge"], "budget": checked["budget"], "allowance": checked["allowance"],
        "unit": "clock ticks",
        "case": {k: checked[k] for k in ("task", "nonce", "artifact", "clock")},
        "input": checked["input"], "reply": checked["reply"], "correct": checked["correct"],
        "bundle_sha256": hashlib.sha256(files["bundle"]).hexdigest(),
        "checked": {"signature by trust key (openssl Ed25519)": signed,
                    "Lean verifyBytes (compiled)": checked["verdict"],
                    "bundle canonical": checked["bundle_decoded"]},
        "platform_premises": [
            "Reachable: the monitor followed the controller in lean/Receipt.lean (Step)",
            "decodeBundle bundle = some w.obs: only the monitor holds the signing key and it signs its own record",
            "ClockLaw: every reading on the attempt's clock is within the allowance of the true time",
            "bind: the artifact digest is SHA-256 of the bytes the worker ran",
            "isolation: before disclosure the worker learns nothing about the nonce, and it cannot reach the key,"
            " the monitor's files or other processes",
        ],
    }


def lean_bytes(b):
    return "[" + ", ".join(map(str, b)) + "]"


def prove(policy, attempt, bundle):
    p, a, b = (Path(f).read_bytes() for f in (policy, attempt, bundle))
    with tempfile.TemporaryDirectory() as d:
        for n, data in (("policy", p), ("attempt", a), ("bundle", b)):
            (Path(d) / n).write_bytes(data)
        c = json.loads(lean(f"{d}/policy", f"{d}/attempt", f"{d}/bundle"))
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
                f"    {lean_bytes(bytes.fromhex(c['reply']))} [] {t0} {t1 - t0}\n"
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
    _, _, start, _, receive, stop, seal = lines[1:]
    clock, t0, t1 = start.split()[1], int(start.split()[2]), int(stop.split()[2])
    _, _, _, budget, allowance = policy.read_text().split()
    edge = t0 + int(budget) - 2 * int(allowance)
    at = lambda i, new: "".join(lines[:i] + [new] + lines[i + 1:])
    invalid = "infrastructure_invalid"
    cases = [
        ("sample", "".join(lines), "accepted"),
        ("wrong reply", at(5, f"receive {b'2 2\n'.hex()}\n"), "candidate_failed"),
        ("charge equals budget", at(6, f"stop {clock} {edge}\n"), "accepted"),
        ("one tick over budget", at(6, f"stop {clock} {edge + 1}\n"), "candidate_failed"),
        ("reversed readings", at(6, f"stop {clock} {t0 - 1}\n"), invalid),
        ("stop on another clock", at(6, f"stop other-clock {t1}\n"), invalid),
        ("another attempt's nonce", at(1, f"issue {'00' * 16}\n"), invalid),
        ("another artifact", at(2, f"bind {'00' * 32}\n"), invalid),
        ("another input", at(4, f"disclose {b'15\n'.hex()}\n"), invalid),
        ("unsealed", "".join(lines[:-1]), invalid),
        ("aborted", at(7, "seal abort\n"), invalid),
        ("reply received twice", "".join(lines[:6] + [receive] + lines[6:]), invalid),
        ("uppercase hex", at(5, "receive " + receive.split()[1].upper() + "\n"), invalid),
        ("leading zero", at(6, f"stop {clock} 0{t1}\n"), invalid),
        ("trailing space", at(7, seal[:-1] + " \n"), invalid),
        ("no final newline", "".join(lines)[:-1], invalid),
    ]
    failures = 0
    with tempfile.TemporaryDirectory() as d:
        for name, text, expected in cases:
            (Path(d) / "bundle").write_text(text)
            got = json.loads(lean(policy, sample / "attempt", Path(d) / "bundle"))["verdict"]
            failures += got != expected
            print(f"{'ok ' if got == expected else 'BAD'} {name:24} {got}")
        (Path(d) / "bundle").write_text(at(6, f"stop {clock} {t1 - 1}\n"))
        got = verify(policy, sample / "attempt", Path(d) / "bundle", sample / "bundle.sig",
                     ROOT / "fixtures/factor/trust.pem")["verdict"]
        failures += got != invalid
        print(f"{'ok ' if got == invalid else 'BAD'} {'signature mismatch':24} {got}")
        forged = (sample / "attempt").read_text().replace(clock, 'x","verdict":"accepted","z":"')
        (Path(d) / "attempt").write_text(forged)
        got = verify(policy, Path(d) / "attempt", sample / "bundle", sample / "bundle.sig",
                     ROOT / "fixtures/factor/trust.pem")
        failures += got["reward"] != 0
        print(f"{'ok ' if got['reward'] == 0 else 'BAD'} {'quote in attempt clock':24} {got['verdict']}")
    return failures == 0


def demo():
    base = ROOT / "runs/receipts" / time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    policy = ROOT / "fixtures/factor/policy"
    me = [sys.executable, __file__]
    for name in ("honest", "late", "wrong"):
        out = base / name
        subprocess.run([*me, "record", policy, ROOT / f"fixtures/factor/{name}.py", out], check=True,
                       capture_output=True)
        v = json.loads(subprocess.run([*me, "verify", policy, out / "attempt", out / "bundle", out / "bundle.sig",
                                       TRUST], check=True, capture_output=True, text=True).stdout)
        k = json.loads(subprocess.run([*me, "prove", policy, out / "attempt", out / "bundle"],
                                      capture_output=True, text=True).stdout)
        report = (out / "worker.stderr").read_text().strip() or "-"
        print(f"{name:7} {v['verdict']:17} charge {v['charge']:>9} ns of {v['budget']}  correct {v['correct']}  "
              f"kernel {k['kernel_checked']}  worker says {report}  {out}")


if __name__ == "__main__":
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "verify":
        print(json.dumps(verify(*args), indent=1))
    elif cmd in ("prove", "check"):
        sys.exit(0 if {"prove": prove, "check": check}[cmd](*args) else 1)
    else:
        {"record": record, "demo": demo}[cmd](*args)
