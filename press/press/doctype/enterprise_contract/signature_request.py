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
		post_to_frappe_io(ENDPOINT, signature_payload(doc, reference))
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


def post_to_frappe_io(endpoint: str, payload: dict):
	client = get_frappe_io_connection()
	response = client.session.post(
		f"{client.url}/api/method/{endpoint}",
		headers=client.headers,
		data=payload,
		timeout=REQUEST_TIMEOUT,
	)
	response.raise_for_status()


ORDER_DOCTYPE = "Enterprise Order Form"


# Hourly. frappe.io marks an order signed once Frappe Signature is attached.
def sync_signed_contracts():
	pending = pending_contracts()
	if not pending:
		return
	client = get_frappe_io_connection()
	for order in signed_orders(client, pending):
		try:
			attach_signed_agreement(client, order)
		except Exception:
			if not frappe.flags.in_test:
				frappe.db.rollback()
			frappe.log_error(
				title="Could not attach the signed agreement from frappe.io",
				reference_doctype="Enterprise Contract",
				reference_name=order["fc_contract_id"],
			)
		if not frappe.flags.in_test:
			# One contract per transaction: its row lock is released before the next download.
			frappe.db.commit()


def pending_contracts() -> list[str]:
	return frappe.get_all("Enterprise Contract", {"status": "Pending Signature"}, pluck="name")


def sync_signature(contract: str) -> bool:
	"""Check one contract now. Returns whether it was signed."""
	client = get_frappe_io_connection()
	orders = signed_orders(client, [contract])
	if orders:
		attach_signed_agreement(client, orders[0])
	return bool(orders)


# The latest signed order per contract. An amended order form can leave older ones behind,
# and a cancelled one does not count. Creation, not modified: editing an old order must not win.
def signed_orders(client, contracts: list[str]) -> list[dict]:
	response = client.session.get(
		f"{client.url}/api/resource/{ORDER_DOCTYPE}",
		headers=client.headers,
		params={
			"fields": json.dumps(["name", "fc_contract_id", "agreement_date"]),
			"filters": json.dumps(
				[
					["fc_contract_id", "in", contracts],
					["frappe_signature", "is", "set"],
					["docstatus", "!=", 2],
				]
			),
			"order_by": "creation desc",
			"limit_page_length": 0,
		},
		timeout=REQUEST_TIMEOUT,
	)
	latest: dict[str, dict] = {}
	for order in client.post_process(response) or []:
		latest.setdefault(order["fc_contract_id"], order)
	return list(latest.values())


def attach_signed_agreement(client, order: dict):
	name = order["fc_contract_id"]
	if not still_pending(name):
		return
	pdf = agreement_pdf(client, order["name"])
	# Locked only after the download, so a slow frappe.io does not hold the row. Rechecked
	# under the lock: staff may have cancelled it, or the Desk button got here first.
	contract = frappe.get_doc("Enterprise Contract", name, for_update=True)
	if contract.status != "Pending Signature":
		return
	file = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": f"{contract.name}-signed-agreement.pdf",
			"attached_to_doctype": contract.doctype,
			"attached_to_name": contract.name,
			"attached_to_field": "signed_contract",
			"is_private": 1,
			"content": pdf,
		}
	).insert(ignore_permissions=True)
	contract.signed_contract = file.file_url
	contract.agreement_date = order["agreement_date"] or frappe.utils.today()
	try:
		# Pending Signature with both set turns the contract Active.
		contract.save(ignore_permissions=True)
	except Exception:
		# A full rollback removes the new PDF, but the job skips rollback in tests; delete it here.
		file.delete(ignore_permissions=True)
		raise


def still_pending(contract: str) -> bool:
	return frappe.db.get_value("Enterprise Contract", contract, "status") == "Pending Signature"


# The order form printed with its default print format, which carries Frappe's signature.
def agreement_pdf(client, order: str) -> bytes:
	response = client.session.get(
		f"{client.url}/api/method/frappe.utils.print_format.download_pdf",
		headers=client.headers,
		params={"doctype": ORDER_DOCTYPE, "name": order},
		timeout=REQUEST_TIMEOUT,
	)
	response.raise_for_status()
	if not response.content.startswith(b"%PDF"):
		raise frappe.ValidationError(f"frappe.io did not return a PDF for {order}")
	return response.content
