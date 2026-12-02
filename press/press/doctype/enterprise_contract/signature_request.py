# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Send a newly paid contract to frappe.io, where Frappe prepares and signs the agreement."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import frappe

from press.press.doctype.enterprise_warranty_plan.enterprise_warranty_plan import covered_view
from press.utils.billing import get_frappe_io_connection

if TYPE_CHECKING:
	from press.press.doctype.enterprise_contract.enterprise_contract import EnterpriseContract

ENDPOINT = "create-enterprise-contract"
# Seconds. A hung frappe.io must not hold a worker until the job times out.
REQUEST_TIMEOUT = 30


def queue_signature_request(contract: EnterpriseContract, reference: str):
	# After commit, so the job reads the saved payment and never sends a rolled back one.
	frappe.enqueue(
		"press.press.doctype.enterprise_contract.signature_request.request_signature",
		contract=contract.name,
		reference=reference,
		enqueue_after_commit=True,
	)


def request_signature(contract: str, reference: str):
	doc = frappe.get_doc("Enterprise Contract", contract)
	try:
		post_contract(signature_payload(doc, reference))
	except Exception:
		frappe.log_error(
			title="Could not send the contract to frappe.io for signing",
			reference_doctype="Enterprise Contract",
			reference_name=contract,
		)


# frappe.io keys the agreement on fc_contract_id. Keys after yearly_price name the order form's fields.
def signature_payload(doc: EnterpriseContract, reference: str) -> dict:
	payment = next((p for p in doc.payments if p.payment_reference == reference), None)
	if not payment:
		raise frappe.ValidationError(f"{doc.name} has no payment {reference}")
	return {
		"fc_contract_id": doc.name,
		"team": doc.team,
		"plan": doc.plan,
		"address": frappe.get_doc("Address", doc.billing_address).as_json(),
		"billing_name": doc.billing_name,
		"billing_email": doc.billing_email,
		"currency": doc.currency,
		"start_date": str(doc.start_date),
		"price_lock_until": str(doc.price_locked_until),
		"payment_mode": "Credits" if payment.paid_with == "Credits" else doc.payment_gateway,
		"payment_reference": reference,
		"designation": doc.designation,
		"yearly_price": doc.yearly_price,
		"description": doc.plan_title,
		"contact_person": doc.contact_person,
		"legal_entities_covered": doc.legal_entities_covered,
		"billing_partner": doc.billing_partner,
		"customer_instance": "Self-Hosted",
		"supported_applications": json.dumps(apps_covered(doc)),
		# The paid year, which ends before the price lock does when the lock is longer.
		"end_date": str(payment.period_end),
		"net_payable": payment.amount,
	}


def apps_covered(doc: EnterpriseContract) -> list[str]:
	return covered_view(doc.apps_covered, doc.servers_covered, doc.sites_covered)["apps"]


def post_contract(payload: dict):
	client = get_frappe_io_connection()
	response = client.session.post(
		f"{client.url}/api/method/{ENDPOINT}",
		headers=client.headers,
		data=payload,
		timeout=REQUEST_TIMEOUT,
	)
	response.raise_for_status()
