# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""The bench groups of the teams that a user owns, when the user deletes their account."""

from __future__ import annotations

import frappe


def get_bench_groups(teams: list[str]) -> list[str]:
	"""Other customers use a public group, and a group that has a site of another team. Those stay."""
	if not teams:
		return []
	filters = {"team": ("in", teams), "enabled": 1, "public": 0, "central_bench": 0}
	groups = frappe.get_all("Release Group", filters, pluck="name")
	shared = get_groups_with_sites_of_other_teams(groups, teams)
	return [group for group in groups if group not in shared]


def get_groups_with_sites_of_other_teams(groups: list[str], teams: list[str]) -> set[str]:
	if not groups:
		return set()
	filters = {"group": ("in", groups), "team": ("not in", teams), "status": ("!=", "Archived")}
	return set(frappe.get_all("Site", filters, pluck="group"))


def archive_bench_groups(teams: list[str]):
	"""Run after the sites are archived. archive_obsolete_benches tries a bench that fails here again."""
	from press.press.doctype.bench.bench import try_archive

	for group in get_bench_groups(teams):
		close_bench_group(group)
		for bench in frappe.get_all("Bench", {"group": group, "status": "Active"}, pluck="name"):
			try_archive(bench)


def close_bench_group(name: str):
	from press.press.doctype.release_group.release_group import ReleaseGroup

	ReleaseGroup("Release Group", name).cancel_version_upgrades()
	frappe.db.set_value("Release Group", name, "enabled", 0)
	frappe.db.commit()  # nosemgrep
