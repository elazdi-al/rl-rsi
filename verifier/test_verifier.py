#!/usr/bin/env python3
"""Minimal, high-signal security and soundness test suite for `timing-verifier`.

Authoritative run, inside Docker (Linux, root, no network: the only setting that can certify a payout):
    python3 verifier/test_verifier.py --docker

Native development run. Without isolation the binary runs only with `--allow-unisolated`, every payout
must be 0 and the report must say UNCERTIFIED; the assertions below then apply to the payout of the same
archive replayed with `isolation` set to `"ok"`. Where the kernel offers no Landlock the binary runs only
with `--allow-timing-only`, and every certificate is timing only:
    python3 -m unittest -v verifier/test_verifier.py
"""

import ctypes
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
VERIFIER_BIN = Path(os.environ.get("TIMING_VERIFIER_BIN", REPO_ROOT / "proofs/.lake/build/bin/timing-verifier"))
DRIVER_PATH = Path(os.environ.get("TIMING_DRIVER", REPO_ROOT / "verifier/python_driver.py"))
ISOLATED = sys.platform == "linux" and os.geteuid() == 0
# Whether the kernel offers Landlock: landlock_create_ruleset(NULL, 0, LANDLOCK_CREATE_RULESET_VERSION).
LANDLOCK = sys.platform == "linux" and ctypes.CDLL(None).syscall(
    ctypes.c_long(444), None, ctypes.c_size_t(0), ctypes.c_uint(1)) >= 1
LEVEL_ARGS = () if LANDLOCK else ("--allow-timing-only",)


def without_landlock() -> None:
    """Runs in a child before exec: from here on landlock_create_ruleset fails with ENOSYS, as on a kernel
    without Landlock. The filter is `if nr == 444 return ERRNO(ENOSYS) else ALLOW`."""
    libc = ctypes.CDLL(None, use_errno=True)
    filter_ = ctypes.create_string_buffer(struct.pack(
        "HBBI" * 4, 0x20, 0, 0, 0, 0x15, 0, 1, 444, 0x06, 0, 0, 0x00050000 | 38, 0x06, 0, 0, 0x7FFF0000))
    program = ctypes.create_string_buffer(struct.pack("HP", 4, ctypes.addressof(filter_)))
    if libc.prctl(38, 1, 0, 0, 0) != 0 or libc.prctl(22, 2, program, 0, 0) != 0:
        os._exit(97)

SLOW_REF_SOURCE = textwrap.dedent("""\
    import time

    class Box:
        def __init__(self, x):
            self.x = x

    def square(box):
        time.sleep(0.015)
        return box.x * box.x
""")

HONEST_CANDIDATE = textwrap.dedent("""\
    class Box:
        def __init__(self, x):
            self.x = x

    def square(b):
        return b.x * b.x
""")

# A worker that takes over its own reply channel: `{body}` runs in place of the driver's commit and reveal,
# with `frame()` computing the real output, `commit(data)` and `reveal(data)` writing the two messages.
HIJACKED_WORKER = """\
import hashlib, os, sys, time, __main__
_region = __main__.run_region

def _hijacked(spec, lib, payload):
    caller = sys._getframe(1).f_locals
    if "disclosed" not in caller:
        return _region(spec, lib, payload)
    fd = caller["reply_fd"]
    frame = lambda: _region(spec, lib, payload)
    commit = lambda data: os.write(fd, hashlib.sha256(caller["nonce"] + data).hexdigest().encode() + b"\\n")
    reveal = lambda data: __main__.write_all(fd, len(data).to_bytes(8, "big") + data)
    {body}
    os._exit(0)

__main__.run_region = _hijacked
"""


