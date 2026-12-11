# Copyright (c) 2021, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.sessions import clear_sessions
from frappe.utils.verified_command import get_signed_params
from frappe.website.doctype.personal_data_deletion_request.personal_data_deletion_request import (
	PersonalDataDeletionRequest,
)
from rq.timeouts import JobTimeoutException

from press.press.doctype.team.team import Team
from press.press.doctype.team_deletion_request.payment_erasure import StripeErasure, erase_razorpay_data
from press.press.doctype.team_deletion_request.team_redaction import TeamRedaction
from press.press.doctype.team_deletion_request.user_erasure import UserErasure
from press.utils.deleted_user import DELETED_USER

# Each step sets its flag when it is done, so a retry continues where the last run stopped.
# Payment providers go before local redaction, which removes their customer ids.
DELETION_STEPS = (
	("team_disabled", "disable_team"),
	("frappeio_data_deleted", "delete_data_on_frappeio"),
	("stripe_data_deleted", "delete_stripe_data"),
	("razorpay_data_deleted", "delete_razorpay_data"),
	("local_data_redacted", "redact_team_data"),
	("data_anonymized", "erase_users"),
	("team_renamed", "rename_legacy_team"),
)

# A run that stops at the timeout continues from its last committed batch at the next run
DELETION_TIMEOUT = 4 * 60 * 60

# The scheduler runs twice a day. A request that fails this often in a row needs a person.
MAX_FAILED_ATTEMPTS = 3


