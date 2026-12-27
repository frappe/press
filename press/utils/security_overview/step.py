# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from typing import TypedDict

PRIORITIES = ("High", "Medium", "Low")


class Step(TypedDict):
	priority: str
	title: str
	text: str
	# A dashboard route, or "#section" for a part of the page itself
	target: str


def count(rows: list, one: str, many: str) -> str:
	return f"{len(rows):,} {one if len(rows) == 1 else many}"


def get_target(section: str, rows: list) -> str:
	"""The page of the only row, or the section that lists them all."""
	if len(rows) > 1:
		return f"#{section}"
	return f"/{section}/{rows[0].name}" + ("/security" if section == "servers" else "")
