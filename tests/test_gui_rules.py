"""Tk integration smoke tests; run with a Python that includes Tk and a display."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

try:
    import tkinter as tk
    from bt_delta.gui import App, generate_reports
except ImportError:
    tk = None

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipIf(tk is None, "Tkinter is not installed in this Python")
class DynamicFormTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.withdraw()
        self.app = App(self.root)
        self.root.update_idletasks()
        self.addCleanup(self.root.destroy)

    def select(self, name):
        self.app.rules_path.set(str(ROOT / "checklist" / name))
        self.app.select_rules()
        self.root.update_idletasks()

    def test_two_tabs_and_pack_specific_fields(self):
        self.assertEqual(
            ["1. Inputs", "2. Review & approve"],
            [self.app.tabs.tab(tab, "text") for tab in self.app.tabs.tabs()],
        )
        self.assertTrue(str(self.app.settings).startswith(str(self.app.templates)))

        self.assertEqual(
            {key for key in self.app.values if not key.startswith("perforce.")},
            {"current.system_template", "current.vendor_template", "current.csc_path",
             "reference.system_template", "reference.vendor_template", "reference.csc_path",
             "model", "jdm", "check_csc_features", "current_log_path"},
        )

    def test_all_bundled_forms_discard_retired_saved_inputs(self):
        for pack in ("slsi.json", "qcom-wcn.json", "qcom-qca.json"):
            with self.subTest(pack=pack):
                self.select(pack)
                config = self.app.get_config(checked=False)
                config["current"]["cp_template"] = "OLD_CP"
                config["chipset"] = "old override"
                self.app.values["current_log_path"].set("current.log")
                config["current_log_path"] = self.app.values["current_log_path"].get()
                config["comparison"] = {"changelists": [123]}
                self.app.set_config(config)
                saved = self.app.get_config(checked=False)
                self.assertEqual("current.log", saved["current_log_path"])
                self.assertNotIn("chipset", saved)
                self.assertNotIn("comparison", saved)
                self.assertNotIn("cp_template", saved["current"])
                self.assertIn("jdm", saved)
                self.assertIn("check_csc_features", saved)

    def test_picker_excludes_schemas(self):
        for reload in (False, True):
            if reload:
                self.app.select_rules()
            names = {Path(path).name for path in self.app.rules_combo["values"]}
            self.assertEqual({"slsi.json", "qcom-wcn.json", "qcom-qca.json"}, names)


    def test_generated_reports_stay_on_disk_and_review_stays_compact(self):
        from fake_perforce import fixture

        with tempfile.TemporaryDirectory() as directory:
            p4, config = fixture(Path(directory) / "workspace")
            self.app.set_config(config)
            config = self.app.get_config()
            self.app.plan_inputs = config
            with patch("bt_delta.gui.BASE", Path(directory)), patch(
                "bt_delta.gui.P4CLI", return_value=p4
            ):
                result = generate_reports(config)
            self.app.show_plan(result)
            rendered = self.app.summary_box.get("1.0", "end")
            self.assertIn("PROPOSED EDITS", rendered)
            self.assertIn("Reference:", rendered)
            reason = next(
                c["message"]
                for c in result["plan"]["checks"]
                if c["status"] == "review"
            )
            self.assertNotIn(reason, rendered)
            self.assertIn(reason, result["path"].with_name("plan.txt").read_text())
            self.assertTrue(
                result["path"].with_name("empty-file-previews.txt").is_file()
            )
            self.assertEqual(str(self.app.review), self.app.tabs.select())
            self.app.approved.set(True)
            self.app.update_apply()
            self.assertEqual("normal", str(self.app.apply_button["state"]))
            self.app.values["perforce.user"].set("changed-user")
            self.assertEqual("disabled", str(self.app.apply_button["state"]))

    def test_background_work_keeps_active_tab_and_does_not_stream_logs(self):
        import threading

        started, finish = threading.Event(), threading.Event()

        def work():
            started.set()
            finish.wait(5)
            return "done"

        completed = []
        self.app.tabs.select(self.app.templates)
        self.app.run(work, completed.append, "Generating plan…")
        self.assertTrue(started.wait(2))
        self.assertEqual(str(self.app.templates), self.app.tabs.select())
        self.assertEqual("Generating plan…", self.app.status.get())
        finish.set()
        # The worker reports only completion; no per-request GUI log messages.
        callback, result, error = self.app.events.get(timeout=2)
        self.app.events.put((callback, result, error))
        self.app.poll()
        self.assertEqual(["done"], completed)
        self.assertFalse(self.app.busy)

    def test_invalid_rules_leave_previous_selection_and_display_error(self):
        before = self.app.active_rules_path
        self.app.rules_path.set("/not/a/rules/file.json")
        with patch("bt_delta.gui.messagebox.showerror") as error:
            self.app.select_rules()
            self.assertTrue(error.called)
        self.assertEqual(before, self.app.active_rules_path)
        self.assertEqual(before, self.app.rules_path.get())

    def test_disk_rule_change_disables_apply_and_requires_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rules.json"
            spec = json.loads((ROOT / "examples/camera-rules.json").read_text())
            path.write_text(json.dumps(spec))
            self.app.set_config(
                {
                    "rules_file": str(path),
                    "baseline_template": "BASE",
                    "destination_template": "CUR",
                    "component": "camera",
                    "perforce": {"port": "server", "user": "user", "client": "client"},
                }
            )
            config = self.app.get_config()
            self.app.plan_inputs = config
            self.app.plan = {"mode": "live"}
            self.app.review_plan = {"changes": [{}]}
            self.app.approved.set(True)
            self.app.update_apply()
            self.assertEqual("normal", str(self.app.apply_button["state"]))
            spec["rules"][0]["steps"][0]["select"]["assignment_patterns"] = ["^NEW_"]
            path.write_text(json.dumps(spec))
            self.app.update_apply()
            self.assertEqual("disabled", str(self.app.apply_button["state"]))
            with self.assertRaisesRegex(ValueError, "Reload"):
                self.app.get_config()
            self.app.select_rules()
            self.assertFalse(self.app.approved.get())
            self.assertEqual("camera-example", self.app.catalog["id"])

    def review_fixture(self, directory):
        from fake_perforce import fixture

        p4, config = fixture(Path(directory) / "workspace")
        self.app.set_config(config)
        config = self.app.get_config()
        self.app.plan_inputs = config
        with patch("bt_delta.gui.BASE", Path(directory)), patch("bt_delta.gui.P4CLI", return_value=p4):
            result = generate_reports(config)
        self.app.show_plan(result)
        return p4, result

    def test_changed_plan_requires_fresh_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            self.review_fixture(directory)
            self.app.approved.set(True)
            self.app.review_plan["changes"][0]["after"] = "Y2hhbmdlZA=="
            with patch.object(self.app, "run") as run:
                self.app.apply()
            run.assert_not_called()
            self.assertEqual("disabled", str(self.app.apply_button["state"]))

    def test_uncheck_single_flag_updates_diff_and_clears_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            _, result = self.review_fixture(directory)
            path = next(c["path"] for c in result["plan"]["changes"] if "system.board" in c["rules"])
            choice = next(c for c in self.app.selection.choices[path] if "BOARD_HAVE_BLUETOOTH_SLSI :=" in c.label)
            self.app.approved.set(True)
            self.app.update_apply()
            self.assertEqual("normal", str(self.app.apply_button["state"]))
            self.app.edit_choices[path][choice.id].set(False)
            self.assertFalse(self.app.approved.get())
            self.assertEqual("disabled", str(self.app.apply_button["state"]))
            self.assertEqual(-1, self.app.file_choices[path].get())
            self.assertTrue(self.app.file_widgets[path].instate(["alternate"]))
            self.app.set_selection_enabled(True)
            self.assertTrue(self.app.file_widgets[path].instate(["alternate"]))
            diff = next(c["diff"] for c in self.app.review_plan["changes"] if c["path"] == path)
            self.assertNotIn("+BOARD_HAVE_BLUETOOTH_SLSI", diff)
            self.assertIn("+BOARD_HAVE_BLUETOOTH := true", diff)
            self.assertIn(diff, self.app.summary_box.get("1.0", "end"))
            self.assertEqual(result["plan"], self.app.plan)

    def test_file_and_all_checkboxes_update_children_and_empty_selection_disables_apply(self):
        with tempfile.TemporaryDirectory() as directory:
            _, result = self.review_fixture(directory)
            path = result["plan"]["changes"][0]["path"]
            self.app.file_choices[path].set(0)
            self.app.toggle_file(path)
            self.assertFalse(any(v.get() for v in self.app.edit_choices[path].values()))
            self.assertNotIn(path, [c["path"] for c in self.app.review_plan["changes"]])
            self.app.file_choices[path].set(1)
            self.app.toggle_file(path)
            self.assertTrue(all(v.get() for v in self.app.edit_choices[path].values()))
            self.app.select_all_edits(False)
            self.app.approved.set(True)
            self.app.update_apply()
            self.assertEqual("disabled", str(self.app.apply_button["state"]))
            self.assertEqual([], self.app.review_plan["changes"])
            self.assertIn("0 of", self.app.selection_count.get())
            with patch.object(self.app, "run") as run:
                self.app.apply()
            run.assert_not_called()
            self.app.select_all_edits(True)
            self.assertFalse(self.app.approved.get())
            self.assertEqual(len(result["plan"]["changes"]), len(self.app.review_plan["changes"]))

    def test_apply_uses_selected_plan_and_saves_original_and_selection_separately(self):
        import base64

        with tempfile.TemporaryDirectory() as directory:
            p4, result = self.review_fixture(directory)
            original = result["path"].read_bytes()
            self.app.select_all_edits(False)
            path = next(c["path"] for c in result["plan"]["changes"] if "system.board" in c["rules"])
            choice = next(c for c in self.app.selection.choices[path] if "BOARD_HAVE_BLUETOOTH :=" in c.label)
            self.app.edit_choices[path][choice.id].set(True)
            reviewed = self.app.review_plan
            self.app.approved.set(True)

            def run_now(work, completed, message):
                completed(work())

            with patch.object(self.app, "run", side_effect=run_now), patch("bt_delta.gui.P4CLI", return_value=p4), patch("bt_delta.gui.messagebox.showinfo"), patch("bt_delta.gui.messagebox.showwarning"):
                self.app.apply()
            folder = result["path"].parent / "selected"
            saved = json.loads((folder / "plan.json").read_text())
            self.assertEqual(reviewed, saved)
            self.assertEqual(original, result["path"].read_bytes())
            self.assertIn("EXCLUDE", (folder / "plan.txt").read_text())
            self.assertTrue(list(folder.glob("execution-*.json")))
            self.assertEqual(base64.b64decode(reviewed["changes"][0]["after"]), Path(p4.where(path)).read_bytes())
            self.assertEqual(1, len([c for c in p4.calls if c[0] in ("edit", "add")]))
            self.assertIsNone(self.app.plan)
            self.assertFalse(self.app.approved.get())

    def test_new_plan_resets_choices_and_busy_work_freezes_them(self):
        with tempfile.TemporaryDirectory() as directory:
            _, result = self.review_fixture(directory)
            self.app.select_all_edits(False)
            self.app.show_plan(result)
            self.assertTrue(all(v.get() for f in self.app.edit_choices.values() for v in f.values()))
            self.app.busy = True
            self.app.set_selection_enabled(False)
            self.assertTrue(all(w.instate(["disabled"]) for w in self.app.choice_widgets))
            self.app.select_all_edits(False)
            self.assertTrue(all(v.get() for f in self.app.edit_choices.values() for v in f.values()))
            self.app.choice_widgets[2].invoke()
            self.assertTrue(all(v.get() for f in self.app.edit_choices.values() for v in f.values()))

    def test_failed_regeneration_cannot_apply_old_plan_with_new_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            self.review_fixture(directory)
            self.app.values["model"].set("different")
            with patch.object(self.app, "run"):
                self.app.generate()
            self.app.approved.set(True)
            self.app.update_apply()
            self.assertIsNone(self.app.plan)
            self.assertEqual("disabled", str(self.app.apply_button["state"]))
