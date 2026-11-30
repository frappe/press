# Copyright (c) 2022, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from press.utils.plan_change import attach_plan_details, snapshot_plans

# What the dashboard reads to describe a server plan: its price and its size.
SERVER_PLAN_FIELDS = ("title", "price_inr", "price_usd", "vcpu", "memory")


class PlanChange(Document):
	dashboard_fields = ("from_plan", "to_plan", "type", "timestamp", "document_type", "document_name")

	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		document_name: DF.DynamicLink
		document_type: DF.Link
		from_plan: DF.Link | None
		from_plan_snapshot: DF.JSON | None
		team: DF.Link | None
		timestamp: DF.Datetime | None
		to_plan: DF.Link
		to_plan_snapshot: DF.JSON | None
		type: DF.Literal["", "Initial Plan", "Upgrade", "Downgrade"]
	# end: auto-generated types

	@staticmethod
	def get_list_query(query, **list_args):
		rows = query.run(as_dict=True)
		attach_plan_details(rows, "Plan Change", "Server Plan", SERVER_PLAN_FIELDS)
		return rows

	def validate(self):
		document = frappe.db.get_value(
			self.document_type, self.document_name, ["status", "team"], as_dict=True
		)
		self.validate_document_not_archived(document.status)
		self.team = document.team
		if self.from_plan and not self.type:
			from_plan_value = frappe.db.get_value("Server Plan", self.from_plan, "price_usd")
			to_plan_value = frappe.db.get_value("Server Plan", self.to_plan, "price_usd")
			self.type = "Downgrade" if from_plan_value > to_plan_value else "Upgrade"

		if self.type == "Initial Plan":
			self.from_plan = ""

		if self.is_new():
			snapshot_plans(self, "Server Plan", SERVER_PLAN_FIELDS)

	def validate_document_not_archived(self, status: str):
		if self.is_new() and status == "Archived":
			frappe.throw(
				_("Cannot change the plan of archived {0} {1}").format(self.document_type, self.document_name)
			)

	def after_insert(self):
		if self.type == "Initial Plan":
			self.create_subscription()
			return

		self.change_subscription_plan()

	def create_subscription(self):
		frappe.get_doc(
			doctype="Subscription",
			team=self.team,
			plan_type="Server Plan",
			plan=self.to_plan,
			document_type=self.document_type,
			document_name=self.document_name,
		).insert()

	def change_subscription_plan(self):
		document = frappe.get_doc(self.document_type, self.document_name)
		subscription = document.subscription
		if not subscription:
			frappe.throw(f"No subscription for {self.document_type} {self.document_name}")

		if self.from_plan and self.from_plan != subscription.plan:
			frappe.throw(
				_("{0} {1} is currently on {2} plan and not {3}").format(
					self.document_type, self.document_name, subscription.plan, self.from_plan
				)
			)

		subscription.plan = self.to_plan
		subscription.flags.updater_reference = {
			"doctype": self.doctype,
			"docname": self.name,
			"label": _("via Plan Change"),
		}
		subscription.enabled = 1
		subscription.save()
