# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Delete the user of a confirmed Personal Data Deletion Request, and the teams that they own.

Press erases the user with `UserErasure`, not with Frappe's redaction. Frappe renames the user, and
Press then updates the owner columns of every table, which scans every large table.

Staff accounts are deleted too. Each step is a row on the request. A job that fails leaves the
request in Pending Approval with a comment. The hourly retry, or Trigger Data Deletion in Desk,
continues from the first step that is not done. The hourly retry stops after MAX_FAILURES.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, cast

import frappe
from frappe import _
from frappe.sessions import delete_session, get_sessions_to_clear

from press.account_deletion.owned_teams import OwnedTeams
from press.account_deletion.user_erasure import UserErasure
from press.account_deletion.user_records import UserRecordRedaction
from press.utils.deleted_user import DELETED_USER
from press.utils.user import as_administrator

if TYPE_CHECKING:
	from collections.abc import Callable

	from press.account_deletion.request import PressPersonalDataDeletionRequest

DOCTYPE = "Personal Data Deletion Request"
# A large team has many documents and mails to redact
ERASURE_TIMEOUT = 4 * 60 * 60

# A deploy or a timeout stops a job without a failure comment, so the hourly retry also restarts those
MAX_FAILURES = 3
FAILURE_COMMENT = (
	f"The deletion failed. It is retried every hour, up to {MAX_FAILURES} times. See the Error Log."
)
# The erasure removes the memberships, so a retry reads the teams from this comment
TEAMS_COMMENT = "Teams of the user: "


def enqueue_erasure(name: str, enqueue_after_commit: bool = False):
	frappe.enqueue(
		"press.account_deletion.erasure.erase",
		name=name,
		queue="long",
		timeout=ERASURE_TIMEOUT,
		job_id=f"personal_data_deletion||{name}",
		deduplicate=True,
		enqueue_after_commit=enqueue_after_commit,
	)


def retry_erasures():
	"""Hourly. The job id keeps a running job from starting twice."""
	for name in frappe.get_all(DOCTYPE, {"status": "Pending Approval"}, pluck="name"):
		if count_failures(name) < MAX_FAILURES:
			enqueue_erasure(name)


def erase(name: str):
	"""The job runs as the Guest who confirmed, so it works as Administrator."""
	request = get_request(name, for_update=True)
	if request.status != "Pending Approval":
		return
	# A run that failed after the user erasure leaves its steps, but no user
	erased = any(row.document_type == "User Erased" for row in request.deletion_steps)
	account = erased or bool(frappe.db.exists("User", request.email))
	try:
		with as_administrator():
			if account:
				erase_user(request)
			finish(request, account)
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="Personal data deletion", reference_doctype=DOCTYPE, reference_name=name)
		request.add_comment("Comment", FAILURE_COMMENT)
		frappe.db.commit()  # nosemgrep


def finish(request: PressPersonalDataDeletionRequest, account: bool):
	"""The mail is queued with the address in the same commit. The request then no longer needs it."""
	request.notify_user_after_deletion(account=account)
	request.db_set({"status": "Deleted", "email": request.name})
	frappe.db.delete("Comment", get_teams_comment_filters(request))
	frappe.db.commit()  # nosemgrep


def erase_user(request: PressPersonalDataDeletionRequest):
	"""The steps that a failed run completed are skipped. Their data is gone, so a rerun would miss it."""
	email = str(request.email)
	owned_teams = OwnedTeams(email)
	teams = get_teams(request)
	steps: dict[str, Callable[[], None]] = {
		"Owned Teams Disabled": owned_teams.disable,
		"Owned Teams Erased": owned_teams.erase,
		"User Records Redacted": UserRecordRedaction(email, teams).redact,
		"Sessions Ended": partial(end_sessions, email),
		"Teams Left": partial(leave_all_teams, email),
		"User Erased": UserErasure(email, teams).erase,
		"Legacy Team Renamed": partial(rename_legacy_team, email, str(request.name)),
	}
	request.add_erasure_steps(list(steps))
	for step, run in steps.items():
		if request.is_step_pending(step):
			run()
			request.complete_step(step)


def get_teams(request: PressPersonalDataDeletionRequest) -> list[str]:
	"""The teams that the user owns or is a member of now, and those that an earlier failed run recorded.

	Legacy team names are emails, so `finish` deletes the record.
	"""
	email = request.email
	teams = frappe.get_all("Team Member", {"user": email, "parenttype": "Team"}, pluck="parent")
	teams += frappe.get_all("Team", {"user": email}, pluck="name")
	if teams:
		request.add_comment("Comment", TEAMS_COMMENT + ", ".join(sorted(set(teams))))
		frappe.db.commit()  # nosemgrep
	recorded = frappe.get_all("Comment", get_teams_comment_filters(request), pluck="content")
	return sorted({team for content in recorded for team in content.removeprefix(TEAMS_COMMENT).split(", ")})


def get_teams_comment_filters(request: PressPersonalDataDeletionRequest) -> dict:
	return {
		"reference_doctype": DOCTYPE,
		"reference_name": request.name,
		"comment_type": "Comment",
		"content": ("like", f"{TEAMS_COMMENT}%"),
	}


def count_failures(name: str) -> int:
	filters = {"reference_doctype": DOCTYPE, "reference_name": name, "content": FAILURE_COMMENT}
	return frappe.db.count("Comment", filters)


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


def get_request(name: str, for_update: bool = False) -> PressPersonalDataDeletionRequest:
	return cast("PressPersonalDataDeletionRequest", frappe.get_doc(DOCTYPE, name, for_update=for_update))
