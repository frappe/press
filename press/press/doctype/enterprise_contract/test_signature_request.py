# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json
from unittest.mock import MagicMock, patch

import frappe
from frappe.utils import add_days, add_years, getdate

from press.press.doctype.enterprise_contract.enterprise_contract import create_contract
from press.press.doctype.enterprise_contract.signature_request import (
	queue_signature_request,
	request_signature,
)
from press.press.doctype.enterprise_contract.test_enterprise_contract import EnterpriseContractTestCase

QUEUE = "press.press.doctype.enterprise_contract.enterprise_contract.queue_signature_request"
CONNECTION = "press.press.doctype.enterprise_contract.signature_request.get_frappe_io_connection"
UTR = "HDFCR52026102912345678"
# The fields frappe.io's create-enterprise-contract method reads.
PAYLOAD_KEYS = {
	"fc_contract_id",
	"team",
	"plan",
	"address",
	"billing_name",
	"billing_email",
	"currency",
	"start_date",
	"price_lock_until",
	"payment_mode",
	"payment_reference",
	"designation",
	"yearly_price",
	"description",
	"contact_person",
	"legal_entities_covered",
	"billing_partner",
	"customer_instance",
	"supported_applications",
	"end_date",
	"net_payable",
}


class TestSignatureRequest(EnterpriseContractTestCase):
	def queued_references(self, pay) -> list[str]:
		with patch(QUEUE) as queue:
			pay()
		return [c.args[1] for c in queue.call_args_list]

	def sent(self, contract: str, post_error: Exception | None = None, reference: str = UTR):
		with patch(CONNECTION) as connection:
			connection.return_value = MagicMock(url="https://frappe.test", headers={})
			post = connection.return_value.session.post
			if post_error:
				post.side_effect = post_error
			request_signature(contract, reference)
		return post

	def test_first_payment_sends_the_contract_for_signing_once(self):
		contract = create_contract(self.team, self.make_order())

		def pay_twice_then_renew():
			contract.record_payment(reference="pay_1", paid_with="Bank transfer")
			contract.record_payment(reference="pay_1", paid_with="Bank transfer")
			contract.record_payment(reference="pay_2", paid_with="Bank transfer")

		self.assertEqual(self.queued_references(pay_twice_then_renew), ["pay_1"])

	def test_bank_transfer_is_sent_with_its_utr_although_the_contract_clears_it(self):
		contract = create_contract(self.team, self.make_order())
		contract.submit_transfer_reference(UTR)

		self.assertEqual(self.queued_references(contract.confirm_bank_transfer), [UTR])
		self.assertIsNone(contract.transfer_reference)

	def test_request_posts_the_contract_details_to_frappe_io(self):
		self.plan.apps_covered = "ERPNext\nFrappe HR"
		self.plan.save()
		order = self.make_order(
			contact_person="Asha Rao",
			legal_entities_covered="Acme India Pvt Ltd\nAcme Labs LLP",
			billing_partner="Partner Co",
		)
		contract = create_contract(self.team, order)
		contract.record_payment(reference=UTR, paid_with="Bank transfer")

		post = self.sent(contract.name)

		self.assertEqual(post.call_args.args[0], "https://frappe.test/api/method/create-enterprise-contract")
		data = post.call_args.kwargs["data"]
		self.assertEqual(set(data), PAYLOAD_KEYS)
		self.assertEqual(data["fc_contract_id"], contract.name)
		self.assertEqual(data["team"], self.team.name)
		self.assertEqual(data["plan"], self.plan.name)
		self.assertEqual(data["yearly_price"], 2400000)
		self.assertEqual(data["payment_reference"], UTR)
		self.assertEqual(data["payment_mode"], "Bank Transfer")
		start = getdate()
		self.assertEqual(data["start_date"], start.isoformat())
		self.assertEqual(
			data["price_lock_until"],
			add_days(add_years(start, contract.price_lock_years), -1).isoformat(),
		)
		self.assertEqual(json.loads(data["address"])["name"], contract.billing_address)
		self.assertEqual(data["end_date"], add_days(add_years(start, 1), -1).isoformat())
		self.assertEqual(data["net_payable"], 2400000)
		self.assertEqual(data["customer_instance"], "Self-Hosted")
		self.assertEqual(data["description"], self.plan.title)
		self.assertEqual(json.loads(data["supported_applications"]), ["ERPNext", "Frappe HR"])
		self.assertEqual(data["contact_person"], "Asha Rao")
		self.assertEqual(data["legal_entities_covered"], "Acme India Pvt Ltd\nAcme Labs LLP")
		self.assertEqual(data["billing_partner"], "Partner Co")

	def test_credits_payment_is_sent_with_credits_as_the_mode(self):
		contract = create_contract(self.team, self.make_order())
		contract.record_payment(reference="BT-0001", paid_with="Credits", with_gst=False)

		data = self.sent(contract.name, reference="BT-0001").call_args.kwargs["data"]

		self.assertEqual(data["payment_mode"], "Credits")
		self.assertEqual(data["payment_reference"], "BT-0001")
		self.assertEqual(data["net_payable"], 2400000)

	def test_failed_request_is_logged_against_the_contract(self):
		contract = create_contract(self.team, self.make_order())
		contract.record_payment(reference=UTR, paid_with="Bank transfer")

		post = self.sent(contract.name, post_error=ConnectionError("frappe.io is down"))

		self.assertTrue(post.called)
		self.assertTrue(
			frappe.db.exists(
				"Error Log", {"reference_doctype": "Enterprise Contract", "reference_name": contract.name}
			)
		)

	def test_job_is_queued_after_commit_with_a_path_the_worker_can_load(self):
		contract = create_contract(self.team, self.make_order())

		with patch("frappe.enqueue") as enqueue:
			queue_signature_request(contract, UTR)

		path = enqueue.call_args.args[0]
		self.assertIs(frappe.get_attr(path), request_signature)
		self.assertEqual(
			enqueue.call_args.kwargs,
			{"contract": contract.name, "reference": UTR, "enqueue_after_commit": True},
		)
