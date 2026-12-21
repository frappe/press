# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json
import os
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.account_deletion.team_redaction import TeamRedaction
from press.press.doctype.team.test_team import create_paid_invoice, create_test_team
from press.utils.deleted_user import DELETED_USER, REDACTED


def create_version(doctype: str, name: str, changed: list) -> str:
	version = frappe.get_doc(
		{
			"doctype": "Version",
			"ref_doctype": doctype,
			"docname": name,
			"data": json.dumps({"changed": changed}),
		}
	)
	return version.insert(ignore_permissions=True).name


@patch("frappe.db.commit", new=Mock())
def create_mail(doctype: str, name: str) -> str:
	mail = {"doctype": "Communication", "communication_type": "Automated Message", "subject": "Invoice"}
	mail |= {"reference_doctype": doctype, "reference_name": name, "content": "Hello Jane"}
	return frappe.get_doc(mail).insert(ignore_permissions=True).name


class TestTeamRedaction(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_team()
		self.user = str(self.team.user)
		self.team.db_set({"billing_name": "Jane Corp Pvt Ltd", "phone_number": "+919999999999"})

	def tearDown(self):
		frappe.db.rollback()

	def test_redaction_clears_personal_fields_of_the_team(self):
		TeamRedaction(self.team, [self.user]).redact()

		values = frappe.db.get_value("Team", self.team.name, ["billing_name", "phone_number"])
		self.assertEqual(values, (None, None))

	def test_redaction_removes_every_member_from_the_team(self):
		other = create_test_team()
		kept = other.user
		for team in (self.team, other):
			team.append("team_members", {"user": kept})
			team.save()

		TeamRedaction(self.team, [self.user]).redact()

		self.assertFalse(frappe.db.exists("Team Member", {"parent": self.team.name}))
		self.assertTrue(frappe.db.exists("Team Member", {"user": kept}))

	def test_redaction_deletes_the_team_addresses_named_by_the_billing_name(self):
		address = frappe.get_doc(
			{
				"doctype": "Address",
				"address_title": "Jane Corp",
				"address_line1": "12 Baker Street",
				"city": "Berlin",
				"country": "Germany",
				"links": [{"link_doctype": "Team", "link_name": self.team.name}],
			}
		).insert(ignore_permissions=True)
		self.team.db_set("billing_address", address.name)

		TeamRedaction(self.team, [self.user]).redact()

		self.assertFalse(frappe.db.exists("Address", address.name))
		self.assertFalse(frappe.db.exists("Dynamic Link", {"parent": address.name}))
		self.assertIsNone(frappe.db.get_value("Team", self.team.name, "billing_address"))

	def test_redaction_keeps_an_address_that_another_team_links_to(self):
		other = create_test_team()
		links = [{"link_doctype": "Team", "link_name": name} for name in (self.team.name, other.name)]
		address = {"doctype": "Address", "address_title": "Shared", "address_line1": "1 Road"}
		address = frappe.get_doc({**address, "city": "Berlin", "country": "Germany", "links": links})
		address.insert(ignore_permissions=True)

		TeamRedaction(self.team, [self.user]).redact()

		remaining = frappe.get_all("Dynamic Link", {"parent": address.name}, pluck="link_name")
		self.assertEqual(remaining, [other.name])

	def test_redaction_deletes_mails_about_the_team_documents_only(self):
		own, other = create_paid_invoice(self.team), create_paid_invoice(create_test_team())
		mails = {
			key: create_mail(doctype, name)
			for key, doctype, name in (
				("team", "Team", self.team.name),
				("own", "Invoice", own.name),
				("other", "Invoice", other.name),
			)
		}

		TeamRedaction(self.team, [self.user]).redact()

		self.assertFalse(frappe.db.exists("Communication", mails["team"]))
		self.assertFalse(frappe.db.exists("Communication", mails["own"]))
		self.assertTrue(frappe.db.exists("Communication", mails["other"]))

	def test_redaction_keeps_invoice_amounts_and_redacts_the_customer(self):
		create_paid_invoice(self.team)

		TeamRedaction(self.team, [self.user]).redact()

		invoice = frappe.get_last_doc("Invoice", {"team": self.team.name})
		self.assertEqual((invoice.customer_name, invoice.customer_email), (REDACTED, DELETED_USER))
		self.assertEqual(invoice.amount_paid, 100)

	def test_redaction_redacts_the_account_requests_of_the_members(self):
		self.assertTrue(frappe.db.exists("Account Request", {"email": self.user}))

		frappe.db.set_value("Account Request", {"email": self.user}, "team", self.user)

		TeamRedaction(self.team, [self.user]).redact()

		self.assertFalse(frappe.db.exists("Account Request", {"email": self.user}))
		self.assertFalse(frappe.db.exists("Account Request", {"team": self.user}))

	def test_redaction_redacts_the_team_invitations_and_revokes_their_keys(self):
		invitee = f"{frappe.generate_hash(length=10)}@example.com"
		invitation = frappe.get_doc(
			{"doctype": "Account Request", "team": self.team.name, "email": invitee, "invited_by": self.user}
		)
		invitation.request_key = frappe.generate_hash()
		invitation.db_insert()

		TeamRedaction(self.team, [self.user]).redact()

		values = frappe.db.get_value(
			"Account Request", invitation.name, ["email", "invited_by", "request_key"]
		)
		self.assertEqual(values, (DELETED_USER, None, None))

	def test_redaction_clears_the_stripe_event_payloads_of_the_team(self):
		payload = json.dumps({"data": {"object": {"email": self.user, "name": "Jane Doe"}}})
		log = frappe.get_doc({"doctype": "Stripe Webhook Log", "team": self.team.name, "payload": payload})
		log.name = f"evt_{frappe.generate_hash(length=10)}"
		log.db_insert()

		TeamRedaction(self.team, [self.user]).redact()

		self.assertEqual(frappe.db.get_value("Stripe Webhook Log", log.name, "payload"), "{}")

	def test_redaction_deletes_the_public_company_logo_file_of_the_team(self):
		logo = {"doctype": "File", "file_name": f"{frappe.generate_hash(length=8)}.txt", "content": b"logo"}
		logo |= {"attached_to_doctype": "Team", "attached_to_name": self.team.name, "is_private": 0}
		file = frappe.get_doc(logo).insert(ignore_permissions=True)
		path = file.get_full_path()
		self.team.db_set("company_logo", file.file_url)

		TeamRedaction(self.team, [self.user]).redact()

		self.assertFalse(frappe.db.exists("File", file.name))
		self.assertFalse(os.path.exists(path))
		self.assertFalse(frappe.db.exists("Comment", {"content": ("like", f"%{file.file_name}%")}))

	def test_redaction_deletes_change_history_of_the_team_record_itself(self):
		version = create_version("Team", self.team.name, [["billing_name", "Old Name Ltd", self.user]])

		TeamRedaction(self.team, [self.user]).redact()

		self.assertFalse(frappe.db.exists("Version", version))

	def test_redaction_rewrites_change_history_of_team_documents_only(self):
		invoice = create_paid_invoice(self.team)
		changed = [["customer_name", "Jane Corp Pvt Ltd", self.user], ["status", "Draft", "Paid"]]
		own = create_version("Invoice", invoice.name, changed)
		other_invoice = create_paid_invoice(create_test_team())
		other = create_version("Invoice", other_invoice.name, [["customer_email", "", self.user]])

		TeamRedaction(self.team, [self.user]).redact()

		own_data = json.loads(frappe.db.get_value("Version", own, "data"))
		self.assertEqual(
			own_data["changed"], [["customer_name", REDACTED, DELETED_USER], ["status", "Draft", "Paid"]]
		)
		self.assertIn(self.user, frappe.db.get_value("Version", other, "data"))

	def test_redaction_binds_secrets_with_quotes_and_backslashes_as_values(self):
		self.team.db_set("billing_name", 'Jane "J" Corp\\')
		invoice = create_paid_invoice(self.team)
		version = create_version("Invoice", invoice.name, [["customer_name", "", 'Jane "J" Corp\\']])

		TeamRedaction(self.team, [self.user]).redact()

		data = json.loads(frappe.db.get_value("Version", version, "data"))
		self.assertEqual(data["changed"], [["customer_name", "", REDACTED]])

	def test_redaction_deletes_the_cards_and_resets_the_payment_mode(self):
		name = str(self.team.name)
		card = {"doctype": "Stripe Payment Method", "name": frappe.generate_hash(), "team": name}
		frappe.get_doc({**card, "name_on_card": "Jane Doe", "is_default": 1}).db_insert()
		charge = {"doctype": "Stripe Micro Charge Record", "name": frappe.generate_hash()}
		frappe.get_doc({**charge, "stripe_payment_method": card["name"]}).db_insert()
		self.team.db_set({"default_payment_method": card["name"], "payment_mode": "Card"})
		version = create_version("Stripe Payment Method", card["name"], [["name_on_card", "", "Jane Doe"]])

		TeamRedaction(self.team, [self.user]).redact()

		self.assertFalse(frappe.db.exists("Stripe Payment Method", card["name"]))
		self.assertFalse(frappe.db.exists("Version", version))
		fields = ["default_payment_method", "payment_mode"]
		self.assertEqual(frappe.db.get_value("Team", name, fields), (None, None))
		self.assertIsNone(frappe.db.get_value(charge["doctype"], charge["name"], "stripe_payment_method"))

	def test_redaction_clears_the_payment_records_and_their_history(self):
		mandate = {"doctype": "Razorpay Mandate", "name": frappe.generate_hash(), "team": self.team.name}
		frappe.get_doc({**mandate, "upi_vpa": "jane@okbank", "contact": "+919812345678"}).db_insert()
		changed = [["upi_vpa", "", "jane@okbank"], ["contact", "", "+919812345678"], ["status", "", "Active"]]
		version = create_version("Razorpay Mandate", mandate["name"], changed)

		TeamRedaction(self.team, [self.user]).redact()

		values = frappe.db.get_value("Razorpay Mandate", mandate["name"], ["upi_vpa", "contact"])
		self.assertEqual(values, (None, None))
		data = str(frappe.db.get_value("Version", version, "data"))
		self.assertNotIn("jane@okbank", data)
		self.assertNotIn("+919812345678", data)
		self.assertIn("Active", data)

	def test_redaction_matches_multi_line_values_escaped_in_change_history(self):
		self.team.db_set("billing_name", "Jane\nCorp")
		invoice = create_paid_invoice(self.team)
		version = create_version("Invoice", invoice.name, [["customer_name", "", "Jane\nCorp"]])

		TeamRedaction(self.team, [self.user]).redact()

		self.assertNotIn("Jane", frappe.db.get_value("Version", version, "data"))
