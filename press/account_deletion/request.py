# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Frappe's generic account deletion flow on Frappe Cloud: no staff approval, no email to staff.

1. Anyone enters an email address on the web form /request-for-account-deletion. Frappe creates a
   Personal Data Deletion Request in Pending Verification and mails a signed link to that address.
   Frappe deletes the requests that stay unverified for 7 days.
2. The owner of the address opens the link and clicks Delete My Account. The request moves to
   Pending Approval and a job starts at once. Frappe would wait for a System Manager here, and
   email all of them.
3. The job erases the teams that the user owns, removes the user from every other team, erases
   the user, and mails the owner.

`confirmation` holds step 2 and `erasure` step 3. This module holds the copy and the emails.
"""

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.website.doctype.personal_data_deletion_request.personal_data_deletion_request import (
	PersonalDataDeletionRequest,
)

from press.utils.deleted_user import DELETED_USER, REDACTED

WEB_FORM = "request-to-delete-data"
UNVERIFIED_DAYS = 7

# The values that take the place of the personal data, never the data itself
ANONYMIZATION_MATRIX = {"Email": DELETED_USER, "Name": REDACTED}

WEB_FORM_COPY = {
	"introduction_text": (
		"<p>Use this form to delete your Frappe Cloud account and the personal data that we keep"
		" about you.</p>"
		"<ol>"
		"<li>Enter the email address of your account. We send a confirmation link to this address.</li>"
		f"<li>Open the link within {UNVERIFIED_DAYS} days, then click Delete My Account.</li>"
		"<li>We delete your account, the teams that you own and your personal data at once, and email"
		" you when it is done.</li>"
		"</ol>"
		'<p>To get a copy of your data instead, <a href="/request-data">request your data</a>.</p>'
	),
	"success_title": "Check your email",
	"success_message": (
		"We sent a confirmation link to the email address that you entered. Open the link within"
		f" {UNVERIFIED_DAYS} days to confirm your request. If you cannot find the email, look in your"
		" spam folder."
	),
}


class PressPersonalDataDeletionRequest(PersonalDataDeletionRequest):
	"""Set through override_doctype_class. The Frappe of Frappe Cloud has no extend_doctype_class."""

	def send_verification_mail(self):
		frappe.sendmail(
			recipients=self.email,
			subject=_("Confirm your request to delete your Frappe Cloud account"),
			template="account_deletion_request",
			args={
				"link": self.generate_url_for_confirmation(),
				"days": UNVERIFIED_DAYS,
			},
		)

	@frappe.whitelist()
	def trigger_data_deletion(self):
		"""The button in Desk. Frappe's redaction fails on Press, so this runs the Press erasure."""
		from press.account_deletion.erasure import enqueue_erasure

		frappe.only_for("System Manager")
		if self.status != "Pending Approval":
			frappe.throw(_("Only a confirmed request in Pending Approval can be deleted."))
		# The job must see the committed request
		enqueue_erasure(str(self.name), enqueue_after_commit=True)

	def notify_system_managers(self):
		"""Frappe emails every System Manager. On Frappe Cloud the deletion needs no approval."""

	def add_erasure_steps(self, steps: list[str]):
		"""Frappe's steps follow `user_data_fields`, which the Press erasure does not use.

		A retry keeps the rows of the failed run.
		"""
		existing = {row.document_type for row in self.deletion_steps}
		for step in steps:
			if step not in existing:
				self.append("deletion_steps", {"document_type": step, "status": "Pending"})
		self.anonymization_matrix = json.dumps(ANONYMIZATION_MATRIX, indent=4)
		# Only the erasure job calls this, and it runs as Administrator
		self.save(ignore_permissions=True)
		frappe.db.commit()  # nosemgrep

	def is_step_pending(self, step: str) -> bool:
		return any(row.document_type == step and row.status == "Pending" for row in self.deletion_steps)

	def complete_step(self, step: str):
		"""Commit with the work of the step, so that a failed run shows where it stopped."""
		row = next(row for row in self.deletion_steps if row.document_type == step)
		row.db_set("status", "Deleted", commit=True)

	def notify_user_after_deletion(self, account: bool = True):
		frappe.sendmail(
			recipients=self.email,
			subject=_("Your Frappe Cloud account is deleted"),
			template="account_deletion_complete",
			args={"account": account},
		)


def set_web_form_copy():
	"""Frappe owns the web form and syncs it from its JSON, so set the copy after every migrate."""
	if frappe.db.exists("Web Form", WEB_FORM):
		frappe.db.set_value("Web Form", WEB_FORM, dict(WEB_FORM_COPY), update_modified=False)
