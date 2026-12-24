# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json
import os
from io import BytesIO
from unittest.mock import MagicMock, patch

import frappe
from frappe.utils import add_days, add_years, getdate
from pypdf import PdfWriter

from press.press.doctype.enterprise_contract.enterprise_contract import create_contract
from press.press.doctype.enterprise_contract.signature_request import (
	queue_signature_request,
	request_signature,
	sync_signed_contracts,
)
from press.press.doctype.enterprise_contract.test_enterprise_contract import (
	EnterpriseContractTestCase,
	create_team_with_billing_address,
)
from press.tests.test_staff_role_scopes import create_staff_user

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


# Frappe opens an uploaded PDF to check it for JavaScript, so the agreement must be a real PDF.
def pdf(title: str) -> bytes:
	writer = PdfWriter()
	writer.add_blank_page(width=72, height=72)
	writer.add_metadata({"/Title": title})
	output = BytesIO()
	writer.write(output)
	return output.getvalue()


PDF = pdf("Signed agreement")
CONTRACT_SAVE = "press.press.doctype.enterprise_contract.enterprise_contract.EnterpriseContract.save"


class TestSignedAgreementSync(EnterpriseContractTestCase):
	def paid_contract(self, team=None):
		contract = create_contract(team or self.team, self.make_order())
		contract.record_payment(reference=UTR, paid_with="Bank transfer")
		return contract

	# pdfs maps an order name to what frappe.io returns for its print.
	def frappe_io(self, signed: list[dict], pdfs: dict | None = None):
		client = MagicMock(url="https://frappe.test", headers={})
		client.post_process.return_value = signed

		def get(url, **kwargs):
			if "download_pdf" in url:
				return MagicMock(content=(pdfs or {}).get(kwargs["params"]["name"], PDF))
			return MagicMock()

		client.session.get.side_effect = get
		return patch(CONNECTION, return_value=client), client

	def list_filters(self, client) -> list:
		call = next(c for c in client.session.get.call_args_list if "/api/resource/" in c.args[0])
		return json.loads(call.kwargs["params"]["filters"])

	def order(self, contract, name="EOF-0001", agreement_date="2026-12-01"):
		return {"name": name, "fc_contract_id": contract.name, "agreement_date": agreement_date}

	def saved_files(self, contract) -> list[str]:
		folder = frappe.get_site_path("private", "files")
		return [f for f in os.listdir(folder) if f.startswith(f"{contract.name}-signed-agreement")]

	def test_signed_order_attaches_the_agreement_and_activates_the_contract(self):
		contract = self.paid_contract()
		connection, client = self.frappe_io([self.order(contract)])

		with connection:
			sync_signed_contracts()

		contract.reload()
		self.assertEqual(contract.status, "Active")
		self.assertEqual(str(contract.agreement_date), "2026-12-01")
		file = frappe.get_doc("File", {"file_url": contract.signed_contract})
		with open(file.get_full_path(), "rb") as saved:
			self.assertEqual(saved.read(), PDF)
		self.assertTrue(file.is_private)
		self.assertEqual(
			self.list_filters(client),
			[
				["fc_contract_id", "in", [contract.name]],
				["frappe_signature", "is", "set"],
				["docstatus", "!=", 2],
			],
		)

	def test_agreement_date_falls_back_to_today(self):
		contract = self.paid_contract()
		connection, _ = self.frappe_io([self.order(contract, agreement_date=None)])

		with connection:
			sync_signed_contracts()

		self.assertEqual(
			frappe.db.get_value("Enterprise Contract", contract.name, "agreement_date"), getdate()
		)

	def test_latest_of_several_signed_orders_is_used(self):
		contract = self.paid_contract()
		newest, older = self.order(contract, "EOF-0002"), self.order(contract, "EOF-0001")
		connection, client = self.frappe_io([newest, older], pdfs={"EOF-0001": pdf("Older agreement")})

		with connection:
			sync_signed_contracts()

		printed = [
			c.kwargs["params"]["name"]
			for c in client.session.get.call_args_list
			if "download_pdf" in c.args[0]
		]
		self.assertEqual(printed, ["EOF-0002"])
		params = next(c for c in client.session.get.call_args_list if "/api/resource/" in c.args[0]).kwargs[
			"params"
		]
		self.assertEqual((params["order_by"], params["limit_page_length"]), ("creation desc", 0))
		self.assertIn(["docstatus", "!=", 2], json.loads(params["filters"]))

	def test_unsigned_order_leaves_the_contract_waiting(self):
		contract = self.paid_contract()
		connection, _ = self.frappe_io([])

		with connection:
			sync_signed_contracts()

		contract.reload()
		self.assertEqual(contract.status, "Pending Signature")
		self.assertFalse(contract.signed_contract)

	def test_no_call_to_frappe_io_when_nothing_waits_for_a_signature(self):
		connection, client = self.frappe_io([])

		with connection:
			sync_signed_contracts()

		client.session.get.assert_not_called()

	def test_contract_cancelled_meanwhile_is_left_alone(self):
		contract = self.paid_contract()
		connection, _ = self.frappe_io([self.order(contract)])
		frappe.db.set_value("Enterprise Contract", contract.name, "status", "Cancelled")

		with (
			connection,
			patch(
				"press.press.doctype.enterprise_contract.signature_request.pending_contracts",
				return_value=[contract.name],
			),
		):
			sync_signed_contracts()

		contract.reload()
		self.assertEqual(contract.status, "Cancelled")
		self.assertFalse(contract.signed_contract)

	def test_one_failing_contract_does_not_stop_the_others(self):
		failing = self.paid_contract()
		other = self.paid_contract(create_team_with_billing_address("India"))
		signed = [self.order(failing, "EOF-0001"), self.order(other, "EOF-0002")]
		connection, _ = self.frappe_io(signed, pdfs={"EOF-0001": b"<html>Login</html>"})

		with connection:
			sync_signed_contracts()

		self.assertEqual(
			frappe.db.get_value("Enterprise Contract", failing.name, "status"), "Pending Signature"
		)
		self.assertEqual(frappe.db.get_value("Enterprise Contract", other.name, "status"), "Active")
		self.assertTrue(
			frappe.db.exists(
				"Error Log", {"reference_doctype": "Enterprise Contract", "reference_name": failing.name}
			)
		)

	def test_contract_that_fails_to_save_leaves_no_file_behind(self):
		contract = self.paid_contract()
		connection, _ = self.frappe_io([self.order(contract)])

		files_at_save = []

		def fail_save(*args, **kwargs):
			files_at_save.extend(self.saved_files(contract))
			raise frappe.ValidationError("price lock changed")

		with connection, patch(CONTRACT_SAVE, side_effect=fail_save):
			sync_signed_contracts()

		self.assertTrue(files_at_save)  # The PDF was written before the save failed.
		self.assertFalse(frappe.db.exists("File", {"attached_to_name": contract.name}))
		self.assertEqual(self.saved_files(contract), [])
		self.assertTrue(
			frappe.db.exists(
				"Error Log", {"reference_doctype": "Enterprise Contract", "reference_name": contract.name}
			)
		)

	def test_sync_button_checks_one_contract_now(self):
		contract = self.paid_contract()
		connection, client = self.frappe_io([])

		with connection:
			self.assertFalse(contract.sync_signature())
		self.assertEqual(self.list_filters(client)[0], ["fc_contract_id", "in", [contract.name]])

		client.post_process.return_value = [self.order(contract)]
		with connection:
			self.assertTrue(contract.sync_signature())
		self.assertEqual(frappe.db.get_value("Enterprise Contract", contract.name, "status"), "Active")

	def test_sync_button_is_only_for_contracts_waiting_for_a_signature(self):
		contract = create_contract(self.team, self.make_order())

		with self.assertRaisesRegex(frappe.ValidationError, "nothing to sync"):
			contract.sync_signature()

	def test_sync_button_needs_write_access(self):
		# A fresh copy: insert(ignore_permissions=True) leaves that flag on the created doc.
		contract = frappe.get_doc("Enterprise Contract", self.paid_contract().name)
		frappe.set_user(create_staff_user("Press Support L1"))
		self.addCleanup(frappe.set_user, "Administrator")

		with self.assertRaises(frappe.PermissionError):
			contract.sync_signature()
