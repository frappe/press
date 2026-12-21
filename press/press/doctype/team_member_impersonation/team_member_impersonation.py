# Copyright (c) 2020, Frappe and contributors
# For license information, please see license.txt


import frappe
from frappe.model.document import Document
from frappe.utils import format_datetime, get_system_timezone


class TeamMemberImpersonation(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		impersonator: DF.Link
		member: DF.Link
		reason: DF.TextEditor
		team: DF.Link
		user: DF.Link
	# end: auto-generated types

	def after_insert(self):
		self.log_activity()
		self.notify_user()
		self.send_email_to_user()

	def log_activity(self):
		frappe.get_doc(
			{
				"doctype": "Activity Log",
				"user": self.user,
				"status": "Success",
				"subject": f"User {self.impersonator} impersonated as {self.user}",
				"operation": "Impersonate",
			}
		).insert(ignore_permissions=True, ignore_links=True)

	def notify_user(self):
		notification = frappe.new_doc(
			"Notification Log",
			for_user=self.user,
			subject=f"The Frappe Cloud team signed in to your account. Reason: {self.reason}",
		)
		notification.set("type", "Alert")
		notification.insert(ignore_permissions=True)

	def send_email_to_user(self):
		subject = "The Frappe Cloud team signed in to your account"
		frappe.sendmail(
			recipients=self.user,
			subject=subject,
			template="team_member_impersonation",
			args={
				"subject": subject,
				"team": frappe.db.get_value("Team", self.team, "team_title") or self.team,
				"reason": self.reason,
				"signed_in_at": f"{format_datetime(self.creation)} ({get_system_timezone()})",
			},
		)
