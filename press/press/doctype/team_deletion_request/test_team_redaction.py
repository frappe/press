# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.team.test_team import create_paid_invoice, create_test_team
from press.press.doctype.team_deletion_request.team_redaction import TeamRedaction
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

	def test_redaction_keeps_invoice_amounts_and_redacts_the_customer(self):
		create_paid_invoice(self.team)

		TeamRedaction(self.team, [self.user]).redact()

		invoice = frappe.get_last_doc("Invoice", {"team": self.team.name})
		self.assertEqual((invoice.customer_name, invoice.customer_email), (REDACTED, DELETED_USER))
		self.assertEqual(invoice.amount_paid, 100)

	def test_redaction_redacts_the_account_requests_of_the_members(self):
		self.assertTrue(frappe.db.exists("Account Request", {"email": self.user}))

		TeamRedaction(self.team, [self.user]).redact()

		self.assertFalse(frappe.db.exists("Account Request", {"email": self.user}))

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

	def test_redaction_matches_multi_line_values_escaped_in_change_history(self):
		self.team.db_set("billing_name", "Jane\nCorp")
		invoice = create_paid_invoice(self.team)
		version = create_version("Invoice", invoice.name, [["customer_name", "", "Jane\nCorp"]])

		TeamRedaction(self.team, [self.user]).redact()

		self.assertNotIn("Jane", frappe.db.get_value("Version", version, "data"))
