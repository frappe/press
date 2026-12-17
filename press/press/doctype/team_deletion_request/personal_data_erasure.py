# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Delete the user of a Personal Data Deletion Request as soon as the owner confirms it.

The signed link in the mail opens a page with a button and changes nothing, because mail
scanners open links. The button posts the same signed query, and the post starts the deletion.

Press erases the user as a team deletion does, not with Frappe's redaction. Frappe renames the
user, and Press then updates the owner columns of every table, which scans every large table.

Staff accounts are deleted too. A team owner cannot confirm while a team has active sites,
servers or unpaid invoices, and the request stays open until they fix it. See `owned_teams`.
A job that fails leaves the request in Pending Approval with a comment. Staff can then run
Trigger Data Deletion in Desk.
"""

from __future__ import annotations

import hmac
from contextlib import nullcontext
from functools import partial
from typing import TYPE_CHECKING, cast

import frappe
from frappe import _
from frappe.sessions import delete_session, get_csrf_token, get_sessions_to_clear
from frappe.utils.verified_command import get_signed_params, verify_request
from markupsafe import Markup  # type: ignore[import-not-found]

from press.press.doctype.team_deletion_request.owned_teams import OwnedTeams
from press.press.doctype.team_deletion_request.team_deletion_request import leave_all_teams
from press.press.doctype.team_deletion_request.timing import Timing
from press.press.doctype.team_deletion_request.user_erasure import (
	Column,
	UserErasure,
	get_audit_columns,
	get_columns,
)
from press.press.doctype.team_deletion_request.user_records import UserRecordRedaction
from press.utils.user import as_administrator

if TYPE_CHECKING:
	from press.press.doctype.team_deletion_request.personal_data_deletion import (
		PressPersonalDataDeletionRequest as PersonalDataDeletionRequest,
	)

DOCTYPE = "Personal Data Deletion Request"
ERASURE_TIMEOUT = 60 * 60
DELETE_ACCOUNT = "/api/method/press.press.doctype.team_deletion_request.personal_data_erasure.delete_account"

CONFIRMATION_PAGES = {
	"invalid": ("Link invalid", "This link is invalid. Open the link in the email again.", "red"),
	"expired": (
		"Link expired",
		"This link has expired. To delete your account, send a new request.",
		"red",
	),
	"used": (
		"Request already confirmed",
		"You already confirmed this request. We email you when your account is deleted.",
		"blue",
	),
	"active": (
		"Active sites or servers",
		"You own a team with active sites or servers. Drop them or move them to another team, then"
		" open the link in the email again and click Delete My Account.",
		"orange",
	),
	"unpaid": (
		"Unpaid invoices",
		"You own a team with unpaid invoices, or with a payment that is still in progress. Pay them in"
		" the Frappe Cloud dashboard or wait for the payment, then open the link in the email again"
		" and click Delete My Account.",
		"orange",
	),
	"confirmed": (
		"Request confirmed",
		"We are deleting your account and your personal data now. We will email you when it is done.",
		"green",
	),
}

FAILURE_COMMENT = "The deletion failed. See the Error Log, then run Trigger Data Deletion."
# The erasure removes the memberships, so a retry reads the teams from this comment
TEAMS_COMMENT = "Teams of the user: "


# Guest: the signed link is the only credential. This page writes nothing. Replaces Frappe's
# confirm_deletion through override_whitelisted_methods, so the links of Frappe and Press come here.
@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: guest-whitelisted-method
def confirm_deletion(email: str, name: str, host_name: str) -> None:
	if not verify_request():
		return
	if page := get_closed_page(name) or get_blocked_page(email):
		respond(page)
		return

	form = Markup(
		'<p>{message}</p><form method="post" action="{action}">'
		'<input type="hidden" name="csrf_token" value="{csrf}">'
		'<button type="submit" class="btn btn-primary btn-sm btn-block">{button}</button></form>'
	).format(
		message=_(
			"Confirm that you want to delete your Frappe Cloud account and your personal data."
			" This cannot be undone."
		),
		action=f"{DELETE_ACCOUNT}?{frappe.safe_decode(frappe.request.query_string)}",
		csrf=get_csrf_token(),
		button=_("Delete My Account"),
	)
	frappe.respond_as_web_page(_("Delete your account"), form, primary_action="")


# Guest: the owner may be logged out. The signed query string is checked before any change.
@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep: guest-whitelisted-method
def delete_account(email: str, name: str, host_name: str) -> None:
	query = frappe.safe_decode(frappe.request.query_string)
	signed = get_signed_params({"email": email, "name": name, "host_name": host_name})
	page = confirm(name, email) if hmac.compare_digest(query.encode(), signed.encode()) else "invalid"
	respond(page)


def confirm(name: str, email: str) -> str:
	"""Return the page to show."""
	if page := get_closed_page(name):
		return page
	request = get_request(name, for_update=True)
	if request.status != "Pending Verification":
		return "used"
	if request.email != email:
		return "invalid"
	if page := get_blocked_page(email, settle_invoices=True):
		return page
	request.status = "Pending Approval"
	# The signed link proves that the caller owns the email address of this request
	request.save(ignore_permissions=True)  # nosemgrep: frappe-ignore-permissions
	frappe.db.commit()  # nosemgrep
	try:
		enqueue_erasure(name)
	except Exception:
		# The request stays in Pending Approval, where staff can see it in Desk
		frappe.log_error(title="Personal data deletion confirmation")
	return "confirmed"


def get_closed_page(name: str) -> str | None:
	# Frappe deletes the requests that stay unverified for a week
	if not frappe.db.exists(DOCTYPE, name):
		return "expired"
	if frappe.db.get_value(DOCTYPE, name, "status") != "Pending Verification":
		return "used"
	return None


def get_blocked_page(email: str, settle_invoices: bool = False) -> str | None:
	"""The request stays open, so the owner can confirm again after they fix it.

	Only the button settles invoices, because the link changes nothing.
	"""
	teams = OwnedTeams(email)
	if teams.has_active_resources():
		return "active"
	if settle_invoices and not teams.settle_invoices():
		return "unpaid"
	return None


def respond(page: str):
	title, message, color = CONFIRMATION_PAGES[page]
	frappe.respond_as_web_page(_(title), _(message), indicator_color=color)


def enqueue_erasure(name: str, enqueue_after_commit: bool = False):
	frappe.enqueue(
		"press.press.doctype.team_deletion_request.personal_data_erasure.erase",
		name=name,
		queue="long",
		timeout=ERASURE_TIMEOUT,
		job_id=f"personal_data_deletion||{name}",
		deduplicate=True,
		enqueue_after_commit=enqueue_after_commit,
	)


def erase(name: str):
	"""The job runs as the Guest who confirmed, so it works as Administrator."""
	request = get_request(name, for_update=True)
	if request.status != "Pending Approval":
		return
	account = bool(frappe.db.exists("User", request.email))
	try:
		with as_administrator():
			if account:
				erase_user(request)
		request.db_set("status", "Deleted")
		frappe.db.commit()  # nosemgrep
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="Personal data deletion", reference_doctype=DOCTYPE, reference_name=name)
		request.add_comment("Comment", FAILURE_COMMENT)
		frappe.db.commit()  # nosemgrep
		return
	request.notify_user_after_deletion(account=account)
	# The mail is queued with the address, so the request no longer needs it
	request.db_set("email", request.name)


def erase_user(request: PersonalDataDeletionRequest):
	owned_teams = OwnedTeams(request.email)
	teams = get_teams(request)
	steps = {
		"Owned Teams Disabled": owned_teams.disable,
		"Billing Data Erased": owned_teams.erase_billing_data,
		"User Records Redacted": UserRecordRedaction(request.email, [*owned_teams.teams, *teams]).redact,
		"Sessions Ended": partial(end_sessions, request.email),
		"Teams Left": partial(leave_all_teams, request.email),
		"User Erased": SingleUserErasure(request.email, teams).erase,
	}
	request.add_erasure_steps(list(steps))
	for step, run in steps.items():
		run()
		request.complete_step(step)


def get_teams(request: PersonalDataDeletionRequest) -> list[str]:
	"""The teams of the user now, and those that an earlier failed run recorded."""
	teams = frappe.get_all("Team Member", {"user": request.email, "parenttype": "Team"}, pluck="parent")
	if teams:
		request.add_comment("Comment", TEAMS_COMMENT + ", ".join(teams))
		frappe.db.commit()  # nosemgrep
	filters = {
		"reference_doctype": DOCTYPE,
		"reference_name": request.name,
		"comment_type": "Comment",
		"content": ("like", f"{TEAMS_COMMENT}%"),
	}
	recorded = frappe.get_all("Comment", filters, pluck="content")
	return sorted({team for content in recorded for team in content.removeprefix(TEAMS_COMMENT).split(", ")})


class SingleUserErasure(UserErasure):
	"""A user outside a team deletion: no step timings, no progress to resume.

	A retry erases again from the start. Rows that a column already erased no longer match.
	"""

	def __init__(self, user: str, teams: list[str]):
		self.team = None
		self.teams = teams
		self.user = user
		self.erased: set[str] = set()

	def get_columns(self) -> list[Column]:
		"""Large tables without an index on the column are erased in each team of the user."""
		columns = get_columns(None)
		for team in self.teams:
			columns += [column for column in get_audit_columns(team) if column.team]
		return columns

	def record_duration(self, column: Column):
		return nullcontext(Timing())

	def mark_erased(self, key: str):
		"""Each team has its own column for the same key, so nothing is skipped."""


def end_sessions(user: str):
	# Frappe returns at most 100 sessions at a time
	while sessions := get_sessions_to_clear(user, force=True):
		if frappe.flags.read_only:
			# Frappe deletes no session then, so the loop would not end
			frappe.throw(_("Cannot end sessions in read-only mode"))
		for session in sessions:
			delete_session(session, reason="Account deletion confirmed")


def get_request(name: str, for_update: bool = False) -> PersonalDataDeletionRequest:
	return cast("PersonalDataDeletionRequest", frappe.get_doc(DOCTYPE, name, for_update=for_update))
