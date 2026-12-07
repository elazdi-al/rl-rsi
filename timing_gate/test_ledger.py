"""Check the ledger, compiled Lean decisions, and released measurements."""
from contextlib import redirect_stdout
import io
import json
import os
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from . import acceptance, ledger
from .package import pack
from .image import run as image_runner
from .image.adapters import vf2


class IndependentQualification(unittest.TestCase):
    def test_panel_truth_by_graph_witness(self):
        for payload, answer in acceptance.panel().items():
            n, first, second = json.loads(payload)
            if len(first) != len(second):
                self.assertEqual(answer, "0\n")
                continue
            mapping = dict(zip((v for edge in first for v in edge), (v for edge in second for v in edge)))
            self.assertEqual(set(mapping), set(range(n)))
            self.assertEqual(set(mapping.values()), set(range(n)))
            self.assertEqual({tuple(sorted((mapping[u], mapping[v]))) for u, v in first},
                             {tuple(sorted(edge)) for edge in second})
            self.assertEqual(answer, "1\n")

    def test_exact_threshold_and_reply(self):
        plan = dict(cases=[dict(nonce="a", first=0, last=22, answer="1\n")],
                    allowance=1, denominator=1, threshold=2)
        reading = dict(nonce="a", limits=acceptance.LIMITS, first=100, last=108,
                       reply="310a", frame="frame")
        self.assertEqual(acceptance.direct_score(plan, [reading]), (True, 2.0))
        self.assertFalse(acceptance.direct_score(plan, [dict(reading, last=109)])[0])
        self.assertFalse(acceptance.direct_score(plan, [dict(reading, reply="300a")])[0])
        with self.assertRaises(ValueError):
            acceptance.direct_score(plan, [dict(reading, nonce="other")])
        with self.assertRaises(ValueError):
            acceptance.direct_score(plan, [])

    def test_fractional_target_applies_to_the_whole_campaign(self):
        cases = [dict(nonce=n, first=0, last=credit, answer="1\n") for n, credit in (("a", 50), ("b", 2))]
        plan = dict(cases=cases, allowance=0, denominator=2, threshold=5)
        samples = [dict(nonce=c["nonce"], limits=acceptance.LIMITS, first=0, last=4,
                        reply="310a", frame="frame") for c in cases]
        self.assertTrue(acceptance.direct_score(plan, samples)[0])
        samples[1]["last"] += 1
        self.assertFalse(acceptance.direct_score(plan, samples)[0])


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
            image_runner.calibrate(1, vf2)
        row = json.loads(output.call_args.args[0])["cases"][0]
        self.assertEqual(calls, [0, 1])
        self.assertEqual((row["first"], row["last"]), (1, 2))


class ReleaseCertificates(unittest.TestCase):
    def test_honest_acceptance_campaigns(self):
        path = Path(__file__).resolve().parents[1] / "evidence/honest-acceptance.json.xz"
        self.assertEqual(ledger.digest(path.read_bytes()),
                         "36799376d08266d7f5472f946919fa84be31324fc924eaeda314bf7d05d27791")
        with redirect_stdout(io.StringIO()):
            pilot, followup = acceptance.replay(path)
        self.assertEqual(pilot, {1: {"qualified/paid": 3}, 10: {"unqualified/unpaid": 3}})
        self.assertEqual(followup, {"5/2": {"qualified/paid": 1, "qualified/unpaid": 2}})

    def test_reported_transport_charges(self):
        root = Path(__file__).resolve().parents[1] / "evidence"
        control = json.loads((root / "transport.json").read_bytes())
        plan = ledger.evidence_files(root / "stock.tar.gz")[0]
        self.assertEqual(control["sourceManifest"], ledger.digest(plan))
        cases = json.loads(plan)["cases"]
        self.assertEqual(control["limits"], ledger.monitor.limits(2, 512))
        self.assertEqual(control["allowance_ns"], json.loads(plan)["allowance"])
        means = []
        for run in control["runs"]:
            self.assertEqual(sorted(slot for slot, _, _ in run), list(range(len(cases))))
            self.assertTrue(all(start <= stop for _, start, stop in run))
            charges = [stop - start + 2 * control["allowance_ns"] for _, start, stop in run]
            means.append(round(statistics.geometric_mean(charges) / 1e6, 3))
        self.assertEqual(means, [17.097, 17.352, 16.045])

    def test_harbor_payouts(self):
        root = Path(__file__).resolve().parents[1] / "evidence"
        for name, expected in json.loads((root / "expected.json").read_bytes()).items():
            with self.subTest(name=name):
                data = ledger.evidence_files(root / (name + ".tar.gz"))
                actual = ledger.replay(*data, root / "monitor.pub", expected["manifest_sha256"])
                self.assertEqual(actual, expected["harbor_reward"])
                plan, archive = json.loads(data[0]), json.loads(data[2])
                self.assertFalse(ledger.resource_match(plan, archive, "docker-quota"))
                # Independently reproduce the descriptive numbers in the paper.
                ratios = {"1\n": [], "0\n": []}
                for case, events in zip(plan["cases"], archive["trials"], strict=True):
                    self.assertEqual(bytes.fromhex(events[5].split()[1]).decode(), case["answer"])
                    _, first, second = json.loads(case["input"])
                    self.assertEqual(len(first) - len(second), int(case["answer"] == "0\n"))
                    start, stop = (int(e.split()[2]) for e in events if e.startswith("reading "))
                    margin = 2 * plan["allowance"]
                    credit = max(0, case["last"] - case["first"] - margin)
                    ratios[case["answer"]].append(credit / max(1, stop - start + margin))
                yes, no = ratios.values()
                self.assertEqual([len(yes), len(no)], expected["counts_iso_deleted"])
                self.assertEqual([round(statistics.geometric_mean(group), 3) for group in (yes, no, yes + no)],
                                 expected["geomeans_iso_deleted_all"])


