from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from openpyxl import load_workbook

from bt_delta.excel_report import save_excel_report


class ExcelReportTests(unittest.TestCase):
    def test_failure_includes_reason_and_tried_path(self):
        path = "//depot/current/init.rc"
        plan = {"checks": [
            {"title": "Init", "status": "blocked", "paths": [path], "message": "File missing"},
            {"title": "Board", "status": "pass", "paths": ["//depot/board.mk"]},
        ]}
        with TemporaryDirectory() as folder:
            output = Path(folder) / "summary.xlsx"
            save_excel_report(plan, output)
            workbook = load_workbook(output)
            self.assertEqual(list(workbook.active.values), [
                ("Filename", "Status", "Error if any"),
                ("init.rc", "Fail", "File missing\n" + path),
                ("board.mk", "Pass", None),
            ])
            workbook.close()
