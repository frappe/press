# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""A request to delete a Frappe Cloud account, which support staff create and verify.

1. A user asks support to delete their account. Staff verify that the owner of the email address
   asks, then create the request with a note of how they verified it.
2. Staff click Start Deletion. The owner must first drop or move the sites and servers of the teams
   that they own, and pay the invoices. The account is then disabled and its sessions end.
3. A job erases the teams that the user owns, removes the user from every other team, erases the
   user, and mails the owner. `press.account_deletion.erasure` holds the job.
4. The job then makes a request for each member of the owned teams who is in no other team.

An owner can also ask in the dashboard. `press.account_deletion.schedule` then disables their teams
and starts the deletion after a grace period, unless they restore the account first.
"""

from __future__ import annotations

from contextlib import contextmanager

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime, validate_email_address
from frappe.utils.file_lock import LockTimeoutError
from frappe.utils.synchronization import filelock

from press.account_deletion.erasure import end_sessions, enqueue_erasure
from press.account_deletion.owned_teams import OwnedTeams

FRAPPE_WEB_FORM = "request-to-delete-data"
# The buttons and the job change these. A save from the form or the API must not.
PROTECTED_FIELDS = (
	"status",
	"delete_after",
	"disabled_teams",
	"failures",
	"teams",
	"members",
	"deleted_with",
	"verified_by",
	"verified_on",
)


class AccountDeletionRequest(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from press.press.doctype.account_deletion_step.account_deletion_step import AccountDeletionStep

		delete_after: DF.Datetime | None
		deleted_with: DF.Link | None
		disabled_teams: DF.SmallText | None
		email: DF.Data
		failures: DF.Int
		members: DF.SmallText | None
		status: DF.Literal["Pending", "Scheduled", "Confirmed", "Deleted", "Failed"]
		steps: DF.Table[AccountDeletionStep]
		teams: DF.SmallText | None
		verification: DF.SmallText
		verified_by: DF.Link | None
		verified_on: DF.Datetime | None
	# end: auto-generated types

	def validate(self):
		self.validate_protected_fields()
		if self.is_new() or self.status == "Pending":
			self.validate_pending()
		elif not self.is_new() and (
			self.has_value_changed("email") or self.has_value_changed("verification")
		):
			frappe.throw(_("The email and the verification cannot change after the deletion starts."))

	def validate_protected_fields(self):
		if self.flags.starting_deletion:
			return
		before = self.get_doc_before_save() or frappe._dict(status="Pending")
		for field in PROTECTED_FIELDS:
			if (before.get(field) or None) != (self.get(field) or None):
				frappe.throw(_("Only Start Deletion can change {0}.").format(_(self.meta.get_label(field))))

	def validate_pending(self):
		self.email = self.email.strip()
		validate_email_address(self.email, throw=True)
		if not frappe.db.exists("User", self.email):
			frappe.throw(_("No account uses the email {0}.").format(self.email))
		self.validate_no_other_request()

	def validate_no_other_request(self):
		filters = {"email": self.email, "status": ("!=", "Deleted"), "name": ("!=", self.name)}
		if other := frappe.db.get_value(self.doctype, filters):
			frappe.throw(_("The request {0} is open for this email already.").format(other))

	def on_trash(self):
		# A restore deletes the scheduled request of the owner
		if self.status not in ("Pending", "Scheduled"):
			frappe.throw(_("Only a request that has not started can be deleted."))

	@frappe.whitelist()
	def start_deletion(self):
		"""Paying an invoice commits, which ends the row lock. The file lock keeps a second click out."""
		self.check_permission("write")
		with self.lock_request():
			self.start_locked()

	@contextmanager
	def lock_request(self):
		"""The start and the restore of a scheduled deletion wait for each other."""
		try:
			with filelock(f"account_deletion_request_{self.name}", timeout=0):
				yield
		except LockTimeoutError:
			frappe.throw(_("The deletion is starting already."))

	def start_locked(self):
		# A plain read can miss a restore that committed after this transaction began
		frappe.db.get_value(self.doctype, self.name, "status", for_update=True)
		self.reload()
		if self.status not in ("Pending", "Scheduled"):
			frappe.throw(_("The deletion has started already."))
		validate_owned_teams(self.email)
		if self.status == "Pending":
			# The owner verified a scheduled request in the dashboard
			self.update({"verified_by": frappe.session.user, "verified_on": now_datetime()})
		self.status = "Confirmed"
		self.flags.starting_deletion = True
		self.save()
		lock_account(self.email)
		frappe.db.commit()  # nosemgrep
		try:
			enqueue_erasure(str(self.name))
		except Exception:
			# The hourly retry picks up the request
			frappe.log_error(title="Account deletion start", reference_doctype=self.doctype)

	@frappe.whitelist()
	def retry_deletion(self):
		self.check_permission("write")
		self.reload()
		if self.status != "Failed":
			frappe.throw(_("Only a failed deletion can be retried."))
		self.db_set({"status": "Confirmed", "failures": 0})
		# The job must see the committed request
		enqueue_erasure(str(self.name), enqueue_after_commit=True)

	def add_steps(self, steps: list[str]):
		"""A retry keeps the rows of the failed run."""
		existing = {row.step for row in self.steps}
		for step in steps:
			if step not in existing:
				self.append("steps", {"step": step, "status": "Pending"})
		# Only the erasure job calls this, and it runs as Administrator
		self.save(ignore_permissions=True)
		frappe.db.commit()  # nosemgrep

	def is_step_pending(self, step: str) -> bool:
		return any(row.step == step and row.status == "Pending" for row in self.steps)

	def is_step_done(self, step: str) -> bool:
		return any(row.step == step and row.status == "Done" for row in self.steps)

	def complete_step(self, step: str):
		"""Commit with the work of the step, so that a failed run shows where it stopped."""
		row = next(row for row in self.steps if row.step == step)
		row.db_set("status", "Done", commit=True)

	def notify_user_after_deletion(self):
		# A member deleted with the teams of an owner did not ask for it
		if self.deleted_with:
			return
		frappe.sendmail(
			recipients=self.email,
			subject=_("Your Frappe Cloud account is deleted"),
			template="account_deletion_complete",
		)


def validate_owned_teams(email: str):
	"""Press never drops the sites or servers of a team for its owner."""
	teams = OwnedTeams(email)
	teams.validate_no_active_resources()
	if not teams.settle_invoices():
		frappe.throw(_("A team of the user has unpaid invoices. The owner must pay them first."))


def lock_account(email: str):
	frappe.db.set_value("User", email, "enabled", 0)
	end_sessions(email)
	if frappe.session.user == email:
		# Frappe saves the session after the response, which would bring back the deleted one
		frappe.local.session_obj = None
		if login_manager := getattr(frappe.local, "login_manager", None):
			login_manager.clear_cookies()


def unpublish_frappe_web_form():
	"""After every migrate. Frappe's form takes requests from anyone, and Press takes them through support."""
	from frappe.website.doctype.web_form.web_form import get_published_web_forms

	if frappe.db.get_value("Web Form", FRAPPE_WEB_FORM, "published"):
		frappe.db.set_value("Web Form", FRAPPE_WEB_FORM, "published", 0, update_modified=False)
		# redis_cache adds clear_cache, which the type checkers cannot see
		get_published_web_forms.clear_cache()  # type: ignore
