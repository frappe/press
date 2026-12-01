# Copyright (c) 2025, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

import frappe
from frappe.model.document import Document
from frappe.query_builder import Field
from frappe.query_builder.functions import Coalesce

from press.press.doctype.team.team import Team

FINAL_STATUSES = ("Paid", "Expired", "Cancelled")


class PaymentDueExtension(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		amended_from: DF.Link | None
		extension_date: DF.Date
		reason: DF.SmallText
		status: DF.Literal["Draft", "Active", "Paid", "Expired", "Cancelled"]
		team: DF.Link
	# end: auto-generated types

	def validate(self):
		if self.extension_date < frappe.utils.today():
			frappe.throw("The extension date must be today or later. Please pick a future date.")

	def before_insert(self):
		if running_extension(self.team):
			frappe.throw(
				"This team already has an active payment due extension. Please use or update the existing extension instead of creating another."
			)

	def before_submit(self):
		self.status = "Active"

	def on_submit(self):
		self.sync_team_flag()
		frappe.get_doc("Team", self.team).unsuspend_sites(reason=self.reason)

	def on_cancel(self):
		self.end("Cancelled")

	def close(self):
		"""End the extension: Paid when the team owes nothing, otherwise Expired."""
		self.end("Expired" if Team("Team", self.team).owes_subscription_invoices() else "Paid")

	def end(self, status: str):
		self.db_set("status", status)
		self.sync_team_flag()

	def sync_team_flag(self):
		"""The team's flag says whether it has a running extension."""
		has_running_extension = int(bool(running_extension(self.team)))
		frappe.db.set_value("Team", self.team, "extend_payment_due_suspension", has_running_extension)


def running_extensions(*fields: str):
	"""Submitted, Active extensions whose end date has not passed."""
	extension = frappe.qb.DocType("Payment Due Extension")
	return (
		frappe.qb.from_(extension)
		.select(*fields)
		.where(
			(extension.docstatus == 1)
			& (extension.status == "Active")
			& (extension.extension_date >= frappe.utils.today())
		)
	)


def running_extension(team: str) -> str | None:
	names = running_extensions("name").where(Field("team") == team).limit(1).run(pluck=True)
	return names[0] if names else None


def teams_with_running_extension():
	"""Subquery of teams that suspension jobs must skip."""
	return running_extensions("team")


def settle_payment_due_extension(team: str):
	"""Called once a team has paid every invoice: its running extension has done its job."""
	if name := running_extension(team):
		PaymentDueExtension("Payment Due Extension", name).end("Paid")


def remove_payment_due_extension():
	extension = frappe.qb.DocType("Payment Due Extension")
	ended = (
		frappe.qb.from_(extension)
		.select(extension.name)
		.where(
			(extension.docstatus == 1)
			& (extension.extension_date < frappe.utils.today())
			& (Coalesce(extension.status, "").notin(FINAL_STATUSES))
		)
		.run(pluck=True)
	)
	for name in ended:
		PaymentDueExtension("Payment Due Extension", name).close()
