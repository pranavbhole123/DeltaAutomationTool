"""Current build-log routing through the normal planner."""
from pathlib import Path
import tempfile
import unittest

from bt_delta.planner import Planner
from fake_perforce import fixture


class BuildLogTests(unittest.TestCase):
    def test_slsi_log_sets_current_identifiers_and_firmware(self):
        with tempfile.TemporaryDirectory() as directory:
            p4, inputs = fixture(Path(directory) / "workspace")
            path = Path(directory) / "current.log"
            path.write_text("ro.product.board=s5e8825\nTARGET: m34x\nMODEL: erd8825\n")
            inputs["current_log_path"] = str(path)
            variables = Planner(p4, inputs).build()["variables"]
            self.assertEqual("m34x", variables["current.model"])
            self.assertEqual("erd8825", variables["current.ap"])
            self.assertEqual("s5e8825", variables["current.chipset"])
            self.assertEqual("papaya_s620", variables["current.firmware"])
            self.assertEqual("m36x", variables["reference.model"])
            self.assertEqual("s5e8835", variables["reference.chipset"])

    def test_unreadable_and_conflicting_logs_preserve_proposed_edits(self):
        with tempfile.TemporaryDirectory() as directory:
            p4, inputs = fixture(Path(directory) / "workspace")
            baseline = Planner(p4, inputs).build()
            path = Path(directory) / "current.log"
            inputs["current_log_path"] = str(path)
            for contents in (None, "TARGET: one\nTARGET: two\nMODEL: ../../bad\n"):
                with self.subTest(contents=contents):
                    if contents:
                        path.write_text(contents)
                    plan = Planner(p4, inputs).build()
                    self.assertEqual(baseline["changes"], plan["changes"])
                    self.assertEqual(baseline["checks"], plan["checks"])