class TeamDeletionRequest(PersonalDataDeletionRequest):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF
		from frappe.website.doctype.personal_data_deletion_step.personal_data_deletion_step import (
			PersonalDataDeletionStep,
		)

		from press.press.doctype.team_member_deletion_request.team_member_deletion_request import (
			TeamMemberDeletionRequest,
		)

		data_anonymized: DF.Check
		deletion_steps: DF.Table[PersonalDataDeletionStep]
		failed_attempts: DF.Int
		frappeio_data_deleted: DF.Check
		local_data_redacted: DF.Check
		razorpay_data_deleted: DF.Check
		status: DF.Literal[
			"Pending Verification", "Deletion Verified", "Processing Deletion", "Deleted", "Failed"
		]
		stripe_data_deleted: DF.Check
		team: DF.Link
		team_disabled: DF.Check
		team_renamed: DF.Check
		users_anonymized: DF.Table[TeamMemberDeletionRequest]
	# end: auto-generated types

	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)
		self.email = frappe.db.get_value("Team", self.team, "user")

	def before_insert(self):
		self.validate_team_owner()
		self.validate_duplicate_request()
		self.set_users_anonymized()

	def after_insert(self):
		"""Staff raise these requests from desk, so Frappe's confirmation mail is not sent."""

	def validate(self):
		# The deletion steps write with db_set, so these run only before the deletion starts
		if self.status in ("Pending Verification", "Deletion Verified"):
			self.validate_sites_states()
			self.finalize_pending_invoices()
			self.validate_outstanding_invoices()

	@property
	def team_doc(self) -> Team:
		return Team("Team", self.team)

	@property
	def pending_users(self) -> list[str]:
		return [str(row.team_member) for row in self.users_anonymized if row.deletion_status == "Pending"]

	def validate_team_owner(self):
		staff_roles = {"System Manager", "Press Support L1", "Press Support Engineer"}
		if self.team_doc.user == frappe.session.user or staff_roles.intersection(frappe.get_roles()):
			return

		frappe.throw("You need to be a Team owner to request account deletion", exc=frappe.PermissionError)

	def validate_duplicate_request(self):
		if frappe.db.exists(self.doctype, {"team": self.team}):
			frappe.throw(f"{self.doctype} for {self.team} already exists!", exc=frappe.DuplicateEntryError)

	def generate_url_for_confirmation(self):
		params = get_signed_params({"team": self.team})
		api = frappe.utils.get_url("/api/method/press.api.account.delete_team")
		url = f"{api}?{params}"

		if frappe.conf.developer_mode:
			print(f"URL generated for {self.doctype} {self.name}: {url}")

		return url

	def enqueue_deletion(self):
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"delete_team_data",
			queue="long",
			timeout=DELETION_TIMEOUT,
			job_id=f"team_deletion||{self.name}",
			deduplicate=True,
		)

	def delete_team_data(self):
		self.db_set("status", "Processing Deletion", commit=True)
		try:
			self.skip_users_that_must_stay()
			self.run_pending_steps()
		except JobTimeoutException:
			# Each batch commits, so a timeout still makes progress
			raise
		except Exception:
			self.record_failure()
			raise
		self.db_set("status", "Deleted", commit=True)

	@frappe.whitelist()
	def retry_deletion(self):
		"""For staff, after they fix the cause of a failed request."""
		self.check_permission("write")
		self.db_set({"status": "Processing Deletion", "failed_attempts": 0})
		self.enqueue_deletion()

	def record_failure(self):
		frappe.db.rollback()
		attempts = self.failed_attempts + 1
		status = "Failed" if attempts >= MAX_FAILED_ATTEMPTS else self.status
		self.db_set({"failed_attempts": attempts, "status": status})
		traceback = f"<br><br><pre><code>{frappe.get_traceback()}</pre></code>"
		self.add_comment(text=f"Attempt {attempts} of the deletion failed:{traceback}")
		frappe.db.commit()  # nosemgrep

	def skip_users_that_must_stay(self):
		"""Membership can change between the request and the deletion, so check again."""
		for row in self.users_anonymized:
			if row.deletion_status == "Pending" and not is_erasable(str(row.team_member), self.team):
				row.db_set("deletion_status", "Skipped", commit=True)

	def run_pending_steps(self):
		for flag, method in DELETION_STEPS:
			if not self.get(flag):
				getattr(self, method)()
				self.db_set(flag, True, commit=True)

	def disable_team(self):
		team = self.team_doc
		team.enabled = False
		team.save()
		for user in self.pending_users:
			frappe.db.set_value("User", user, "enabled", 0)
			clear_sessions(user, force=True)

	def delete_data_on_frappeio(self):
		"""Anonymize data on frappe.io"""
		from press.utils.billing import get_frappe_io_connection, is_frappe_auth_disabled

		if is_frappe_auth_disabled():
			return

		client = get_frappe_io_connection()
		response = client.session.delete(
			f"{client.url}/api/method/delete-fc-team",
			data={"team": self.team},
			headers=client.headers,
		)
		response.raise_for_status()

	def delete_stripe_data(self):
		StripeErasure(self.team_doc).erase()

	def delete_razorpay_data(self):
		erase_razorpay_data(self.team_doc)

	def redact_team_data(self):
		TeamRedaction(self.team_doc, self.pending_users).redact()

	def erase_users(self):
		for row in self.users_anonymized:
			if row.deletion_status == "Pending":
				UserErasure(row).erase()
				values = {"team_member": DELETED_USER, "deletion_status": "Deleted", "erased_columns": None}
				frappe.db.set_value(row.doctype, row.name, values, update_modified=False)
				# Each erased user stays erased if a later user fails
				frappe.db.commit()  # nosemgrep

	def rename_legacy_team(self):
		"""Teams from before hash names carry the owner's email as their name."""
		if "@" in self.team and self.team != self.name:
			frappe.rename_doc("Team", self.team, self.name, force=True)
			self.reload()

	def set_users_anonymized(self):
		team = self.team_doc
		# The owner is not always a member row on older teams
		for user in dict.fromkeys([team.user, *team.get_user_list()]):
			if user and is_erasable(user, self.team):
				self.append("users_anonymized", {"team_member": user, "deletion_status": "Pending"})

	def validate_sites_states(self):
		non_archived_sites = frappe.get_all(
			"Site", filters={"status": ("!=", "Archived"), "team": self.team}, pluck="name"
		)
		if non_archived_sites:
			frappe.throw(
				f"Team {self.team} has {len(non_archived_sites)} sites. Drop them"
				" before you can delete your account"
			)

	def finalize_pending_invoices(self):
		pending_invoices = frappe.get_all(
			"Invoice",
			filters={"team": self.team},
			or_filters={"docstatus": 0, "status": "Draft"},
			pluck="name",
		)
		for invoice in pending_invoices:
			frappe.get_doc("Invoice", invoice).finalize_invoice()

	def validate_outstanding_invoices(self):
		if self.team_doc.is_defaulter():
			frappe.throw("You have Unpaid Invoices. Clear them to delete your account")


def is_erasable(user: str, team: str) -> bool:
	"""Members and owners of other teams keep their accounts. Staff accounts are never erased."""
	in_other_team = frappe.db.exists("Team Member", {"user": user, "parent": ("!=", team)})
	owns_other_team = frappe.db.exists("Team", {"user": user, "name": ("!=", team)})
	is_staff = frappe.db.get_value("User", user, "user_type") == "System User"
	return not (in_other_team or owns_other_team or is_staff)


def process_team_deletion_requests():
	"""Each request runs in its own job, so one slow or failed request does not hold up the others."""
	doctype = "Team Deletion Request"
	deletion_requests = frappe.get_all(
		doctype,
		filters={"status": ("in", ["Deletion Verified", "Processing Deletion"])},
		pluck="name",
	)
	for name in deletion_requests:
		frappe.get_doc(doctype, name).enqueue_deletion()
