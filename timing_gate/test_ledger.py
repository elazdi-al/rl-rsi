"""Exercise the live ledger and compiled Lean checker with deterministic monitor events."""
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from . import ledger
from .__main__ import evidence_files
from .image import run as image_runner


class ReferenceWindow(unittest.TestCase):
    def test_calibration_reads_inside_the_paid_operation(self):
        nx = MagicMock()
        nx.__version__ = "3.4.2"
        nx.vf2pp_is_isomorphic.return_value = True
        calls = []

        def clock(_):
            self.assertIs(sys._getframe(1).f_code, image_runner.solve.__code__)
            calls.append(nx.vf2pp_is_isomorphic.call_count)
            return len(calls)

        with (patch.dict(sys.modules, networkx=nx),
              patch.object(image_runner.time, "CLOCK_BOOTTIME", 7, create=True),
              patch.object(image_runner.time, "clock_gettime_ns", new=clock),
              patch.object(Path, "read_text", return_value="test-boot"),
              patch("builtins.print") as output):
            image_runner.calibrate(1)
        row = json.loads(output.call_args.args[0])["cases"][0]
        self.assertEqual(calls, [0, 1])
        self.assertEqual((row["first"], row["last"]), (1, 2))


class ReleaseCertificates(unittest.TestCase):
    def test_harbor_payouts(self):
        root = Path(__file__).resolve().parents[1] / "fixtures" / "timing-certificates"
        for name, expected in json.loads((root / "expected.json").read_bytes()).items():
            with self.subTest(name=name):
                data = evidence_files(root / (name + ".tar.gz"))
                actual = ledger.replay(*data, root / "monitor.pub", expected["manifest_sha256"])
                self.assertEqual(actual, expected["harbor_reward"])


class CampaignTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "ledger"
        self.dest = Path(temp.name) / "evidence"
        cases = [dict(nonce=n, input=f"graph-{n}\n", answer=f"{n}\n", first=0, last=100000) for n in ("0", "1")]
        mock = patch.object(ledger.monitor, "calibration", return_value=("image", dict(referenceClock="r", cases=cases)))
        self.calibration = mock.start()
        self.addCleanup(mock.stop)
        ledger.issue(self.root, "g", "image", 2, 1)
        mock = patch.object(ledger.monitor, "trial", side_effect=self.events)
        self.observe = mock.start()
        self.addCleanup(mock.stop)
        clock = patch.object(ledger.receipt, "clock_id", return_value=b"test-clock")
        clock.start()
        self.addCleanup(clock.stop)

    @staticmethod
    def events(plan, path, case, package):
        return ["value " + case["nonce"].encode().hex(), "value " + plan["artifact"].encode().hex(),
                "done", f"reading {plan['clock']} 10", "done", "reply " + case["answer"].encode().hex(),
                f"reading {plan['clock']} 20", "done"]

    def measure(self):
        ledger.reserve(self.root, "g", "trial")
        self.assertEqual(ledger.measure(self.root, "g", "trial", b"package"), (1, False))

    def test_replay_and_binding(self):
        self.measure()
        self.assertEqual(ledger.finish(self.root, "g", "trial", True), 1)
        ledger.reserve(self.root, "g", "trial")
        self.assertEqual(ledger.measure(self.root, "g", "trial", b"package"), (1, True))
        self.assertEqual(self.observe.call_count, 2)
        with self.assertRaises(ValueError):
            ledger.reserve(self.root, "g", "different-trial")
        with self.assertRaises(ValueError):
            ledger.measure(self.root, "g", "trial", b"different")
        manifest_digest = ledger.export(self.root, "g", self.dest)
        p, ps, a, sig = [(self.dest / n).read_bytes() for n in ("plan", "plan.sig", "archive", "archive.sig")]
        key, pub = ledger.keys(self.root)
        self.assertEqual(ledger.replay(p, ps, a, sig, pub, manifest_digest), 1)
        with self.assertRaises(ValueError):
            ledger.replay(p, ps, a, sig, pub, "another-manifest")
        with self.assertRaises(subprocess.CalledProcessError):
            ledger.replay(p, ps, a + b" ", sig, pub, manifest_digest)
        archive = json.loads(a)
        for trials in [archive["trials"][:-1], archive["trials"] * 2, archive["trials"][::-1]]:
            bad = ledger.encode(dict(archive, trials=trials))
            self.assertEqual(ledger.replay(p, ps, bad, ledger.signature(key, b"archive", bad), pub, manifest_digest), 0)
        archive["plan"]["threshold"] += 1
        bad = ledger.encode(archive)
        self.assertEqual(ledger.replay(p, ps, bad, ledger.signature(key, b"archive", bad), pub, manifest_digest), 0)

    def test_other_tests_can_veto(self):
        self.measure()
        self.assertEqual(ledger.finish(self.root, "g", "trial", False), 0)
        self.assertEqual(ledger.measure(self.root, "g", "trial", b"package"), (0, True))

    def test_missing_artifact_spends_grade(self):
        ledger.reserve(self.root, "g", "trial")
        ledger.close_interrupted(self.root, "g", "trial")
        with self.assertRaises(ValueError):
            ledger.measure(self.root, "g", "trial", b"replacement")
        self.assertIsInstance(ledger.export(self.root, "g", self.dest), str)
        self.observe.assert_not_called()

    def test_crash_and_duplicate_issuance(self):
        ledger.reserve(self.root, "g", "trial")
        self.observe.side_effect = RuntimeError("interrupted")
        with self.assertRaises(RuntimeError):
            ledger.measure(self.root, "g", "trial", b"package")
        ledger.close_interrupted(self.root, "g", "trial")
        self.assertEqual(ledger.measure(self.root, "g", "trial", b"package"), (0, True))
        with self.assertRaises(sqlite3.IntegrityError):
            ledger.issue(self.root, "g", "image", 2, 1)
        self.assertEqual(self.calibration.call_count, 1)
        with ledger.ownership(self.root, "g"), self.assertRaises(BlockingIOError):
            with ledger.ownership(self.root, "g"):
                self.fail("concurrent claim")
