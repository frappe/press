# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Send a "Talk to our team" request from the Enterprise page to frappe.io, where it becomes a Lead."""

from __future__ import annotations

import frappe

from press.press.doctype.enterprise_contract.signature_request import REQUEST_TIMEOUT
from press.utils.billing import get_frappe_io_connection

ENDPOINT = "create-enterprise-lead"
MESSAGE_LIMIT = 2000
COULD_NOT_SEND = "We could not send your request. Please try again in a few minutes."


def send_enquiry(team, details: dict):
	payload = enquiry_payload(team, details)
	try:
		post_enquiry(payload)
	except Exception:
		frappe.log_error(
			title="Could not send the Enterprise enquiry to frappe.io",
			reference_doctype="Team",
			reference_name=team.name,
		)
		frappe.throw(COULD_NOT_SEND)


def enquiry_payload(team, details: dict) -> dict:
	full_name = (details.get("full_name") or "").strip()
	email = (details.get("email") or "").strip()
	if not full_name:
		frappe.throw("Please enter your name")
	frappe.utils.validate_email_address(email, throw=True)
	message = (details.get("message") or "").strip()
	if len(message) > MESSAGE_LIMIT:
		frappe.throw(f"Please keep the message under {MESSAGE_LIMIT} characters")
	return {
		"full_name": full_name,
		"email": email,
		"phone": (details.get("phone") or "").strip(),
		"company": (details.get("company") or "").strip(),
		"message": message,
		"team": team.name,
		"country": team.country,
		"currency": team.currency,
	}


def post_enquiry(payload: dict):
	client = get_frappe_io_connection()
	response = client.session.post(
		f"{client.url}/api/method/{ENDPOINT}",
		headers=client.headers,
		data=payload,
		timeout=REQUEST_TIMEOUT,
	)
	response.raise_for_status()
