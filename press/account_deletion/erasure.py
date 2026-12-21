# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Delete the user of a confirmed Account Deletion Request, and the teams that they own.

Press erases the user with `UserErasure`, not with Frappe's redaction. Frappe renames the user, and
Press then updates the owner columns of every table, which scans every large table.

Staff accounts are deleted too. Each step is a row on the request. A job that fails leaves the
request in Confirmed, and the hourly retry continues from the first step that is not done. After
MAX_FAILURES the request is Failed, and staff retry it from Desk.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, cast

import frappe
from frappe import _
from frappe.sessions import delete_session, get_sessions_to_clear

from press.account_deletion.members import TeamMembers
from press.account_deletion.owned_teams import OwnedTeams
from press.account_deletion.user_erasure import UserErasure
from press.account_deletion.user_records import UserRecordRedaction
from press.utils.deleted_user import DELETED_USER, REDACTED
from press.utils.user import as_administrator

if TYPE_CHECKING:
	from collections.abc import Callable

	from press.press.doctype.account_deletion_request.account_deletion_request import (
		AccountDeletionRequest,
	)

DOCTYPE = "Account Deletion Request"
# A large team has many documents and mails to redact
ERASURE_TIMEOUT = 4 * 60 * 60
# A deploy or a timeout stops a job without a failure, so the hourly retry also restarts those
MAX_FAILURES = 3


def enqueue_erasure(name: str, enqueue_after_commit: bool = False):
	frappe.enqueue(
		"press.account_deletion.erasure.erase",
		name=name,
		queue="long",
		timeout=ERASURE_TIMEOUT,
		job_id=f"account_deletion||{name}",
		deduplicate=True,
		enqueue_after_commit=enqueue_after_commit,
	)


def retry_erasures():
	"""Hourly. The job id keeps a running job from starting twice."""
	for name in frappe.get_all(DOCTYPE, {"status": "Confirmed"}, pluck="name"):
		enqueue_erasure(name)


def erase(name: str):
	"""Staff can start the job without the roles that the erasure needs, so it works as Administrator."""
	request = get_request(name, for_update=True)
	if request.status != "Confirmed":
		return
	try:
		with as_administrator():
			erase_user(request)
			finish(request)
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="Account deletion", reference_doctype=DOCTYPE, reference_name=name)
		record_failure(request)


def finish(request: AccountDeletionRequest):
	"""The mail is queued with the address in the same commit. The request then no longer needs it.

	Legacy team names are emails, so the teams go too. The members and the verification hold emails.
	"""
	request.notify_user_after_deletion()
	values = {"status": "Deleted", "email": REDACTED, "teams": None, "members": None}
	request.db_set({**values, "verification": REDACTED})
	frappe.db.commit()  # nosemgrep


def record_failure(request: AccountDeletionRequest):
	failures = request.failures + 1
	status = "Failed" if failures >= MAX_FAILURES else "Confirmed"
	request.db_set({"failures": failures, "status": status}, commit=True)


def erase_user(request: AccountDeletionRequest):
	"""The steps that a failed run completed are skipped. Their data is gone, so a rerun would miss it."""
	email = str(request.email)
	owned_teams = OwnedTeams(email)
	teams = get_teams(request)
	members = TeamMembers(request)
	if not request.is_step_done("Owned Teams Erased"):
		members.record(owned_teams.teams)
	steps: dict[str, Callable[[], None]] = {
		"Owned Teams Disabled": owned_teams.disable,
		"Owned Teams Erased": owned_teams.erase,
		"User Records Redacted": UserRecordRedaction(email, teams).redact,
		"Sessions Ended": partial(end_sessions, email),
		"Teams Left": partial(leave_all_teams, email),
		"User Erased": UserErasure(email, teams).erase,
		"Legacy Team Renamed": partial(rename_legacy_team, email, str(request.name)),
		"Member Accounts Deleted": partial(delete_member_accounts, members),
	}
	request.add_steps(list(steps))
	for step, run in steps.items():
		if request.is_step_pending(step):
			run()
			request.complete_step(step)


def delete_member_accounts(members: TeamMembers):
	"""The step commits, and the jobs of the members start after it."""
	for name in members.delete_accounts():
		enqueue_erasure(name, enqueue_after_commit=True)


def get_teams(request: AccountDeletionRequest) -> list[str]:
	"""The teams that the user owns or is a member of now, and those that an earlier failed run recorded.

	The erasure removes the memberships, so a retry reads them from the request.
	"""
	email = request.email
	teams = set((request.teams or "").split())
	teams.update(frappe.get_all("Team Member", {"user": email, "parenttype": "Team"}, pluck="parent"))
	teams.update(frappe.get_all("Team", {"user": email}, pluck="name"))
	request.db_set("teams", "\n".join(sorted(teams)), commit=True)
	return sorted(teams)


def end_sessions(user: str):
	# Frappe returns at most 100 sessions at a time
	while sessions := get_sessions_to_clear(user, force=True):
		if frappe.flags.read_only:
			# Frappe deletes no session then, so the loop would not end
			frappe.throw(_("Cannot end sessions in read-only mode"))
		for session in sessions:
			delete_session(session, reason="Account deletion confirmed")


def leave_all_teams(user: str):
	"""The user can be a member of teams that they do not own. Their profile goes, so they leave."""
	for child, parent in (("Team Member", "Team"), ("Press Role User", "Press Role")):
		rows = {"parenttype": parent, "user": user}
		parents = frappe.get_all(child, rows, pluck="parent", distinct=True)
		frappe.db.delete(child, rows)
		# A raw delete leaves the cached parent with the member in it
		for name in parents:
			frappe.clear_document_cache(parent, name)


def rename_legacy_team(email: str, new_name: str):
	"""Teams from before hash names carry the owner's email as their name.

	Only a team that the user owned, which the erasure gave to the placeholder user.
	"""
	if frappe.db.get_value("Team", email, "user") != DELETED_USER:
		return
	frappe.rename_doc("Team", email, new_name, force=True, show_alert=False)
	# Frappe logs each rename with the old name, which is the owner's email
	frappe.db.delete(
		"Comment", {"reference_doctype": "Team", "reference_name": new_name, "comment_type": "Edit"}
	)


def get_request(name: str, for_update: bool = False) -> AccountDeletionRequest:
	return cast("AccountDeletionRequest", frappe.get_doc(DOCTYPE, name, for_update=for_update))
