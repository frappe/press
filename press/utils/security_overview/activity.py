# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import frappe
from frappe.utils import add_days, add_to_date, cint, now_datetime

from press.guards import role_guard

ACTIVITY_DAYS = 30
ACTIVITY_LIMIT = 20


def get_activity(team: str, with_support_access: bool) -> list[dict]:
	"""The newest events that touched the security of the team, from all sources."""
	logins = [as_event("Login as Administrator", row) for row in get_admin_logins(team)]
	key_changes = [as_event("Encryption key changed", row) for row in get_key_changes(team, ACTIVITY_DAYS)]
	support = get_support_activity(team) if with_support_access else []
	events = [*logins, *key_changes, *support]
	return sorted(events, key=lambda event: event["date"], reverse=True)[:ACTIVITY_LIMIT]


def as_event(title: str, row: frappe._dict) -> dict:
	return {"title": title, "site": row.site, "by": row.owner, "date": row.creation, "reason": row.reason}


def get_admin_logins(team: str) -> list[frappe._dict]:
	Activity = frappe.qb.DocType("Site Activity")
	Site = frappe.qb.DocType("Site")
	query = (
		frappe.qb.from_(Activity)
		.join(Site)
		.on(Site.name == Activity.site)
		.select(Activity.site, Activity.owner, Activity.reason, Activity.creation)
		.where((Site.team == team) & (Activity.action == "Login as Administrator"))
		.where(Activity.creation > add_days(now_datetime(), -ACTIVITY_DAYS))
		.orderby(Activity.creation, order=frappe.qb.desc)
		.limit(ACTIVITY_LIMIT)
	)
	return role_guard.filter_permitted(query, "Site", Site.name).run(as_dict=True)


def get_key_changes(team: str, days: int | None = None) -> list[frappe._dict]:
	"""Successful changes of an encryption key, the newest first."""
	Rotation = frappe.qb.DocType("Site Encryption Key Rotation")
	Site = frappe.qb.DocType("Site")
	query = (
		frappe.qb.from_(Rotation)
		.join(Site)
		.on(Site.name == Rotation.site)
		.select(Rotation.site, Rotation.owner, Rotation.creation)
		.where((Site.team == team) & (Rotation.status == "Success"))
		.orderby(Rotation.creation, order=frappe.qb.desc)
	)
	if days:
		query = query.where(Rotation.creation > add_days(now_datetime(), -days))
	return role_guard.filter_permitted(query, "Site", Site.name).run(as_dict=True)


def get_support_activity(team: str) -> list[dict]:
	"""Support access that the team gave. Its end is only set when someone accepts the request."""
	since = add_days(now_datetime(), -ACTIVITY_DAYS)
	filters = {"target_team": team, "access_allowed_till": (">", since)}
	fields = ["requested_by", "reason", "access_allowed_till", "allowed_for"]
	return [
		{
			"title": "Support access given to",
			"site": None,
			"by": row.requested_by,
			"date": add_to_date(row.access_allowed_till, hours=-cint(row.allowed_for)),
			"reason": row.reason,
		}
		for row in frappe.get_all("Support Access", filters, fields)
	]
