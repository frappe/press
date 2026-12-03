# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Send a "Talk to our team" request from the Enterprise page to frappe.io, where it becomes a Lead."""

from __future__ import annotations

import frappe
from frappe.utils import EMAIL_MATCH_PATTERN

from press.press.doctype.enterprise_contract.signature_request import post_to_frappe_io

ENDPOINT = "create-enterprise-lead"
FIELD_LIMIT = 140
MESSAGE_LIMIT = 2000
COULD_NOT_SEND = "We could not send your request. Please try again in a few minutes."
INVALID_EMAIL = "Please enter one valid email address"


def send_enquiry(team, details):
	payload = enquiry_payload(team, details)
	try:
		post_to_frappe_io(ENDPOINT, payload)
	except Exception:
		# Deferred, so the log survives the rollback that the throw below causes.
		frappe.log_error(
			title="Could not send the Enterprise enquiry to frappe.io",
			reference_doctype="Team",
			reference_name=team.name,
			defer_insert=True,
		)
		frappe.throw(COULD_NOT_SEND)


def enquiry_payload(team, details) -> dict:
	if not isinstance(details, dict):
		frappe.throw("Please fill in the form")
	full_name = field(details, "full_name", FIELD_LIMIT)
	if not full_name:
		frappe.throw("Please enter your name")
	return {
		"full_name": full_name,
		"email": valid_email(field(details, "email", FIELD_LIMIT)),
		"phone": field(details, "phone", FIELD_LIMIT),
		"company": field(details, "company", FIELD_LIMIT),
		"message": field(details, "message", MESSAGE_LIMIT),
		"team": team.name,
		# The account that sent it, since the customer may type any email above.
		"account_email": frappe.session.user,
		"country": team.country,
		"currency": team.currency,
	}


def field(details: dict, key: str, limit: int) -> str:
	value = str(details.get(key) or "").strip()
	if len(value) > limit:
		frappe.throw(f"Please keep the {key.replace('_', ' ')} to at most {limit} characters")
	return value


# Frappe's validator matches only the start and skips empty values; frappe.io needs exactly one address.
def valid_email(email: str) -> str:
	if not (email and EMAIL_MATCH_PATTERN.fullmatch(email)):
		frappe.throw(INVALID_EMAIL)
	return email