@unittest.skipUnless(os.getenv("TIMING_LIVE_DOCKER") == "1", "requires the timing image and a local Docker engine")
class LiveTask(unittest.TestCase):
    def test_integer_sum(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ledger"
            (Path(tmp) / "totals.py").write_text("from builtins import sum\n")
            ledger.issue(root, "sum", "rl-rsi-timing:2", 2, 1, 10**7, task="integer_sum", module="totals",
                         cpus=1, memory_mib=128)
            self.assertEqual(ledger.module_for_grade(root, "sum"), "totals")
            with ledger.ownership(root, "sum"):
                ledger.reserve(root, "sum", "trial")
                self.assertEqual(ledger.measure(root, "sum", "trial", pack(Path(tmp), "totals")), (1, False))
                self.assertEqual(ledger.finish(root, "sum", "trial", True), 1)
            dest = Path(tmp) / "certificate"
            digest = ledger.export(root, "sum", dest)
            args = (*ledger.evidence_files(dest), root / "monitor.pub", digest)
            self.assertEqual(ledger.replay(*args, "docker-quota"), 1)
            self.assertEqual(ledger.replay(*args, "fixed-clocks"), 0)


class CampaignTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "ledger"
        self.dest = Path(temp.name) / "evidence"
        cases = [dict(nonce=n, input=f"graph-{n}\n", answer=f"{n}\n", first=0, last=100000) for n in ("0", "1")]
        mock = patch.object(ledger.monitor, "calibration", return_value=("image", dict(referenceClock="r", cases=cases, referenceLimits=ledger.monitor.limits(2, 512))))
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
                f"reading {plan['clock']} 20", "done"], plan["contract"]["limits"]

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

    def test_hardware_requirements(self):
        with self.assertRaisesRegex(ValueError, "no trusted observer"):
            ledger.issue(self.root, "strict", "image", hardware="fixed-clocks")
        self.assertEqual(self.calibration.call_count, 1)
        self.measure()
        ledger.finish(self.root, "g", "trial", True)
        expected = ledger.export(self.root, "g", self.dest)
        p, ps, a, sig = ledger.evidence_files(self.dest)
        key, pub = ledger.keys(self.root)
        self.assertEqual(ledger.replay(p, ps, a, sig, pub, expected, "docker-quota"), 1)
        self.assertEqual(ledger.replay(p, ps, a, sig, pub, expected, "fixed-clocks"), 0)
        for readings in ([], [ledger.monitor.limits(3, 512)] * 2, [ledger.monitor.limits(2, 1024)] * 2):
            archive = ledger.encode(dict(json.loads(a), workerLimits=readings))
            self.assertEqual(ledger.replay(p, ps, archive, ledger.signature(key, b"archive", archive), pub, expected), 0)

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
