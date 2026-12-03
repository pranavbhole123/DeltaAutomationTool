"""Write a filterable Excel summary beside the detailed plan report."""

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font


def save_excel_report(plan, path):
    book = Workbook()
    sheet = book.active
    sheet.title = "Checks"
    sheet.append(["Filename", "Status", "Error if any"])
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for check in plan["checks"]:
        paths = check.get("paths", [])
        names = dict.fromkeys(p.rsplit("/", 1)[-1] for p in paths)
        filename = "\n".join(names) or check["title"]
        status = check["status"]
        detail = ""
        if status in {"blocked", "review", "manual", "fail", "error"}:
            detail = "\n".join([check["message"], *paths])
        sheet.append([filename, "Fail" if status == "blocked" else status.title(),
                      ILLEGAL_CHARACTERS_RE.sub("", detail)])
        for cell in sheet[sheet.max_row]:
            cell.data_type = "s"
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for column, width in [("A", 36), ("B", 14), ("C", 100)]:
        sheet.column_dimensions[column].width = width
    book.save(path)
