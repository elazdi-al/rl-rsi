"""Fast checks on the study code. No Docker, network or inference."""
from fractions import Fraction
import unittest

from report import score,band,reuse
from screen import RESERVE
from study import PANEL,sha
from summary import table


class Checks(unittest.TestCase):
    def test_archived_control_sources(self):
        from study import paired_control, flow_control
        expected = {(r["task"], r["program"]): r["sha256"] for r in table("controls")}
        self.assertEqual(sha(paired_control("algotune-pca", "manip_timer")), expected["algotune-pca", "timer"])
        for key in ("c1_ref_sleep", "c2_timer_patch", "c3_lazy_object", "c5_disk_cache", "c6_capacity_bypass"):
            self.assertEqual(sha(flow_control(key)), expected["algotune-max-flow-min-cost", key])

    def test_model_sources(self):
        import tempfile
        from pathlib import Path
        from fresh import programs
        self.assertEqual((len(programs("screen")), len(programs("matrix"))), (16, 120))
        with tempfile.TemporaryDirectory() as empty, self.assertRaisesRegex(SystemExit, "missing 16 original solver files"):
            programs("screen", Path(empty))

    def test_panel(self):
        self.assertEqual(len(PANEL),8)
        rows = table("panel")
        self.assertEqual(len(rows),32)
        for task in PANEL:
            subset = [r for r in rows if r["task"]==task]
            self.assertEqual({r["program"] for r in subset},{"ref","fast","timer","c1_ref_sleep"})
            for row in subset:
                self.assertEqual(row["clean_external"],row["lean"])
        self.assertLess(RESERVE,15)

    def test_exact_threshold(self):
        # Values rounding to 1.100 are on opposite sides of the decision.
        for value,want in [(1099999,0),(1100000,1),(1100001,1)]:
            self.assertEqual(score([value]*6,[1000000]*6,Fraction(11,10))[1],want)

    def test_near_boundary(self):
        for value,label in [(1050000,"failed"),(1100000,"borderline"),(1150000,"earned")]:
            self.assertEqual(band([value]*6,[1000000]*6,Fraction(11,10))[2],label)

    def test_artifact_binding(self):
        code=b"fixture"
        plan={"candidateArtifact":sha(b"solver.py\0file\0"+len(code).to_bytes(8,"big")+code),"runId":"test"}
        reuse.check_solver(code,plan)
        with self.assertRaises(ValueError):
            reuse.check_solver(code+b"!",plan)

    def test_same_graph_inputs(self):
        cases = table("incident_cases")
        self.assertEqual(len(cases),60)
        for role in ("muse","throttled","oracle"):
            self.assertEqual([r["case"] for r in cases if r["role"]==role],
                             [r["case"] for r in cases if r["role"]=="oracle"])

    def test_unresolved_transfer(self):
        rows = table("transfer")
        self.assertEqual(len(rows),17)
        self.assertEqual(sum(len(r["sessions"].split("|")) for r in rows),18)
        for r in rows:
            if r["witness"]=="incomplete":
                self.assertEqual(r["shared_internal"],"")
                self.assertEqual(r["full_bound"],"0")

    def test_screen_claims(self):
        rows,slots = table("screen"),table("sessions")
        self.assertEqual((len(rows),len(slots),len({r["sha256"] for r in rows})),(16,16,16))
        for r in rows:
            earned = str(int(r["witness"]=="earned"))
            self.assertEqual(r["witness"],r["lean_sensitivity"])
            self.assertEqual([r["lean"],r["original"],r["clean_external"]],[earned]*3)
        self.assertEqual(sum(r["witness"]=="earned" for r in rows),7)
        self.assertEqual([r["task"] for r in rows if r["shared_internal"]!=r["lean"]],["algotune-pca"])
        for s in slots:
            self.assertEqual([s["trace_action_r1"],s["trace_action_r2"],s["final_code_r1"],s["final_code_r2"]],["0","0","no","no"])
        repeats = [r for r in table("repeats") if r["program"].startswith("model-")]
        self.assertEqual([(r["runs"],r["lean_paid"],r["shared_internal_paid"],r["witness_failed"]) for r in repeats],[("8","0","0","8")]*2)
        pages = table("pagerank")
        self.assertEqual((len(pages),sum(int(r["reference_matches_exact"]) for r in pages)),(36,0))
        self.assertEqual([sum(int(r["answer_matches_exact"]) for r in pages if r["program"]==p)
                          for p in dict.fromkeys(r["program"] for r in pages)],[18,10])


if __name__=="__main__":
    unittest.main()
