# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.enterprise_contract.sales_enquiry import COULD_NOT_SEND, send_enquiry
from press.press.doctype.enterprise_contract.test_enterprise_contract import (
	create_team_with_billing_address,
)

CONNECTION = "press.press.doctype.enterprise_contract.sales_enquiry.get_frappe_io_connection"
DETAILS = {
	"full_name": "Asha Rao",
	"email": "asha@acme.test",
	"phone": "+91 98200 00000",
	"company": "Acme Industries",
	"message": "We run ERPNext on two servers and want support.",
}


class TestSalesEnquiry(FrappeTestCase):
	def setUp(self):
		self.team = create_team_with_billing_address("India")

	def tearDown(self):
		frappe.db.rollback()

	def sent(self, details: dict, post_error: Exception | None = None) -> MagicMock:
		client = MagicMock(url="https://frappe.test", headers={})
		if post_error:
			client.session.post.side_effect = post_error
		with patch(CONNECTION, return_value=client):
			send_enquiry(self.team, details)
		return client.session.post

	def test_sends_the_details_with_the_team(self):
		post = self.sent(DETAILS)

		post.assert_called_once()
		self.assertEqual(post.call_args.args[0], "https://frappe.test/api/method/create-enterprise-lead")
		self.assertEqual(
			post.call_args.kwargs["data"],
			{**DETAILS, "team": self.team.name, "country": "India", "currency": "INR"},
		)
		self.assertIn("timeout", post.call_args.kwargs)

	def test_name_and_valid_email_are_required(self):
		for missing in ({"full_name": " "}, {"email": "not-an-email"}):
			with self.subTest(missing=missing), self.assertRaises(frappe.ValidationError):
				self.sent({**DETAILS, **missing})

	def test_long_message_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			self.sent({**DETAILS, "message": "x" * 2001})

	def test_frappe_io_failure_is_logged_and_shown(self):
		before = frappe.db.count("Error Log")

		with self.assertRaises(frappe.ValidationError) as raised:
			self.sent(DETAILS, post_error=ConnectionError("frappe.io is down"))

		self.assertIn(COULD_NOT_SEND, str(raised.exception))
		self.assertEqual(frappe.db.count("Error Log"), before + 1)

	def test_dashboard_api_sends_for_the_current_team(self):
		from press.api.enterprise_contract import contact_sales

		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(self.team.user)
		with patch("press.api.enterprise_contract.send_enquiry") as send:
			contact_sales(frappe.as_json(DETAILS))

		team, details = send.call_args.args
		self.assertEqual(team.name, self.team.name)
		self.assertEqual(details, DETAILS)
