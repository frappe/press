# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Confirm a Personal Data Deletion Request from the link in the mail.

The signed link opens a page with a button and changes nothing, because mail scanners open links.
The button posts the same signed query. The post locks the account and starts the deletion.

A team owner cannot confirm while a team has active sites, servers or unpaid invoices. The request
stays open until they fix it. See `owned_teams`.
"""

from __future__ import annotations

import hmac

import frappe
from frappe import _
from frappe.sessions import get_csrf_token
from frappe.utils.file_lock import LockTimeoutError
from frappe.utils.synchronization import filelock
from frappe.utils.verified_command import get_signed_params, verify_request
from markupsafe import Markup  # type: ignore[import-not-found]

from press.account_deletion.erasure import DOCTYPE, end_sessions, enqueue_erasure, get_request
from press.account_deletion.owned_teams import OwnedTeams

DELETE_ACCOUNT = "/api/method/press.account_deletion.confirmation.delete_account"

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
			"Confirm that you want to delete your Frappe Cloud account, the teams that you own and your"
			" personal data. This cannot be undone."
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
	"""Return the page to show.

	Paying an invoice commits, which ends the row lock. The file lock keeps a second click out.
	"""
	if page := get_closed_page(name):
		return page
	if frappe.db.get_value(DOCTYPE, name, "email") != email:
		return "invalid"
	try:
		with filelock(f"personal_data_deletion_confirmation_{name}", timeout=0):
			return confirm_locked(name, email)
	except LockTimeoutError:
		return "used"


def confirm_locked(name: str, email: str) -> str:
	request = get_request(name, for_update=True)
	if request.status != "Pending Verification":
		return "used"
	if page := get_blocked_page(email, settle_invoices=True):
		return page
	request.status = "Pending Approval"
	# The signed link proves that the caller owns the email address of this request
	request.save(ignore_permissions=True)  # nosemgrep: frappe-ignore-permissions
	lock_account(email)
	frappe.db.commit()  # nosemgrep
	try:
		enqueue_erasure(name)
	except Exception:
		# The hourly retry picks up the request
		frappe.log_error(title="Personal data deletion confirmation")
	return "confirmed"


def lock_account(email: str):
	"""Staff who put the request on hold enable the user again."""
	frappe.db.set_value("User", email, "enabled", 0)
	end_sessions(email)
	if frappe.session.user == email:
		# Frappe saves the session after the response, which would bring back the deleted one
		frappe.local.session_obj = None
		if login_manager := getattr(frappe.local, "login_manager", None):
			login_manager.clear_cookies()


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
