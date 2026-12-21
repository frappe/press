# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from press.press.doctype.team.test_team import create_paid_invoice, create_test_team
from press.press.doctype.team_deletion_request.billing_redaction import BillingRedaction
from press.press.doctype.team_deletion_request.test_team_redaction import create_version

BILLING_NAME = "Jane Corp Pvt Ltd"
GSTIN = "27AAPFU0939F1ZV"


class TestBillingRedaction(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_team()
		self.team.db_set({"billing_name": BILLING_NAME, "mpesa_tax_id": "P051234567Z", "team_title": "Kept"})
		self.name = str(self.team.name)
		address = {
			"doctype": "Address",
			"address_title": BILLING_NAME,
			"address_line1": "12 Baker Street",
			"city": "Mumbai",
			"state": "Maharashtra",
			"country": "India",
			"gstin": GSTIN,
			"links": [{"link_doctype": "Team", "link_name": self.name}],
		}
		self.address = frappe.get_doc(address).insert(ignore_permissions=True).name
		self.team.db_set("billing_address", self.address)
		self.team.reload()

	def tearDown(self):
		frappe.db.rollback()

	def test_redaction_clears_the_billing_details_and_keeps_the_team_and_invoices(self):
		invoice = create_paid_invoice(self.team)
		fields = ["billing_name", "billing_address", "mpesa_tax_id", "team_title"]

		BillingRedaction(self.team).redact()

		self.assertEqual(frappe.db.get_value("Team", self.team.name, fields), (None, None, None, "Kept"))
		self.assertFalse(frappe.db.exists("Address", self.address))
		self.assertTrue(frappe.db.exists("Invoice", invoice.name))

	def test_redaction_deletes_the_cards_and_resets_the_payment_mode(self):
		card = {"doctype": "Stripe Payment Method", "name": frappe.generate_hash(), "team": self.name}
		frappe.get_doc({**card, "name_on_card": "Jane Doe", "is_default": 1}).db_insert()
		charge = {"doctype": "Stripe Micro Charge Record", "name": frappe.generate_hash()}
		frappe.get_doc({**charge, "stripe_payment_method": card["name"]}).db_insert()
		self.team.db_set({"default_payment_method": card["name"], "payment_mode": "Card"})
		version = create_version("Stripe Payment Method", card["name"], [["name_on_card", "", "Jane Doe"]])

		BillingRedaction(self.team).redact()

		self.assertFalse(frappe.db.exists("Stripe Payment Method", card["name"]))
		self.assertFalse(frappe.db.exists("Version", version))
		fields = ["default_payment_method", "payment_mode"]
		self.assertEqual(frappe.db.get_value("Team", self.name, fields), (None, None))
		self.assertIsNone(frappe.db.get_value(charge["doctype"], charge["name"], "stripe_payment_method"))

	def test_redaction_removes_the_billing_details_from_the_team_history(self):
		changed = [["billing_name", "", BILLING_NAME], ["billing_address", "", self.address]]
		version = create_version("Team", self.name, [*changed, ["team_title", "", "Kept"]])

		BillingRedaction(self.team).redact()

		data = str(frappe.db.get_value("Version", version, "data"))
		for secret in (BILLING_NAME, self.address):
			self.assertNotIn(secret, data)
		self.assertIn("Kept", data)

	def test_redaction_clears_the_payment_records_and_their_history(self):
		mandate = {"doctype": "Razorpay Mandate", "name": frappe.generate_hash(), "team": self.name}
		frappe.get_doc({**mandate, "upi_vpa": "jane@okbank", "contact": "+919812345678"}).db_insert()
		changed = [["upi_vpa", "", "jane@okbank"], ["contact", "", "+919812345678"], ["status", "", "Active"]]
		version = create_version("Razorpay Mandate", mandate["name"], changed)

		BillingRedaction(self.team).redact()

		values = frappe.db.get_value("Razorpay Mandate", mandate["name"], ["upi_vpa", "contact"])
		self.assertEqual(values, (None, None))
		data = str(frappe.db.get_value("Version", version, "data"))
		self.assertNotIn("jane@okbank", data)
		self.assertNotIn("+919812345678", data)
		self.assertIn("Active", data)
