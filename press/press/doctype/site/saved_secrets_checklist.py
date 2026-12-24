# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

from io import BytesIO
from urllib.parse import quote

from openpyxl import Workbook  # type: ignore[import-untyped]
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE  # type: ignore[import-untyped]
from openpyxl.styles import Alignment, Font  # type: ignore[import-untyped]
from openpyxl.worksheet.datavalidation import DataValidation  # type: ignore[import-untyped]

COLUMNS = {"Status": 11, "Type": 24, "Field": 20, "Name": 36, "What to do": 70, "Link": 60}
STATUSES = ("To do", "Done")
# Excel repairs a sheet with more links than this
MAX_LINKS = 65_000


def make_checklist(site: str, groups: list[dict]) -> bytes:
	"""An Excel file with one row for each saved secret, to tick off after changing it."""
	workbook = Workbook()
	sheet = workbook.active
	sheet.title = "Passwords to change"
	sheet.append(list(COLUMNS))
	for column, width in zip(sheet.columns, COLUMNS.values(), strict=True):
		column[0].font = Font(bold=True)
		sheet.column_dimensions[column[0].column_letter].width = width

	names = ((group, name) for group in groups for name in group["names"])
	for row, (group, name) in enumerate(names, start=2):
		add_row(sheet, row, site, group, name)

	sheet.freeze_panes = "A2"
	sheet.auto_filter.ref = sheet.dimensions
	add_status_choices(sheet)
	content = BytesIO()
	workbook.save(content)
	return content.getvalue()


def add_row(sheet, row: int, site: str, group: dict, name: str):
	link = document_link(site, group["doctype"], name)
	values = (STATUSES[0], group["doctype"], group["field"], name, group["steps"], link)
	for column, value in enumerate(values, start=1):
		cell = sheet.cell(row, column, ILLEGAL_CHARACTERS_RE.sub("", value))
		# Names come from the site, so a name like "=1+1" must not become a formula
		cell.data_type = "s"
	sheet.cell(row, 5).alignment = Alignment(wrap_text=True, vertical="top")
	if row <= MAX_LINKS:
		cell.hyperlink = link
		cell.style = "Hyperlink"


def add_status_choices(sheet):
	choices = DataValidation(type="list", formula1=f'"{",".join(STATUSES)}"')
	choices.add(f"A2:A{max(sheet.max_row, 2)}")
	sheet.add_data_validation(choices)


def document_link(site: str, doctype: str, name: str) -> str:
	url = f"https://{site}/app/{quote(doctype.lower().replace(' ', '-'))}"
	# A settings page has the same name as its doctype
	return url if name == doctype else f"{url}/{quote(name, safe='')}"
