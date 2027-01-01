# Copyright (c) 2025, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

import json

import frappe
from frappe.model.document import Document

from press.utils.school import get_school_connection


class PartnerCertificateRequest(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		course: DF.Data | None
		partner_member_email: DF.Link | None
		partner_member_name: DF.Data | None
		partner_team: DF.Link | None
	# end: auto-generated types

	def validate(self):
		if frappe.db.exists(
			"Partner Certificate Request",
			{
				"partner_team": self.partner_team,
				"partner_member_email": self.partner_member_email,
				"course": self.course,
			},
		):
			frappe.throw(
				f"Certificate Request already exists for user {self.partner_member_name} with course {'ERPNext' if self.course == 'erpnext-distribution' else 'Frappe Framework'}"
			)

	def after_insert(self):
		self.request_evaluation()

	def request_evaluation(self):
		"""Ask school to evaluate the member. Without it nobody sees the request, so do not save it."""
		if not frappe.db.get_single_value("Press Settings", "school_url"):
			return

		member = {
			"partner": frappe.db.get_value("Team", self.partner_team, "company_name"),
			"partner_member": self.partner_member_name,
			"email": self.partner_member_email,
			"course": self.course,
		}
		try:
			get_school_connection().post_api("add_partner_to_evaluation_batch", {"data": json.dumps(member)})
		except Exception:
			# The throw undoes the request, but this log must stay.
			frappe.log_error("Failed to schedule evaluation request", defer_insert=True)
			frappe.throw("We could not schedule your evaluation. Please try again in a few minutes.")
