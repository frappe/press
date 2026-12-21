# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""An owner deletes their account in the dashboard.

Like a disabled account, the teams of the owner are disabled at once. The owner can log in and
restore the account during the grace period. The hourly job then starts the deletion, which runs as
for a request from support. The owner drops the sites and servers and pays the invoices first.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import frappe
from frappe import _
from frappe.utils import add_days, now_datetime

from press.account_deletion.erasure import DOCTYPE, get_request
from press.account_deletion.owned_teams import OwnedTeams, count_active, has_unpaid_invoices
from press.press.doctype.team.team import Team
from press.utils import get_disabled_team_of_user

if TYPE_CHECKING:
	from press.press.doctype.account_deletion_request.account_deletion_request import (
		AccountDeletionRequest,
	)

GRACE_PERIOD_DAYS = 7


def schedule_deletion(email: str) -> AccountDeletionRequest:
	lock_owner(email)
	teams = OwnedTeams(email)
	validate_requirements(teams)
	request = create_request(email, get_enabled(teams.teams))
	disable_teams(request)
	return request


def lock_owner(email: str):
	"""Two clicks at once wait here for each other, and the second finds the request of the first.

	The locking read sees the latest commit, which the plain read of the duplicate check can miss.
	"""
	frappe.db.get_value("User", email, "name", for_update=True)
	filters = {"email": email, "status": ("!=", "Deleted")}
	if other := frappe.db.get_value(DOCTYPE, filters, for_update=True):
		frappe.throw(_("The request {0} is open for this email already.").format(other))


def get_enabled(teams: list[str]) -> list[str]:
	if not teams:
		return []
	return frappe.get_all("Team", {"name": ("in", teams), "enabled": 1}, pluck="name", order_by="creation")


def validate_requirements(teams: OwnedTeams):
	"""The dashboard shows each of these before the owner can confirm."""
	teams.validate_no_active_resources()
	if any(has_unpaid_invoices(team) for team in teams.teams):
		frappe.throw(_("A team of the user has unpaid invoices. The owner must pay them first."))


def create_request(email: str, teams: list[str]) -> AccountDeletionRequest:
	request = cast(
		"AccountDeletionRequest",
		frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"email": email,
				"status": "Scheduled",
				"verification": _("The owner asked in the dashboard."),
				"delete_after": add_days(now_datetime(), GRACE_PERIOD_DAYS),
				"disabled_teams": "\n".join(teams),
				"verified_by": email,
				"verified_on": now_datetime(),
			}
		),
	)
	request.flags.starting_deletion = True
	# The owner is not staff. The API checked that they own the account.
	request.insert(ignore_permissions=True)
	return request


def disable_teams(request: AccountDeletionRequest):
	"""All of them, so that the owner logs in to the restore dialog and not to another team."""
	for name in get_disabled_teams(request):
		# A restore keeps the cards, and the erasure detaches them on Stripe
		Team("Team", name).disable_account(keep_cards=True)


def get_disabled_teams(request) -> list[str]:
	return (request.disabled_teams or "").split()


def get_scheduled_request(email: str) -> str | None:
	return frappe.db.get_value(DOCTYPE, {"email": email, "status": "Scheduled"})


def get_deletion_date(email: str) -> str | None:
	"""A string, because the dashboard boot renders each value as JSON in a template."""
	delete_after = frappe.db.get_value(DOCTYPE, {"email": email, "status": "Scheduled"}, "delete_after")
	return str(delete_after) if delete_after else None


def get_teams_to_restore(email: str) -> list[str]:
	"""The teams that the scheduled deletion disabled. A team that staff disabled stays disabled.

	Without a scheduled deletion, the account that the owner disabled.
	"""
	if name := get_scheduled_request(email):
		teams = get_disabled_teams(frappe.db.get_value(DOCTYPE, name, ["disabled_teams"], as_dict=True))
		return frappe.get_all("Team", {"name": ("in", teams), "enabled": 0}, pluck="name") if teams else []
	team = get_disabled_team_of_user(email)
	return [team] if team else []


def cancel_scheduled_deletion(email: str):
	"""When a team of the owner is enabled again, from the restore dialog or from Desk.

	The request is deleted. Deleted Documents keeps a copy.
	"""
	for name in frappe.get_all(DOCTYPE, {"email": email, "status": "Scheduled"}, pluck="name"):
		request = get_request(name)
		with request.lock_request():
			# The row lock waits for a start that has not committed, and then reads its status
			status = frappe.db.get_value(DOCTYPE, name, "status", for_update=True)
			if status != "Scheduled":
				frappe.throw(_("The deletion has started already. The account cannot be restored."))
			# The owner is not staff, and the restore checked that the request is theirs
			request.delete(ignore_permissions=True)


def start_scheduled_deletions():
	"""Hourly. A start that fails stays Scheduled, and the next hour tries again."""
	filters = {"status": "Scheduled", "delete_after": ("<=", now_datetime())}
	for name in frappe.get_all(DOCTYPE, filters, pluck="name"):
		try:
			request = get_request(name)
			with request.lock_request():
				request.start_locked()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(
				title="Account deletion: scheduled start", reference_doctype=DOCTYPE, reference_name=name
			)


def get_deletion_requirements(email: str) -> list[dict]:
	"""What blocks the deletion, for each team that the user owns."""
	teams = frappe.get_all("Team", {"user": email}, ["name", "team_title"], order_by="creation")
	return [
		{
			"team": team.name,
			"title": team.team_title or team.name,
			"sites": count_active("Site", team.name),
			"servers": count_active("Server", team.name),
			"unpaid_invoices": has_unpaid_invoices(team.name),
		}
		for team in teams
	]
