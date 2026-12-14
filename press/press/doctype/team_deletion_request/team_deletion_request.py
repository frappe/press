# Copyright (c) 2021, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.sessions import delete_session, get_sessions_to_clear
from frappe.utils.verified_command import get_signed_params
from frappe.website.doctype.personal_data_deletion_request.personal_data_deletion_request import (
	PersonalDataDeletionRequest,
)
from rq.timeouts import JobTimeoutException

from press.press.doctype.team.team import Team
from press.press.doctype.team_deletion_request.payment_erasure import StripeErasure, erase_razorpay_data
from press.press.doctype.team_deletion_request.team_redaction import TeamRedaction
from press.press.doctype.team_deletion_request.timing import record_duration
from press.press.doctype.team_deletion_request.user_erasure import UserErasure
from press.utils.deleted_user import DELETED_USER

# Each step sets its flag when it is done, so a retry continues where the last run stopped.
# Payment providers go before local redaction, which removes their customer ids.
DELETION_STEPS = (
	("team_disabled", "disable_team"),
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

		from press.press.doctype.team_deletion_step_timing.team_deletion_step_timing import (
			TeamDeletionStepTiming,
		)
		from press.press.doctype.team_member_deletion_request.team_member_deletion_request import (
			TeamMemberDeletionRequest,
		)

		data_anonymized: DF.Check
		deletion_steps: DF.Table[PersonalDataDeletionStep]
		failed_attempts: DF.Int
		local_data_redacted: DF.Check
		razorpay_data_deleted: DF.Check
		status: DF.Literal[
			"Pending Verification", "Deletion Verified", "Processing Deletion", "Deleted", "Failed"
		]
		stripe_data_deleted: DF.Check
		step_timings: DF.Table[TeamDeletionStepTiming]
		team: DF.Link
		team_disabled: DF.Check
		team_renamed: DF.Check
		users_anonymized: DF.Table[TeamMemberDeletionRequest]
	# end: auto-generated types

	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)
		self.email = frappe.db.get_value("Team", self.team, "user")

	def before_insert(self):
		# REST and new_doc set the team after __init__. Naming and the mail need the email.
		self.email = frappe.db.get_value("Team", self.team, "user")
		self.validate_team_owner()
		self.validate_duplicate_request()
		self.set_users_anonymized()

	def validate(self):
		# The deletion steps write with db_set, so these run only before the deletion starts
		if self.status in ("Pending Verification", "Deletion Verified"):
			self.validate_no_active_resources()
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

	def confirm_deletion(self):
		"""Lock access in the confirmation transaction, before the worker can start."""
		self.set("users_anonymized", [])
		self.set_users_anonymized()
		self.status = "Deletion Verified"
		self.save()
		self.disable_team()
		self.db_set("team_disabled", True)

	def clear_user_sessions(self):
		for user in self.pending_users:
			while sessions := get_sessions_to_clear(user, force=True):
				if frappe.flags.read_only:
					frappe.throw(_("Cannot clear sessions in read-only mode"))
				for session in sessions:
					delete_session(session, reason="Account deletion confirmed")

	def enqueue_deletion(self, enqueue_after_commit: bool = False):
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"delete_team_data",
			queue="long",
			timeout=DELETION_TIMEOUT,
			job_id=f"team_deletion||{self.name}",
			deduplicate=True,
			enqueue_after_commit=enqueue_after_commit,
		)

	def delete_team_data(self):
		if self.status not in ("Deletion Verified", "Processing Deletion"):
			frappe.throw(_("Only a confirmed deletion request can be processed"))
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
		if self.status != "Failed":
			frappe.throw(_("Only a failed deletion request can be retried"))
		self.db_set({"status": "Processing Deletion", "failed_attempts": 0})
		self.enqueue_deletion(enqueue_after_commit=True)

	def record_failure(self):
		frappe.db.rollback()
		attempts = self.failed_attempts + 1
		status = "Failed" if attempts >= MAX_FAILED_ATTEMPTS else self.status
		self.db_set({"failed_attempts": attempts, "status": status})
		traceback = f"<br><br><pre><code>{frappe.get_traceback()}</pre></code>"
		self.add_comment(text=f"Attempt {attempts} of the deletion failed:{traceback}")
		frappe.db.commit()  # nosemgrep

	def skip_users_that_must_stay(self):
		"""Membership can change between confirmation and erasure."""
		for row in self.users_anonymized:
			self.skip_user_that_must_stay(row)

	def skip_user_that_must_stay(self, row):
		if row.deletion_status != "Pending" or is_erasable(str(row.team_member), self.team):
			return
		if row.erased_columns:
			frappe.throw(_("A user joined another team after erasure started; manual review is required"))
		if row.disabled_by_deletion:
			frappe.db.set_value("User", str(row.team_member), "enabled", 1)
		row.db_set("deletion_status", "Skipped", commit=True)

	def run_pending_steps(self):
		for flag, method in DELETION_STEPS:
			if not self.get(flag):
				with record_duration(str(self.name), method):
					getattr(self, method)()
				self.db_set(flag, True, commit=True)

	def disable_team(self):
		team = self.team_doc
		team.enabled = False
		team.save()
		for row in self.users_anonymized:
			if row.deletion_status != "Pending":
				continue
			user = str(row.team_member)
			if frappe.db.get_value("User", user, "enabled"):
				row.db_set("disabled_by_deletion", True)
			frappe.db.set_value("User", user, "enabled", 0)
			frappe.db.delete("OAuth Bearer Token", {"user": user})
			frappe.db.delete("OAuth Authorization Code", {"user": user})

	def delete_stripe_data(self):
		StripeErasure(self.team_doc).erase()

	def delete_razorpay_data(self):
		erase_razorpay_data(self.team_doc)

	def redact_team_data(self):
		TeamRedaction(self.team_doc, self.pending_users).redact()

	def erase_users(self):
		for row in self.users_anonymized:
			self.skip_user_that_must_stay(row)
			if row.deletion_status == "Pending":
				leave_all_teams(str(row.team_member))
				UserErasure(row, self.team).erase()
				values = {"team_member": DELETED_USER, "deletion_status": "Deleted", "erased_columns": None}
				row.db_set(values, update_modified=False)
				# Each erased user stays erased if a later user fails
				frappe.db.commit()  # nosemgrep

	def rename_legacy_team(self):
		"""Teams from before hash names carry the owner's email as their name."""
		if "@" in self.team and self.team != self.name:
			frappe.rename_doc("Team", self.team, self.name, force=True, show_alert=False)
			# Frappe logs each rename with the old name, which is the owner's email
			frappe.db.delete(
				"Comment", {"reference_doctype": "Team", "reference_name": self.name, "comment_type": "Edit"}
			)
			self.reload()

	def set_users_anonymized(self):
		team = self.team_doc
		# The owner is not always a member row on older teams
		for user in dict.fromkeys([team.user, *team.get_user_list()]):
			if user and is_erasable(user, self.team):
				self.append("users_anonymized", {"team_member": user, "deletion_status": "Pending"})

	def validate_no_active_resources(self):
		if active := describe_active_resources(str(self.team)):
			message = _("This team has {0}. Move them to another team or drop them first.")
			frappe.throw(message.format(active), title=_("Active sites or servers"))

	def send_verification_mail(self):
		"""The link goes only to the owner. Staff who create the request in Desk never see it."""
		team = self.team_doc
		frappe.sendmail(
			recipients=self.email,
			subject=_("Confirm the deletion of your Frappe Cloud account"),
			template="delete_team_confirmation",
			args={"team": team.team_title or team.name, "link": self.generate_url_for_confirmation()},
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


# Archived is the only status in which a site or server holds nothing of the team
ACTIVE_RESOURCES = (("Site", "site", "sites"), ("Server", "server", "servers"))


def describe_active_resources(team: str) -> str:
	"""For example "2 active sites and 1 active server", or "" when there are none.

	A dedicated server comes with a database server, so servers count only the app servers.
	"""
	parts = []
	for doctype, singular, plural in ACTIVE_RESOURCES:
		count = frappe.db.count(doctype, {"team": team, "status": ("!=", "Archived")})
		if count:
			parts.append(f"{count} active {singular if count == 1 else plural}")
	return " and ".join(parts)


def is_erasable(user: str, team: str) -> bool:
	"""Staff accounts are never erased. The owner is always erased, so their email does not stay
	on the disabled team and send them to its reactivation flow. Other members of other teams keep
	their accounts."""
	if frappe.db.get_value("User", user, "user_type") == "System User":
		return False
	if frappe.db.get_value("Team", team, "user") == user:
		return True
	in_other_team = frappe.db.exists("Team Member", {"user": user, "parent": ("!=", team)})
	owns_other_team = frappe.db.exists("Team", {"user": user, "name": ("!=", team)})
	return not (in_other_team or owns_other_team)


def leave_all_teams(user: str):
	"""The owner can be a member of other teams. Their profile goes, so they leave those teams first."""
	for child, parent in (("Team Member", "Team"), ("Press Role User", "Press Role")):
		rows = {"parenttype": parent, "user": user}
		parents = frappe.get_all(child, rows, pluck="parent", distinct=True)
		frappe.db.delete(child, rows)
		# A raw delete leaves the cached parent with the member in it
		for name in parents:
			frappe.clear_document_cache(parent, name)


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
