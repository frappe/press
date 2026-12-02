# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json
from unittest.mock import MagicMock, patch

import frappe

from press.press.doctype.enterprise_contract.enterprise_contract import create_contract
from press.press.doctype.enterprise_contract.signature_request import request_signature
from press.press.doctype.enterprise_contract.test_enterprise_contract import EnterpriseContractTestCase

QUEUE = "press.press.doctype.enterprise_contract.enterprise_contract.queue_signature_request"
CONNECTION = "press.press.doctype.enterprise_contract.signature_request.get_frappe_io_connection"
UTR = "HDFCR52026102912345678"


class TestSignatureRequest(EnterpriseContractTestCase):
	def queued_references(self, pay) -> list[str]:
		with patch(QUEUE) as queue:
			pay()
		return [c.args[1] for c in queue.call_args_list]

	def sent(self, contract: str, post_error: Exception | None = None):
		with patch(CONNECTION) as connection:
			connection.return_value = MagicMock(url="https://frappe.test", headers={})
			post = connection.return_value.session.post
			if post_error:
				post.side_effect = post_error
			request_signature(contract, UTR)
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
		contract = create_contract(self.team, self.make_order())
		contract.record_payment(reference=UTR, paid_with="Bank transfer")

		post = self.sent(contract.name)

		self.assertEqual(post.call_args.args[0], "https://frappe.test/api/method/create-enterprise-contract")
		data = post.call_args.kwargs["data"]
		self.assertEqual(data["fc_contract_id"], contract.name)
		self.assertEqual(data["payment_reference"], UTR)
		self.assertEqual(data["payment_mode"], "Bank Transfer")
		self.assertEqual(data["start_date"], str(contract.start_date))
		self.assertEqual(data["price_lock_until"], str(contract.price_locked_until))
		self.assertEqual(json.loads(data["address"])["name"], contract.billing_address)

	def test_failed_request_is_logged_against_the_contract(self):
		contract = create_contract(self.team, self.make_order())
		contract.record_payment(reference=UTR, paid_with="Bank transfer")

		self.sent(contract.name, post_error=ConnectionError("frappe.io is down"))

		self.assertTrue(
			frappe.db.exists(
				"Error Log", {"reference_doctype": "Enterprise Contract", "reference_name": contract.name}
			)
		)
