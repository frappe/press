"""Keep only the keys of GEO_LOCATION_KEYS in the geo location of old Account Requests."""

import json

import frappe

from press.press.doctype.account_request.account_request import minimize_geo_location

BATCH_SIZE = 10_000


def execute():
	last = ""
	while names := next_batch(last):
		for name, geo_location in rows_with_precise_location(names):
			minimized = json.dumps(minimize_geo_location(parse(geo_location)), indent=1, sort_keys=True)
			frappe.db.set_value("Account Request", name, "geo_location", minimized, update_modified=False)
		frappe.db.commit()  # nosemgrep
		last = names[-1]


def next_batch(last: str) -> list[str]:
	"""In name order, so each batch reads the primary key and not the whole table."""
	return frappe.get_all(
		"Account Request", {"name": (">", last)}, pluck="name", order_by="name asc", limit=BATCH_SIZE
	)


def rows_with_precise_location(names: list[str]) -> list:
	return frappe.get_all(
		"Account Request",
		{"name": ("in", names), "geo_location": ("like", '%"lat"%')},
		["name", "geo_location"],
		as_list=True,
	)


def parse(geo_location: str) -> dict:
	try:
		return json.loads(geo_location) or {}
	except ValueError:
		return {}
