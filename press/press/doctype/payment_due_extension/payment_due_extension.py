# Copyright (c) 2025, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

import frappe
from frappe.model.document import Document
from frappe.query_builder.functions import Coalesce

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
		frappe.get_doc("Team", self.team).unsuspend_sites(reason=self.reason)

	def on_cancel(self):
		self.db_set("status", "Cancelled")

	def close(self):
		"""End the extension: Paid when the team owes nothing, otherwise Expired."""
		self.db_set("status", "Expired" if team_has_unpaid_invoices(self.team) else "Paid")


def running_extension(team: str) -> str | None:
	return frappe.db.exists(
		"Payment Due Extension",
		{"team": team, "docstatus": 1, "status": "Active", "extension_date": (">=", frappe.utils.today())},
	)


def teams_with_running_extension():
	"""Subquery of teams that suspension jobs must skip."""
	extension = frappe.qb.DocType("Payment Due Extension")
	return (
		frappe.qb.from_(extension)
		.select(extension.team)
		.where(
			(extension.docstatus == 1)
			& (extension.status == "Active")
			& (extension.extension_date >= frappe.utils.today())
		)
	)


def team_has_unpaid_invoices(team: str) -> bool:
	return bool(
		frappe.db.exists(
			"Invoice", {"team": team, "status": "Unpaid", "type": "Subscription", "docstatus": ("<", 2)}
		)
	)


def settle_payment_due_extension(team: str):
	"""Called once a team has paid every invoice: its running extension has done its job."""
	if name := running_extension(team):
		frappe.db.set_value("Payment Due Extension", name, "status", "Paid")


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