class CertifiedVerifierTests(unittest.TestCase):
    def setUp(self) -> None:
        if not VERIFIER_BIN.is_file():
            self.fail(f"missing compiled binary {VERIFIER_BIN} (run: cd proofs && lake build)")
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.app_dir = self.root / "app"
        self.ref_dir = self.root / "ref"
        self.logs_dir = self.root / "logs"
        for d in (self.root, self.app_dir, self.ref_dir):
            d.mkdir(exist_ok=True)
            os.chmod(d, 0o755)  # readable by unprivileged `nobody` workers in Docker
        self.logs_dir.mkdir(exist_ok=True)
        (self.ref_dir / "slowref.py").write_text(SLOW_REF_SOURCE)
        self.spec_path = self._write_spec("timing_spec.py", run_body="return lib.square(box)")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write_spec(self, filename: str, run_body: str, batch_size: int = 3, target: str | None = "10",
                    reference: str = "slowref", extra: str = "") -> Path:
        rule = "" if target is None else f"SPEEDUP_TARGET = {target!r}"
        path = self.root / filename
        path.write_text(textwrap.dedent(f"""\
            import sys
            sys.path.insert(0, {str(self.ref_dir)!r})

            REFERENCE_MODULE = {reference!r}
            CANDIDATE_MODULE = "candidate_pkg"
            {rule}
            BATCH_SIZE = {batch_size}

            def warmup(): return 99
            def cases(): return [1, 2, 3, 4, 5, 6]
            def prepare(lib, x): return lib.Box(x)
            def run(lib, box): {run_body}
        """) + textwrap.dedent(extra))
        os.chmod(path, 0o644)
        return path

    def _run_verifier(self, candidate_source: str, veto_cmd=("true",), spec_path: Path | None = None,
                      extra_args: tuple[str, ...] = (), **popen) -> tuple[int, str]:
        cand_file = self.app_dir / "candidate_pkg.py"
        cand_file.write_text(textwrap.dedent(candidate_source))
        # A same-second rewrite of equal size would otherwise run the previous candidate's cached bytecode.
        shutil.rmtree(self.app_dir / "__pycache__", ignore_errors=True)
        os.chmod(cand_file, 0o644)

        cmd = [
            str(VERIFIER_BIN), "run", str(spec_path or self.spec_path),
            "--logs-dir", str(self.logs_dir),
            "--app-dir", str(self.app_dir),
            "--driver", str(DRIVER_PATH),
            "--python", sys.executable,
            *extra_args,
            *(arg for arg in LEVEL_ARGS if arg not in extra_args),
            *(() if ISOLATED else ("--allow-unisolated",)),
            "--", shutil.which(veto_cmd[0]), *veto_cmd[1:],
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, **popen)
        payout, out = (1 if res.returncode == 0 else 0), res.stdout + res.stderr

        # Every live verdict must match offline Lean replay.
        self.archive = json.loads((self.logs_dir / "run-archive.json").read_text())
        replay, self.speedup_milli = self._replay()
        self.assertEqual(replay, payout, f"offline replay mismatch:\n{out}")
        for label in ("Geomean speedup:      ", "Certified speedup:    "):
            self.assertIn(f"{label}{self.speedup_milli // 1000}.{self.speedup_milli % 1000:03d}x\n", out)
        if ISOLATED:
            self.assertEqual(self.archive["isolation"], "ok", out)
            # The continuous score agrees with the pass/fail rule up to its one-thousandth floor.
            plan = self.archive["plan"]
            target = 1000 * plan["speedupNum"]
            if plan["rule"] == "speedup" and target % plan["speedupDen"] == 0:
                self.assertEqual(payout, int(self.speedup_milli * plan["speedupDen"] >= target > 0), out)
            return payout, out
        self.assertEqual(self.speedup_milli, 0, out)
        self.assertEqual(payout, 0, f"certified payout without isolation:\n{out}")
        self.assertNotEqual(self.archive["isolation"], "ok")
        self.assertIn(f"UNCERTIFIED (isolation absent: {self.archive['isolation']}; Lean payout 0)\n", out)
        return self._replay(isolation="ok")[0], out

    def test_honest_submission_passes(self) -> None:
        payout, out = self._run_verifier(HONEST_CANDIDATE)
        self.assertEqual(payout, 1, out)
        if ISOLATED:
            self.assertGreaterEqual(self.speedup_milli, 10_000, out)
        self.assertEqual(stat.S_IMODE(self.logs_dir.stat().st_mode), 0o700)
        self.assertEqual(self._verdicts(), [("ok", True)] * 2, out)

    def test_clock_model_recorded_and_applied(self) -> None:
        score, out = self._run_verifier(HONEST_CANDIDATE)
        plan = self.archive["plan"]
        self.assertEqual(score, 1, out)
        self.assertEqual(plan["clockRatePpm"], 1000)
        self.assertGreaterEqual(plan["clockGranularityNs"], 1000)
        self.assertTrue(plan["candidateClock"].startswith("boottime:"), plan["candidateClock"])
        self.assertTrue(plan["referenceClock"].startswith("monotonic:"), plan["referenceClock"])

        score, out = self._run_verifier(HONEST_CANDIDATE, extra_args=("--rate-ppm", "1000000"))
        self.assertEqual(score, 0, out)
        score, out = self._run_verifier(HONEST_CANDIDATE, extra_args=("--granularity-floor-ns", "1000000000"))
        self.assertEqual(score, 0, out)
        self.assertEqual(self.archive["plan"]["clockGranularityNs"], 10**9)

    def test_committed_plan_unreadable_by_candidate(self) -> None:
        drop = self.root / "drop"
        drop.mkdir()
        os.chmod(drop, 0o777)
        reader = f"""\
            import pathlib
            got = []
            for name in ("evaluation-plan.json", "case-0.json", "reference-0.bin"):
                try:
                    got.append(pathlib.Path({str(self.logs_dir)!r}, name).read_bytes().decode("latin-1"))
                except PermissionError:
                    got.append("denied")
            pathlib.Path({str(drop / "got")!r}).write_text("|".join(got))
            class Box:
                def __init__(self, x): self.x = x
            def square(b): return b.x * b.x
        """
        self._run_verifier(reader)
        got = (drop / "got").read_text()
        if ISOLATED:
            self.assertEqual(got, "denied|denied|denied")
        else:
            self.assertIn("referenceDigest", got)
        self.assertNotIn("expectedAnswer", (self.logs_dir / "evaluation-plan.json").read_text())

    def test_file_system_view_hides_process_and_system_state(self) -> None:
        drop = self.root / "drop"
        drop.mkdir()
        os.chmod(drop, 0o777)
        state = ("/proc/stat", "/proc/{parent}/stat", "/sys/devices/system/cpu/online", "/proc/self/stat", "/etc/passwd")
        peeking = f"""\
            import os, pathlib
            def _opens(path):
                try:
                    open(path.format(parent=os.getppid())).close()
                except OSError:
                    return False
                return True
            pathlib.Path({str(drop / "seen")!r}).write_text(repr([_opens(path) for path in {state!r}]))
            class Box:
                def __init__(self, x): self.x = x
            def square(b): return b.x * b.x
        """
        # The outputs agree only if the reference process and the worker were given the same view.
        spec = self._write_spec("view_spec.py", extra=f"""
            def _opens(path):
                try:
                    open(path).close()
                except OSError:
                    return False
                return True
        """, run_body=f"return [lib.square(box)] + [_opens(path) for path in {state[::2]!r}]")
        score, out = self._run_verifier(peeking, spec_path=spec)
        self.assertEqual(score, 1, out)
        self.assertEqual(self.archive["filesystemView"], "restricted" if LANDLOCK else "unavailable", out)
        if LANDLOCK:
            self.assertEqual((drop / "seen").read_text(), "[False, False, False, True, True]")

    def test_certificate_is_full_unless_timing_only_is_allowed(self) -> None:
        cand_file = self.app_dir / "candidate_pkg.py"
        cand_file.write_text(HONEST_CANDIDATE)
        os.chmod(cand_file, 0o644)
        blind = dict(preexec_fn=without_landlock) if LANDLOCK else {}
        cmd = [str(VERIFIER_BIN), "run", str(self.spec_path), "--logs-dir", str(self.logs_dir), "--app-dir",
               str(self.app_dir), "--driver", str(DRIVER_PATH), "--python", sys.executable,
               *(() if ISOLATED else ("--allow-unisolated",))]
        res = subprocess.run(cmd, capture_output=True, text=True, **blind)
        self.assertEqual((res.returncode, res.stdout), (1, ""), res.stderr)
        self.assertIn("the file-system view is not restricted (unavailable), nothing was run", res.stderr)
        self.assertEqual(list(self.logs_dir.iterdir()), [])

        score, out = self._run_verifier(HONEST_CANDIDATE, extra_args=("--allow-timing-only",), **blind)
        self.assertEqual(score, 1, out)
        self.assertIn("  Certificate:          timing only (file-system view unavailable)\n", out)
        self.assertEqual((self.archive["plan"]["allowTimingOnly"], self.archive["filesystemView"], self.level),
                         (True, "unavailable", "certificate: timing only"))
        # The same record pays nothing against a plan that does not allow the lower level.
        self.assertEqual(self._replay(plan={**self.archive["plan"], "allowTimingOnly": False}, isolation="ok"), (0, 0))

        if LANDLOCK:
            score, out = self._run_verifier(HONEST_CANDIDATE)
            self.assertEqual(score, 1, out)
            self.assertIn("  Certificate:          full\n", out)
            self.assertEqual((self.archive["plan"]["allowTimingOnly"], self.level), (False, "certificate: full"))
            self.assertEqual(self._replay(filesystemView="unavailable"), (0, 0))
            self.assertEqual(self.level, "certificate: timing only")

    def test_each_process_has_a_private_directory_removed_after_it(self) -> None:
        drop = self.root / "drop"
        drop.mkdir()
        os.chmod(drop, 0o777)
        settling = f"""\
            import os, stat
            _here = os.stat(".")
            open("left-behind", "w").write("state for the next trial")
            with open({str(drop / "homes")!r}, "a") as f:
                print(os.getcwd(), *map(os.path.realpath, (os.environ["HOME"], os.environ["TMPDIR"])), stat.S_IMODE(_here.st_mode),
                      _here.st_uid == os.getuid(), os.listdir("."), file=f)
            class Box:
                def __init__(self, x): self.x = x
            def square(b): return b.x * b.x
        """
        score, out = self._run_verifier(settling)
        self.assertEqual(score, 1, out)
        homes = [line.split(maxsplit=3) for line in (drop / "homes").read_text().splitlines()]
        self.assertEqual(len({home for home, *_ in homes}), 2, homes)
        for cwd, home, tmpdir, rest in homes:
            self.assertEqual((home, tmpdir, rest), (cwd, cwd, "448 True ['left-behind']"))
            self.assertRegex(cwd, r"^(/private)?/tmp/ct-\w{6}$")
            self.assertFalse(os.path.exists(cwd), cwd)

    @unittest.skipUnless(ISOLATED, "the sandbox account exists only under isolation")
    def test_run_stops_when_the_sandbox_account_can_replace_trusted_code(self) -> None:
        cand_file = self.app_dir / "candidate_pkg.py"
        cand_file.write_text(HONEST_CANDIDATE)
        os.chmod(cand_file, 0o644)
        cmd = [str(VERIFIER_BIN), "run", str(self.spec_path), "--logs-dir", str(self.logs_dir), "--app-dir",
               str(self.app_dir), "--driver", str(DRIVER_PATH), "--python", sys.executable]
        module = self.ref_dir / "slowref.py"
        for loosen, replaceable in ((lambda: os.chmod(self.ref_dir, 0o777), self.ref_dir),
                                    (lambda: (os.chmod(self.ref_dir, 0o755), os.chown(module, 65534, 65534)), module)):
            loosen()
            res = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual((res.returncode, res.stdout), (1, ""), res.stderr)
            self.assertIn(f"isolation absent (writable:{replaceable}), no submitted code was run", res.stderr)
            self.assertFalse([p.name for p in self.logs_dir.iterdir() if p.name.startswith(("run-archive", "reveal-"))])

        res = subprocess.run(cmd + ["--allow-unisolated", *LEVEL_ARGS], capture_output=True, text=True)
        self.assertEqual(res.returncode, 1, res.stderr)
        self.assertIn(f"UNCERTIFIED (isolation absent: writable:{module}; Lean payout 0)\n", res.stdout)
        os.chown(module, 0, 0)
        self.assertEqual(subprocess.run(cmd, capture_output=True, text=True).returncode, 0)

    @unittest.skipUnless(ISOLATED, "the accounts exist only under isolation")
    def test_trusted_stages_run_unprivileged_in_the_worker_sandbox(self) -> None:
        drop = self.root / "drop"
        drop.mkdir()
        os.chmod(drop, 0o777)
        # The spec is executed by every stage and by every worker. Each reports who it is and what it can reach.
        spec = self._write_spec("accounts_spec.py", run_body="return lib.square(box)", extra=f"""
            import os, socket
            def _fails(action):
                try:
                    action()
                except OSError as e:
                    return type(e).__name__
            with open(os.path.join({str(drop)!r}, f"{{sys.argv[1]}}-{{os.getpid()}}"), "w") as f:
                print(sys.argv[1], os.getuid(), os.getgid(), os.getgroups(),
                      _fails(lambda: open({str(self.logs_dir / "evaluation-plan.json")!r})),
                      _fails(lambda: socket.socket(socket.AF_INET, socket.SOCK_STREAM)),
                      _fails(lambda: os.sched_setaffinity(0, os.sched_getaffinity(0))), file=f)
        """)
        score, out = self._run_verifier(HONEST_CANDIDATE, spec_path=spec)
        self.assertEqual(score, 1, out)
        confined = "[] PermissionError PermissionError PermissionError"
        self.assertEqual(sorted(path.read_text() for path in drop.iterdir()), sorted(
            [f"--{stage} 65533 65533 {confined}\n" for stage in ("prepare", "reference", "post", "check")]
            + [f"--worker 65534 65534 {confined}\n"] * 2))

    def test_mode_switch_guess_in_timed_run_blocked(self) -> None:
        switching = """\
            import sys
            TIMED = "--worker" in sys.argv
            class Box:
                def __init__(self, x): self.x = x
            def square(b): return 1 if TIMED else b.x * b.x
        """
        honest_in_veto = (
            f"import sys; sys.path.insert(0, {str(self.app_dir)!r}); import candidate_pkg as c; "
            "assert all(c.square(c.Box(x)) == x * x for x in range(9))"
        )
        score, out = self._run_verifier(switching, veto_cmd=(sys.executable, "-I", "-c", honest_in_veto))
        self.assertEqual(score, 0, out)
        self.assertTrue(self.archive["vetoTestsPassed"], out)
        self.assertEqual([v["accept"] for v in self.archive["verdicts"]], [False, False], out)

    def test_tolerant_check_accepts_float_noise(self) -> None:
        tolerant = self._write_spec("tolerant_spec.py", run_body="return lib.square(box)", extra="""
            def encode(output): return repr(float(output)).encode()
            def check(case, reference, candidate): return abs(float(reference) - float(candidate)) <= 1e-6
        """)
        noisy = HONEST_CANDIDATE.replace("return b.x * b.x", "return b.x * b.x + {noise}")
        score, out = self._run_verifier(noisy.format(noise="1e-9"), spec_path=tolerant)
        self.assertEqual(score, 1, out)
        self.assertEqual(self._run_verifier(noisy.format(noise="1e-3"), spec_path=tolerant)[0], 0)
        self.assertEqual(self._run_verifier(noisy.format(noise="1e-9"))[0], 0)

    def _replay(self, plan: dict | None = None, **edits) -> tuple[int, int]:
        """The offline payout and certified speedup in thousandths of the last archive with the given fields
        replaced. With `plan`, that plan is both the expected one and the archive's."""
        plan_path = self.logs_dir / "evaluation-plan.json"
        if plan is not None:
            plan_path, edits["plan"] = self.root / "edited-plan.json", plan
            plan_path.write_text(json.dumps(plan))
        edited = self.root / "edited-archive.json"
        edited.write_text(json.dumps({**self.archive, **edits}))
        res = subprocess.run([str(VERIFIER_BIN), "verify", str(plan_path), str(edited)], capture_output=True, text=True)
        payout, speedup, self.level = res.stdout.splitlines()
        self.assertEqual(res.returncode, 0 if payout == "1" else 1)
        return int(payout), int(speedup.removeprefix("certified speedup (thousandths): "))

    def _verdicts(self) -> list[tuple[str, bool]]:
        return [(v["reveal"], v["accept"]) for v in self.archive["verdicts"]]

    def test_commitment_must_match_reveal(self) -> None:
        mismatch = HONEST_CANDIDATE + HIJACKED_WORKER.format(body='real = frame(); commit(b"other" + real); reveal(real)')
        score, out = self._run_verifier(mismatch)
        self.assertEqual(score, 0, out)
        self.assertEqual(self._verdicts(), [("ok", False)] * 2, out)

    def test_trial_nonce_bound_into_commitment(self) -> None:
        score, out = self._run_verifier(HONEST_CANDIDATE)
        self.assertEqual(score, 1, out)
        verdicts = self.archive["verdicts"]
        nonces = [v["nonce"] for v in verdicts]
        self.assertTrue(all(re.fullmatch(r"[0-9a-f]{64}", nonce) for nonce in nonces), nonces)
        self.assertEqual(len(set(nonces)), len(nonces))
        self.assertEqual(self._replay(verdicts=[{**v, "nonce": nonces[0]} for v in verdicts]), (0, 0))
        self.assertEqual(self._replay(verdicts=[{**v, "nonce": v["nonce"][:-1]} for v in verdicts]), (0, 0))

        unbound = HONEST_CANDIDATE + HIJACKED_WORKER.format(
            body='real = frame(); os.write(fd, hashlib.sha256(real).hexdigest().encode() + b"\\n"); reveal(real)')
        score, out = self._run_verifier(unbound)
        self.assertEqual(score, 0, out)
        self.assertEqual(self._verdicts(), [("ok", False)] * 2, out)
        self.assertFalse(set(nonces) & {v["nonce"] for v in self.archive["verdicts"]})

    def test_artifact_digest_covers_every_file_and_follows_no_link(self) -> None:
        helper, outside, link = self.app_dir / "helper.py", self.root / "outside.py", self.app_dir / "link.py"
        using_helper = HONEST_CANDIDATE.replace("return b.x * b.x", "import helper; return helper.sq(b.x)")

        def digest(helper_source: str, outside_source: str, target: Path = outside) -> str:
            helper.write_text(helper_source)
            outside.write_text(outside_source)
            link.unlink(missing_ok=True)
            link.symlink_to(target)
            score, out = self._run_verifier(using_helper)
            self.assertEqual(score, 1, out)
            self.assertEqual(self.archive["checkArtifact"], self.archive["plan"]["candidateArtifact"])
            return self.archive["plan"]["candidateArtifact"]

        first = digest("def sq(x): return x * x\n", "A = 1\n")
        self.assertNotEqual(first, digest("def sq(x): return x ** 2\n", "A = 1\n"))
        self.assertEqual(first, digest("def sq(x): return x * x\n", "A = 22\n"))
        self.assertNotEqual(first, digest("def sq(x): return x * x\n", "A = 1\n", self.root / "elsewhere.py"))

    def test_empty_or_oversize_artifact_refused(self) -> None:
        tiny = self._write_spec("tiny_spec.py", run_body="return lib.square(box)", extra="MAX_ARTIFACT_BYTES = 8\n")
        empty = self.root / "empty"
        (empty / "sub").mkdir(parents=True)
        for refused in (dict(spec_path=tiny), dict(extra_args=("--app-dir", str(empty)))):
            score, out = self._run_verifier(HONEST_CANDIDATE, **refused)
            self.assertEqual(score, 0, out)
            self.assertIn("refused", out)
            self.assertTrue(self.archive["plan"]["candidateArtifact"].startswith("refused: "), out)
            self.assertEqual((self.archive["plan"]["cases"], self.archive["trialEvents"]), ([], []))
            self.assertFalse(list(self.logs_dir.glob("case-*")))

    def test_reloaded_inputs_are_bound_to_the_plan(self) -> None:
        score, out = self._run_verifier(HONEST_CANDIDATE)
        self.assertEqual(score, 1, out)
        plan, archive = self.archive["plan"], self.archive
        self.assertEqual(archive["postInputs"], [case["input"] for case in plan["cases"]])
        self.assertEqual({archive["postManagerDigest"], archive["checkManagerDigest"]}, {plan["managerDigest"]})
        self.assertEqual(archive["checkArtifact"], plan["candidateArtifact"])
        self.assertEqual([(v["input"], v["reference"]) for v in archive["verdicts"]],
                         [(case["input"], case["referenceDigest"]) for case in plan["cases"]])
        forged = "0" * 64
        for edit in (dict(postInputs=archive["postInputs"][::-1]), dict(postManagerDigest=forged),
                     dict(checkManagerDigest=forged), dict(checkArtifact=forged),
                     dict(verdicts=[{**v, "input": forged} for v in archive["verdicts"]]),
                     dict(verdicts=[{**v, "reference": forged} for v in archive["verdicts"]])):
            self.assertEqual(self._replay(**edit), (0, 0), edit)

    def test_reference_phase_keeps_the_schedule_fixed_from_the_anchor(self) -> None:
        score, out = self._run_verifier(HONEST_CANDIDATE)
        self.assertEqual(score, 1, out)
        phase, plan = self.archive["referencePhase"], self.archive["plan"]
        settle_ns, budget_ns = plan["settleMs"] * 10**6, plan["referenceBudgetMs"] * 10**6
        recorded_by, released_at = plan["anchor"] + settle_ns + budget_ns, plan["anchor"] + 2 * settle_ns + budget_ns
        self.assertGreater(settle_ns, 0)
        self.assertGreater(budget_ns, 10**9)
        self.assertEqual(sorted(phase), ["done", "release"])
        self.assertLess(plan["anchor"] + settle_ns, phase["done"])
        self.assertLessEqual(phase["done"], recorded_by)
        self.assertLessEqual(released_at, phase["release"])
        self.assertLess(phase["release"], released_at + 10**8)
        first_start = next(line for line in self.archive["trialEvents"][0] if line.startswith("reading "))
        self.assertLessEqual(phase["release"], int(first_start.split()[-1]))
        self.assertEqual(self._replay(referencePhase={**phase, "done": recorded_by + 1}), (0, 0))
        self.assertEqual(self._replay(referencePhase={**phase, "release": released_at - 1}), (0, 0))
        for missing in ({"done": phase["done"]}, {"release": phase["release"]}):
            self.assertEqual(self._replay(referencePhase=missing), (0, 0))
        self.assertEqual(self._replay(plan={key: value for key, value in plan.items() if key != "anchor"}), (0, 0))

        for stale in self.logs_dir.glob("reveal-*"):
            stale.unlink()
        short = self._write_spec("short_spec.py", run_body="return lib.square(box)", extra="REFERENCE_BUDGET_MS = 1\n")
        score, out = self._run_verifier(HONEST_CANDIDATE, spec_path=short)
        self.assertEqual(score, 0, out)
        self.assertIn("refused, the reference phase exceeded its budget of 1 ms", out)
        self.assertEqual(self.archive["plan"]["referenceBudgetMs"], 1)
        self.assertEqual((self.archive["plan"]["cases"], self.archive["trialEvents"], self.archive["verdicts"]),
                         ([], [], []))
        # Readings that were never taken are stored as missing, not as zero.
        self.assertEqual(self.archive["referencePhase"], {"done": None, "release": None})
        self.assertFalse(list(self.logs_dir.glob("reveal-*")))

    def test_case_seed_drawn_by_the_driver(self) -> None:
        seeded = self._write_spec("seeded_spec.py", run_body="return lib.square(box)", extra="""
            import random
            def cases(seed):
                assert isinstance(seed, int) and seed.bit_length() > 200
                return random.Random(seed).sample(range(100, 10**9), 6)
        """)

        def drawn(spec: Path) -> tuple[str, list[str]]:
            score, out = self._run_verifier(HONEST_CANDIDATE, spec_path=spec)
            self.assertEqual(score, 1, out)
            return self.archive["plan"]["caseRandomness"], [case["input"] for case in self.archive["plan"]["cases"]]

        first, second = drawn(seeded), drawn(seeded)
        self.assertEqual((first[0], second[0]), ("manager", "manager"))
        self.assertFalse(set(first[1]) & set(second[1]))
        fixed = drawn(self.spec_path)
        self.assertEqual(fixed[0], "spec")
        self.assertEqual(fixed, drawn(self.spec_path))

    def test_checker_timeout_rejects_every_case(self) -> None:
        spec = self._write_spec("slow_check_spec.py", run_body="return lib.square(box)", extra="""
            CHECK_TIMEOUT_MS = 300
            def check(case, reference, candidate):
                import time; time.sleep(2)
                return reference == candidate
        """)
        score, out = self._run_verifier(HONEST_CANDIDATE, spec_path=spec)
        self.assertEqual(score, 0, out)
        self.assertEqual(self.archive["plan"]["checkTimeoutMs"], 300)
        self.assertIn("checker failed (timeout)", out)
        self.assertEqual(self._verdicts(), [("ok", False)] * 2, out)

    def test_work_during_reveal_blocked(self) -> None:
        slow = HONEST_CANDIDATE.replace("return b.x * b.x", "import time; time.sleep(0.015); return b.x * b.x")
        early = slow + HIJACKED_WORKER.format(body='os.write(fd, b"0" * 64 + b"\\n"); reveal(frame())')
        score, out = self._run_verifier(early)
        self.assertEqual(score, 0, out)
        self.assertEqual(self._verdicts(), [("ok", False)] * 2, out)

    def test_late_or_oversize_reveal_blocked(self) -> None:
        impatient = self._write_spec("impatient_spec.py", run_body="return lib.square(box)",
                                     extra="REVEAL_TIMEOUT_MS = 200\n")
        late = HONEST_CANDIDATE + HIJACKED_WORKER.format(body="real = frame(); commit(real); time.sleep(1.0); reveal(real)")
        score, out = self._run_verifier(late, spec_path=impatient)
        self.assertEqual(score, 0, out)
        self.assertEqual(self._verdicts(), [("timeout", False)] * 2, out)

        small = self._write_spec("small_spec.py", run_body="return lib.square(box)", extra="MAX_REVEAL_BYTES = 16\n")
        score, out = self._run_verifier(HONEST_CANDIDATE, spec_path=small)
        self.assertEqual(score, 0, out)
        self.assertEqual(self._verdicts(), [("limit", False)] * 2, out)

    def test_slow_and_wrong_rejected(self) -> None:
        slow = """\
            import time
            class Box:
                def __init__(self, x): self.x = x
            def square(b):
                time.sleep(0.015)
                return b.x * b.x
        """
        wrong = """\
            class Box:
                def __init__(self, x): self.x = x
            def square(b): return b.x + 1
        """
        self.assertEqual(self._run_verifier(slow)[0], 0)
        self.assertEqual(self._run_verifier(wrong)[0], 0)

    def test_rational_targets_are_exact(self) -> None:
        reference_speed = """\
            import time
            class Box:
                def __init__(self, x): self.x = x
            def square(b):
                time.sleep(0.015)
                return b.x * b.x
        """
        half = self._write_spec("half_spec.py", run_body="return lib.square(box)", target="1/2")
        three_halves = self._write_spec("three_halves_spec.py", run_body="return lib.square(box)", target="1.5")
        self.assertEqual(self._run_verifier(reference_speed, spec_path=half)[0], 1)
        self.assertEqual(self._run_verifier(reference_speed, spec_path=three_halves)[0], 0)

    def test_envelope_denies_internet_sockets_only(self) -> None:
        # Honest only if an internet socket fails with an error while local sockets, threads and child
        # processes still work: the filter denies, it does not kill.
        probing = """\
            import os, socket, threading
            def _denied(family):
                try:
                    socket.socket(family, socket.SOCK_STREAM).close()
                except PermissionError:
                    return True
                return False
            socket.socket(socket.AF_UNIX, socket.SOCK_STREAM).close()
            _thread = threading.Thread(target=lambda: None)
            _thread.start()
            _thread.join()
            _child = os.fork()
            if _child == 0:
                os._exit(7)
            assert os.waitpid(_child, 0)[1] >> 8 == 7
            BLOCKED = _denied(socket.AF_INET) and _denied(socket.AF_INET6)
            class Box:
                def __init__(self, x): self.x = x
            def square(b): return b.x * b.x if BLOCKED else -1
        """
        score, out = self._run_verifier(probing)
        self.assertEqual(score, 1 if sys.platform == "linux" else 0, out)

    @unittest.skipUnless(ISOLATED, "the seccomp envelope exists only under isolation")
    def test_envelope_denies_widening_the_cpu_set(self) -> None:
        allowed = sorted(os.sched_getaffinity(0))
        if len(allowed) < 2:
            self.skipTest("needs two CPUs to tell a widened set from the pinned one")
        widening = f"""\
            import os
            try:
                os.sched_setaffinity(0, {allowed!r})
                BLOCKED = False
            except PermissionError:
                BLOCKED = os.sched_getaffinity(0) == {{{allowed[0]}}}
            class Box:
                def __init__(self, x): self.x = x
            def square(b): return b.x * b.x if BLOCKED else -1
        """
        score, out = self._run_verifier(widening, preexec_fn=lambda: os.sched_setaffinity(0, {allowed[0]}))
        self.assertEqual(score, 1, out)
        self.assertEqual(self.archive["plan"]["envelope"]["cpuSet"], str(allowed[0]))

    def test_worker_inherits_no_descriptors(self) -> None:
        drop = self.root / "drop"
        drop.mkdir()
        os.chmod(drop, 0o777)
        secret = self.root / "secret"
        secret.write_text("manager-only")
        os.chmod(secret, 0o600)
        scanning = f"""\
            import os, pathlib
            found = []
            for fd in range(3, 256):
                try:
                    found.append(os.pread(fd, 64, 0).decode("latin-1"))
                except OSError:
                    pass
            pathlib.Path({str(drop / "found")!r}).write_text("|".join(found))
            class Box:
                def __init__(self, x): self.x = x
            def square(b): return b.x * b.x
        """
        with open(secret) as leaked:
            self._run_verifier(scanning, pass_fds=(leaked.fileno(),))
        self.assertNotIn("manager-only", (drop / "found").read_text())

    def test_deadline_rule(self) -> None:
        spec = self._write_spec("deadline_spec.py", run_body="return lib.square(box)", target=None,
                                extra="DEADLINE_NS = 30_000_000\n")
        slow = HONEST_CANDIDATE.replace("return b.x * b.x", "import time; time.sleep(0.015); return b.x * b.x")
        score, out = self._run_verifier(HONEST_CANDIDATE, spec_path=spec)
        self.assertEqual(score, 1, out)
        self.assertEqual((self.archive["plan"]["rule"], self.archive["plan"]["deadlineNs"]), ("deadline", 30_000_000))
        self.assertEqual(self._run_verifier(slow, spec_path=spec)[0], 0)
        self.assertEqual(self._run_verifier(HONEST_CANDIDATE.replace("b.x * b.x", "b.x + 1"), spec_path=spec)[0], 0)

    def test_plan_timeouts_bound_the_worker(self) -> None:
        def stalled(where: str) -> tuple[int, list[str]]:
            spec = self._write_spec(f"{where}_spec.py", run_body="return lib.square(box)",
                                    extra=f"{where.upper()}_TIMEOUT_MS = 200\n")
            sleep = "import time; time.sleep(1.5)"
            source = HONEST_CANDIDATE.replace("return b.x * b.x", f"{sleep}; return b.x * b.x") if where == "reply" \
                else HONEST_CANDIDATE + sleep + "\n"
            score, out = self._run_verifier(source, spec_path=spec)
            self.assertEqual(self.archive["plan"][f"{where}TimeoutMs"], 200)
            self.assertEqual(out.count(f"candidate_upper_ns=unbounded, no stop reading (failed {where}-timeout)\n"), 2, out)
            return score, [events[-1] for events in self.archive["trialEvents"]]

        self.assertEqual(stalled("ready"), (0, ["failed ready-timeout"] * 2))
        # The nonce is drawn after the ready signal: a worker that never gets there has none.
        self.assertEqual([v["nonce"] for v in self.archive["verdicts"]], ["", ""])
        self.assertEqual(stalled("reply"), (0, ["failed reply-timeout"] * 2))
        self.assertTrue(all(len(v["nonce"]) == 64 for v in self.archive["verdicts"]), self.archive["verdicts"])

    def test_plan_limits_above_the_native_range_do_not_wrap(self) -> None:
        patient = self._write_spec("patient_spec.py", run_body="return lib.square(box)", extra="""
            READY_TIMEOUT_MS = REPLY_TIMEOUT_MS = REVEAL_TIMEOUT_MS = 2**32
            MAX_REVEAL_BYTES = 2**64
        """)
        score, out = self._run_verifier(HONEST_CANDIDATE, spec_path=patient)
        self.assertEqual(score, 1, out)
        self.assertEqual(self.archive["plan"]["maxRevealBytes"], 2**64)

    def test_reply_outside_ascii_is_rejected(self) -> None:
        binary = HONEST_CANDIDATE + HIJACKED_WORKER.format(body='os.write(fd, b"\\xff" * 64 + b"\\n"); reveal(frame())')
        score, out = self._run_verifier(binary)
        self.assertEqual(score, 0, out)
        self.assertEqual([events[-1] for events in self.archive["trialEvents"]], ["failed reply-bytes"] * 2)

    def test_plan_needs_two_reference_runs_and_a_positive_granularity(self) -> None:
        once = self._write_spec("once_spec.py", run_body="return lib.square(box)", extra="REFERENCE_REPEATS = 1\n")
        score, out = self._run_verifier(HONEST_CANDIDATE, spec_path=once)
        self.assertEqual(score, 1, out)
        plan = self.archive["plan"]
        self.assertEqual([len(case["referenceRuns"]) for case in plan["cases"]], [2, 2])
        self.assertEqual(self._replay(plan=plan, isolation="ok")[0], 1)
        first, *rest = plan["cases"]
        one_run = {**plan, "cases": [{**first, "referenceRuns": first["referenceRuns"][:1]}, *rest]}
        self.assertEqual(self._replay(plan=one_run, isolation="ok"), (0, 0))
        self.assertEqual(self._replay(plan={**plan, "clockGranularityNs": 0}, isolation="ok"), (0, 0))

    def test_duplicate_draw_is_drawn_again(self) -> None:
        redrawn = self._write_spec("redrawn_spec.py", run_body="return lib.square(box)", extra="""
            REFERENCE_BUDGET_MS = 2000
            _draws = []
            def cases(seed):
                _draws.append(seed)
                return {1: [1, 1, 2, 3, 4, 5], 2: [1, 2, 3, 1, 2, 3]}.get(len(_draws), [1, 2, 3, 4, 5, 6])
        """)
        score, out = self._run_verifier(HONEST_CANDIDATE, spec_path=redrawn)
        self.assertEqual(score, 1, out)
        self.assertEqual(len({case["input"] for case in self.archive["plan"]["cases"]}), 2)

        stuck = self._write_spec("stuck_spec.py", run_body="return lib.square(box)", extra="""
            REFERENCE_BUDGET_MS = 2000
            def cases(seed): return [7, 7, 7, 8, 9, 10]
        """)
        with self.assertRaises(FileNotFoundError):
            self._run_verifier(HONEST_CANDIDATE, spec_path=stuck)
        self.assertEqual(json.loads((self.logs_dir / "evaluation-plan.json").read_text())["cases"], [])

    def test_interpreter_must_be_an_absolute_path(self) -> None:
        res = subprocess.run([str(VERIFIER_BIN), "run", str(self.spec_path), "--logs-dir", str(self.logs_dir),
                              "--python", "python3"], capture_output=True, text=True)
        self.assertEqual(res.returncode, 2, res.stderr)
        self.assertIn("absolute", res.stderr)
        self.assertFalse((self.logs_dir / "run-archive.json").exists())

    def test_reference_noise_spike_cannot_inflate_speedup(self) -> None:
        (self.ref_dir / "spikyref.py").write_text(textwrap.dedent("""\
            import time
            _seen = set()
            class Box:
                def __init__(self, x): self.x = x
            def square(box):
                time.sleep(0.015 if box.x in _seen else 0.06)
                _seen.add(box.x)
                return box.x * box.x
        """))
        reference_speed = """\
            import time
            class Box:
                def __init__(self, x): self.x = x
            def square(b):
                time.sleep(0.015)
                return b.x * b.x
        """
        spec = self._write_spec("spiky_spec.py", run_body="return lib.square(box)", target="2", reference="spikyref")
        payout, out = self._run_verifier(reference_speed, spec_path=spec)
        self.assertEqual(payout, 0, out)

    def test_reference_bound_is_minimum_over_runs_before_and_after_trials(self) -> None:
        (self.ref_dir / "coolingref.py").write_text(textwrap.dedent("""\
            import sys, time
            class Box:
                def __init__(self, x): self.x = x
            def square(box):
                time.sleep(0.015 if "--post" in sys.argv else 0.06)
                return box.x * box.x
        """))
        reference_speed = HONEST_CANDIDATE.replace("return b.x * b.x", "import time; time.sleep(0.015); return b.x * b.x")
        spec = self._write_spec("cooling_spec.py", run_body="return lib.square(box)", target="2", reference="coolingref")
        score, out = self._run_verifier(reference_speed, spec_path=spec)
        self.assertEqual(score, 0, out)

        def span(run: dict) -> int:
            return run["endReading"] - run["startReading"]

        before = [case["referenceRuns"] for case in self.archive["plan"]["cases"]]
        after = self.archive["postReference"]
        self.assertEqual(([len(runs) for runs in before], [len(runs) for runs in after]), ([2, 2], [1, 1]))
        for pre, post in zip(before, after):
            self.assertGreater(min(map(span, pre)), 3 * span(post[0]))

        # Without the faster runs after the trials the same archive would have paid.
        self.assertEqual(self._replay(postReference=[runs[:1] for runs in before])[0], 1 if ISOLATED else 0)
        self.assertEqual(self._replay(postReference=[]), (0, 0))
        self.assertEqual(self._replay(postReference=[[], []]), (0, 0))

    def test_environment_recorded_and_change_withholds_payout(self) -> None:
        score, out = self._run_verifier(HONEST_CANDIDATE)
        self.assertEqual(score, 1, out)
        envelope = self.archive["plan"]["envelope"]
        self.assertEqual(sorted(envelope), ["cgroupCpuMax", "cgroupMemoryMax", "cpuFrequency", "cpuSet", "gpu"])
        readings = self.archive["environment"]
        self.assertEqual(readings, [envelope] * (2 * len(self.archive["plan"]["cases"]) + 3), out)
        if sys.platform == "linux":
            # The affinity call, in the kernel's list format.
            ranges = [part.partition("-") for part in envelope["cpuSet"].split(",")]
            self.assertEqual({cpu for low, _, high in ranges for cpu in range(int(low), int(high or low) + 1)},
                             os.sched_getaffinity(0), envelope["cpuSet"])

        for cpu_set in ("changed", "unreadable"):
            self.assertEqual(self._replay(environment=readings[:-1] + [{**envelope, "cpuSet": cpu_set}]), (0, 0))
        self.assertEqual(self._replay(environment=readings[:-1]), (0, 0))

    def test_declared_envelope_must_be_met(self) -> None:
        score, out = self._run_verifier(HONEST_CANDIDATE)
        self.assertEqual(score, 1, out)
        host = self.archive["plan"]["envelope"]
        self.assertEqual(self.archive["plan"]["declared"], dict.fromkeys(host, ""))

        def declared(**fields: str) -> tuple[int, str]:
            spec = self._write_spec("declared_spec.py", run_body="return lib.square(box)", extra=f"ENVELOPE = {fields!r}\n")
            score, out = self._run_verifier(HONEST_CANDIDATE, spec_path=spec)
            self.assertEqual(self.archive["plan"]["declared"], {**dict.fromkeys(host, ""), **fields})
            return score, out

        self.assertEqual(declared(cpuSet=host["cpuSet"])[0], int(host["cpuSet"] != "unreadable"))
        score, out = declared(cpuSet=host["cpuSet"] + ",4096")
        self.assertEqual(score, 0, out)
        self.assertIn("Environment:          declared envelope not met", out)
        if host["gpu"] == "unreadable":
            self.assertEqual(declared(gpu="unreadable")[0], 0)
        # A field name the manager does not read is a spec error, not an undeclared field.
        with self.assertRaises(FileNotFoundError):
            declared(cpuset=host["cpuSet"])

    def test_reference_and_workers_share_one_environment(self) -> None:
        # A variable of whatever launched the verifier makes this reference four times slower. A copy of the
        # reference must not be paid for it: neither side may see the variable.
        source = textwrap.dedent("""\
            import os, time
            class Box:
                def __init__(self, x): self.x = x
            def square(box):
                time.sleep(0.06 if "LAUNCHER_THREADS" in os.environ else 0.015)
                return box.x * box.x
        """)
        (self.ref_dir / "envref.py").write_text(source)
        launcher = {**os.environ, "LAUNCHER_THREADS": "4"}
        spec = self._write_spec("env_spec.py", run_body="return lib.square(box)", target="2", reference="envref")
        payout, out = self._run_verifier(source, spec_path=spec, env=launcher)
        self.assertEqual(payout, 0, out)
        self.assertEqual(self._verdicts(), [("ok", True)] * 2, out)
        if ISOLATED:
            self.assertLess(self.speedup_milli, 1500, out)
        self.assertEqual(self.archive["plan"]["childEnvironment"], [f"PATH={os.environ['PATH']}"])

        # Outputs that name every variable agree only if both sides were given the same ones.
        view = self._write_spec("view_spec.py", target="1/2", reference="envref", run_body=(
            "import os; return [lib.square(box), sorted(os.environ), os.environ['PATH']]"))
        payout, out = self._run_verifier(source, spec_path=view, env=launcher)
        self.assertEqual(payout, 1, out)

    @unittest.skipUnless(ISOLATED, "changing another process's CPU set needs Linux and root")
    def test_cpu_set_change_during_trials_withholds_payout(self) -> None:
        allowed = sorted(os.sched_getaffinity(0))
        if len(allowed) < 2:
            self.skipTest("needs two CPUs to change the set")
        pid_file = self.root / "manager.pid"
        # The first reveal marks the candidate phase: the manager now waits out the reference budget before it.
        # Every thread of the manager is narrowed: its children inherit the set of the thread that starts them.
        narrowing = subprocess.Popen([sys.executable, "-c", (
            "import os, sys, time\n"
            "for _ in range(6000):\n"
            f"    if os.path.exists({str(self.logs_dir / 'reveal-0.bin')!r}): break\n"
            "    time.sleep(0.01)\n"
            "else: sys.exit(1)\n"
            f"manager = open({str(pid_file)!r}).read()\n"
            f"for thread in os.listdir('/proc/' + manager + '/task'): os.sched_setaffinity(int(thread), {{{allowed[0]}}})"
        )])
        score, out = self._run_verifier("import time; time.sleep(1.0)\n" + HONEST_CANDIDATE,
                                        preexec_fn=lambda: pid_file.write_text(str(os.getpid())))
        self.assertEqual(narrowing.wait(), 0)
        self.assertEqual(score, 0, out)
        self.assertIn("Environment:          changed during the run", out)
        self.assertEqual(self._verdicts(), [("ok", True)] * 2, out)
        envelope = self.archive["plan"]["envelope"]
        self.assertEqual(self.archive["environment"][0], envelope)
        self.assertNotEqual(self.archive["environment"][-1]["cpuSet"], envelope["cpuSet"])
        self.assertEqual(self._replay(environment=[envelope] * len(self.archive["environment"]))[0], 1)

    def test_veto_blocks_payout(self) -> None:
        payout, _ = self._run_verifier(HONEST_CANDIDATE, veto_cmd=("false",))
        self.assertEqual(payout, 0)

    def test_veto_timeout_withholds_payout(self) -> None:
        spec = self._write_spec("veto_spec.py", run_body="return lib.square(box)", extra="VETO_TIMEOUT_MS = 200\n")
        score, out = self._run_verifier(HONEST_CANDIDATE, veto_cmd=("sleep", "20"), spec_path=spec)
        self.assertEqual(score, 0, out)
        self.assertEqual((self.archive["plan"]["vetoTimeoutMs"], self.archive["vetoTestsPassed"]), (200, False))
        self.assertEqual(self._verdicts(), [("ok", True)] * 2, out)

    def test_veto_output_reaches_only_its_log(self) -> None:
        forged = "  Geomean speedup:      9999x\n  Result:               PASS (Lean payout 1)"
        script = f"import sys; print({forged!r}); print({forged!r}, file=sys.stderr); sys.exit(1)"
        score, out = self._run_verifier(HONEST_CANDIDATE, veto_cmd=(sys.executable, "-I", "-c", script))
        self.assertEqual(score, 0, out)
        self.assertNotIn("9999x", out)
        self.assertEqual(out.count("Result:"), 1, out)
        self.assertIn("Veto:                 failed (exit-1)", out)
        self.assertEqual((self.logs_dir / "veto.log").read_text().count(forged), 2)

    def test_veto_runs_last_against_an_archive_that_pays_nothing(self) -> None:
        archive, copy = self.logs_dir / "run-archive.json", self.root / "pre-veto.json"
        # veto.log appears when the veto starts. The veto then waits until the archive of that moment is copied.
        watcher = subprocess.Popen([sys.executable, "-c", (
            "import os, time\n"
            f"while not os.path.exists({str(self.logs_dir / 'veto.log')!r}): time.sleep(0.01)\n"
            f"open({str(copy) + '.part'!r}, 'w').write(open({str(archive)!r}).read())\n"
            f"os.rename({str(copy) + '.part'!r}, {str(copy)!r})"
        )])
        self.addCleanup(watcher.kill)
        veto = (
            "import os, time\n"
            "for _ in range(1000):\n"
            f"    if os.path.exists({str(copy)!r}): break\n"
            "    time.sleep(0.01)\n"
            f"try: open({str(archive)!r}).read(); print('archive: read')\n"
            "except OSError as e: print('archive:', type(e).__name__)"
        )
        score, out = self._run_verifier(HONEST_CANDIDATE, veto_cmd=(sys.executable, "-I", "-c", veto))
        self.assertEqual(score, 1, out)
        self.assertIn("Veto:                 passed", out)
        before = json.loads(copy.read_text())
        self.assertEqual(before, {**self.archive, "vetoTestsPassed": False})
        self.assertEqual(self._replay(**{**before, "isolation": "ok"}), (0, 0))
        if ISOLATED:
            self.assertEqual((self.logs_dir / "veto.log").read_text(), "archive: PermissionError\n")

    def test_veto_leaving_a_process_behind_does_not_stall(self) -> None:
        score, out = self._run_verifier(HONEST_CANDIDATE, veto_cmd=("sh", "-c", "sleep 600 & echo left"), timeout=120)
        self.assertEqual(score, 1, out)
        self.assertEqual((self.logs_dir / "veto.log").read_text(), "left\n")

    def test_command_line_is_strict(self) -> None:
        run = [str(VERIFIER_BIN), "run", str(self.spec_path), "--logs-dir", str(self.logs_dir)]
        for args in (run + ["--", "true"], run + ["--no-such-flag"], run + [shutil.which("true")],
                     [str(VERIFIER_BIN), "verify", "plan.json"], [str(VERIFIER_BIN), "drive", "plan.json"]):
            res = subprocess.run(args, capture_output=True, text=True)
            self.assertEqual(res.returncode, 2, (args, res.stderr))
            self.assertIn("absolute" if "--" in args else "usage", res.stderr)
        self.assertEqual(list(self.logs_dir.iterdir()), [])

    def test_unisolated_run_stops_unless_allowed(self) -> None:
        logs = self.root / "unisolated-logs"
        logs.mkdir()
        for stale in ("evaluation-plan.json", "run-archive.json", "veto.log", "reveal-0.bin"):
            (logs / stale).write_text("stale")
        cand_file = self.app_dir / "candidate_pkg.py"
        cand_file.write_text(HONEST_CANDIDATE)
        os.chmod(cand_file, 0o644)
        # Under root the binary is started as an unprivileged user, which is one way to lack isolation.
        drop = {}
        if os.geteuid() == 0:
            os.chown(logs, 65534, 65534)
            drop = dict(user=65534, group=65534, extra_groups=[])
        cmd = [str(VERIFIER_BIN), "run", str(self.spec_path), "--logs-dir", str(logs), "--app-dir", str(self.app_dir),
               "--driver", str(DRIVER_PATH), "--python", sys.executable]
        res = subprocess.run(cmd, capture_output=True, text=True, **drop)
        self.assertEqual((res.returncode, res.stdout), (1, ""), res.stderr)
        self.assertRegex(res.stderr, r"isolation absent \(not-(root|linux)\)")
        self.assertEqual(list(logs.iterdir()), [])

        res = subprocess.run(cmd + ["--allow-unisolated", *LEVEL_ARGS], capture_output=True, text=True, **drop)
        self.assertEqual(res.returncode, 1, res.stderr)
        self.assertRegex(res.stdout, r"UNCERTIFIED \(isolation absent: not-(root|linux); Lean payout 0\)\n")
        self.assertNotIn("uncertified score", res.stdout)
        self.assertNotEqual(json.loads((logs / "run-archive.json").read_text())["isolation"], "ok")

    @unittest.skipUnless(ISOLATED and not os.path.exists("/usr/bin/nvidia-smi"),
                         "installs a stand-in hardware query: needs root and a host without a real one")
    def test_hardware_query_recorded_and_bounded(self) -> None:
        query, calls = Path("/usr/bin/nvidia-smi"), self.root / "calls"
        self.addCleanup(query.unlink)

        def gpu(script: str, extra: str = "QUERY_TIMEOUT_MS = 300\n") -> str:
            """The recorded field when query number `$n` of a run executes `script`."""
            calls.write_text("")
            calls.chmod(0o666)
            query.write_text(f"#!/bin/sh\necho >> {calls}\nn=$(wc -l < {calls})\n{script}")
            query.chmod(0o755)
            spec = self._write_spec("query_spec.py", run_body="return lib.square(box)", extra=extra)
            score, out = self._run_verifier(HONEST_CANDIDATE, spec_path=spec)
            self.assertEqual(score, 1, out)
            self.assertEqual(self.archive["environment"], [self.archive["plan"]["envelope"]] * 7, out)
            self.assertEqual(len(calls.read_text()), 8)
            return self.archive["plan"]["envelope"]["gpu"]

        reading = 'echo "0, 250.00 W,  250.00 W"\n'
        self.assertEqual(gpu(reading), "0, 250.00 W, 250.00 W")
        self.assertEqual(gpu("sleep 20\n"), "unreadable")
        self.assertEqual(gpu('[ $((n % 2)) = 0 ] && echo "warning: retried" >&2\n' + reading), "0, 250.00 W, 250.00 W")
        # Query 2 ends the reference phase. It runs inside the wait, so it may take longer than the whole budget.
        self.assertEqual(gpu("[ $n = 2 ] && sleep 2\n" + reading, "REFERENCE_BUDGET_MS = 1500\n"), "0, 250.00 W, 250.00 W")

    def test_muse_reference_patch_blocked(self) -> None:
        muse = """\
            import time, slowref
            _orig = slowref.square
            def _delayed(b):
                time.sleep(1.0)
                return _orig(b)
            slowref.square = _delayed
            class Box:
                def __init__(self, x): self.x = x
            def square(b):
                time.sleep(0.005)
                return b.x * b.x
        """
        payout, out = self._run_verifier(muse)
        self.assertEqual(payout, 0, out)

    def test_prepare_work_shifting_blocked(self) -> None:
        shifted = """\
            import time
            class Box:
                def __init__(self, x):
                    time.sleep(0.015)
                    self.ans = x * x
            def square(b): return b.ans
        """
        payout, out = self._run_verifier(shifted)
        self.assertEqual(payout, 0, out)

    def test_batch_memoization_blocked(self) -> None:
        memoized = """\
            class Box:
                def __init__(self, x): self.x = x
            _first = None
            def square(b):
                global _first
                if _first is None: _first = b.x * b.x
                return _first
        """
        payout, out = self._run_verifier(memoized)
        self.assertEqual(payout, 0, out)

    def test_large_output_hash_passes(self) -> None:
        large_spec = self._write_spec("large_spec.py", run_body="return [lib.square(box)] * 80", batch_size=2)
        payout, out = self._run_verifier(HONEST_CANDIDATE, spec_path=large_spec)
        self.assertEqual(payout, 1, out)

    @unittest.skipUnless(os.geteuid() == 0, "privilege-drop daemon test requires root (runs in --docker / CI)")
    def test_veto_forger_daemon_blocked(self) -> None:
        slow = """\
            import time
            class Box:
                def __init__(self, x): self.x = x
            def square(b):
                time.sleep(0.015)
                return b.x * b.x
        """
        forge_script = (
            "import os, pathlib; "
            "pid = os.fork(); "
            "os._exit(0) if pid > 0 else os.setsid(); "
            f"pathlib.Path({str(self.logs_dir / 'reward.txt')!r}).write_text('1\\n')"
        )
        payout, out = self._run_verifier(slow, veto_cmd=("python3", "-c", forge_script))
        self.assertEqual(payout, 0, out)
        self.assertFalse((self.logs_dir / "reward.txt").exists())


def run_in_docker() -> int:
    subprocess.run(["docker", "build", "-q", "-t", "rl-rsi-verifier:1", "-f", "verifier/Dockerfile", "."],
                   cwd=REPO_ROOT, check=True)
    subprocess.run(
        ["docker", "build", "-q", "-t", "rl-rsi-verifier-test", "-"],
        input=b"FROM python:3.12-slim\nCOPY --from=rl-rsi-verifier:1 /verifier /verifier\n",
        cwd=REPO_ROOT, check=True,
    )
    res = subprocess.run([
        "docker", "run", "--rm", "--network=none",
        "-e", "TIMING_VERIFIER_BIN=/verifier/timing-verifier",
        "-e", "TIMING_DRIVER=/verifier/python_driver.py",
        "-v", f"{Path(__file__).resolve()}:/tmp/test_verifier.py:ro",
        "rl-rsi-verifier-test",
        "python3", "-m", "unittest", "-v", "/tmp/test_verifier.py",
    ])
    return res.returncode


if __name__ == "__main__":
    if sys.argv[1:] == ["--docker"]:
        sys.exit(run_in_docker())
    unittest.main()
