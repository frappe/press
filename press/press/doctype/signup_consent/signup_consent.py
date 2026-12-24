# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class SignupConsent(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		account_request: DF.Link
		email: DF.Data
		ip_address: DF.Data | None
		user_agent: DF.SmallText | None
	# end: auto-generated types

	def validate(self):
		# A record of what someone agreed to stays as it was
		if not self.is_new():
			frappe.throw(_("A signup consent can't be changed once it's given"))


def record_signup_consent(email: str, account_request: str) -> SignupConsent:
	"""Record that the person who sent this request agreed to the Terms & Policies."""
	return SignupConsent(
		{
			"doctype": "Signup Consent",
			"email": email,
			"account_request": account_request,
			"ip_address": frappe.local.request_ip,
			"user_agent": get_user_agent(),
		}
	).insert(ignore_permissions=True)


def get_user_agent() -> str | None:
	# No request is bound in tests and console calls
	return frappe.request.headers.get("User-Agent") if frappe.request else None
