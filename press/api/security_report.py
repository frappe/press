# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import frappe
from frappe import _

from press.access.utils import is_outside_employee
from press.guards import role_guard
from press.press.doctype.site_security_incident.site_security_incident import (
	CUSTOMER_STEPS,
	EMAIL_TIME_FORMAT,
	INCIDENT_PAGE,
	SiteSecurityIncident,
	get_timezone_label,
)
from press.utils import get_current_team

DOCTYPE = "Site Security Incident"

# Any other confidence is a confirmed one
UNCONFIRMED_RESULTS = {"Probable": "Likely affected", "Inference": "Possibly affected"}
AFFECTED = "Affected"
NOTHING_SPECIFIC = "Nothing specific found"
RESULT_ORDER = (AFFECTED, *UNCONFIRMED_RESULTS.values(), NOTHING_SPECIFIC)


@frappe.whitelist()
def get_team_report() -> dict:
	"""The result for each site of the current team, the most affected first."""
	team = get_current_team()
	check_can_view_security_report(team)
	sites = [
		{
			"site": row.name,
			"label": row.host_name or row.name,
			"archived": row.status == "Archived",
			"result": get_result(row.incident, row.confidence),
		}
		for row in get_team_sites(team)
	]
	sites.sort(key=lambda site: (RESULT_ORDER.index(site["result"]), site["label"]))
	return {"sites": sites, "incident_page": INCIDENT_PAGE, "is_preview": not is_open_to_customers()}


@frappe.whitelist()
def get_site_report(site: str) -> dict:
	team = frappe.db.get_value("Site", site, "team")
	# The same error for a missing site, so nobody can test which sites exist
	if not team or not can_view_security_report(team):
		raise_not_permitted()
	return SiteReport(site).as_dict()


def can_view_security_report(team: str) -> bool:
	"""Staff who can read the records can preview the report before customers get it."""
	if frappe.has_permission(DOCTYPE, "read"):
		return True
	if not is_open_to_customers():
		return False
	# Employees can switch into any team, so the current team alone doesn't make them a member
	if is_outside_employee(team) or team != get_current_team():
		return False
	return not role_guard.is_restricted()


class SiteReport:
	"""What a customer may know about their site. Never the evidence or notes of the record."""

	def __init__(self, site: str):
		self.site = site
		self.incident = SiteSecurityIncident(DOCTYPE, site) if frappe.db.exists(DOCTYPE, site) else None

	def as_dict(self) -> dict:
		incident = self.incident
		last_seen = incident and incident.last_seen
		return {
			"site": self.site,
			"result": get_result(incident and incident.name, incident and incident.confidence),
			"breaches": incident.get_email_breaches(get_visible_breaches(incident)) if incident else [],
			"last_seen": last_seen and frappe.utils.format_datetime(last_seen, EMAIL_TIME_FORMAT),
			"timezone": get_timezone_label(),
			"actions": incident.get_completed_actions() if incident else [],
			"steps": [
				{"text": _(text), "done": self.is_step_done(field)} for field, text in CUSTOMER_STEPS.items()
			],
			"incident_page": INCIDENT_PAGE,
			"is_preview": not is_open_to_customers(),
		}

	def is_step_done(self, field: str) -> bool:
		if self.incident and self.incident.get(field) in ("Completed", "Not Required"):
			return True
		# Customers change the key in the dashboard, and nobody updates the record then
		return field == "encryption_key_rotated" and bool(
			frappe.db.exists("Site Encryption Key Rotation", {"site": self.site, "status": "Success"})
		)


def check_can_view_security_report(team: str) -> None:
	if not can_view_security_report(team):
		raise_not_permitted()


def raise_not_permitted() -> None:
	frappe.throw(
		_("Only team admins can see the security report. Ask your team owner or an admin."),
		frappe.PermissionError,
	)


def get_visible_breaches(incident: SiteSecurityIncident) -> list:
	visible_types = frappe.get_all("Security Breach Type", {"show_in_dashboard": 1}, pluck="name")
	return [row for row in incident.breaches if row.breach_type in visible_types]


def is_open_to_customers() -> bool:
	return bool(frappe.db.get_single_value("Press Settings", "show_site_security_reports"))


def get_team_sites(team: str) -> list[frappe._dict]:
	"""Sites that are not archived, and archived ones that have a record."""
	Site = frappe.qb.DocType("Site")
	Incident = frappe.qb.DocType(DOCTYPE)
	return (
		frappe.qb.from_(Site)
		.left_join(Incident)
		.on(Incident.site == Site.name)
		.select(Site.name, Site.host_name, Site.status, Incident.name.as_("incident"), Incident.confidence)
		.where(Site.team == team)
		.where((Site.status != "Archived") | Incident.name.isnotnull())
		.run(as_dict=True)
	)


def get_result(incident: str | None, confidence: str | None) -> str:
	if not incident:
		return NOTHING_SPECIFIC
	return UNCONFIRMED_RESULTS.get(confidence or "", AFFECTED)
