# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json
import re
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.enterprise_contract.sales_enquiry import (
	COULD_NOT_SEND,
	INVALID_EMAIL,
	INVALID_PHONE,
	NO_COUNTRY,
	send_enquiry,
)
from press.press.doctype.enterprise_contract.test_enterprise_contract import (
	create_team_with_billing_address,
)
from press.press.doctype.enterprise_warranty_plan.test_enterprise_warranty_plan import (
	create_test_enterprise_plan,
)

CONNECTION = "press.press.doctype.enterprise_contract.signature_request.get_frappe_io_connection"
DETAILS = {
	"first_name": "Asha",
	"last_name": "Rao",
	"email": "asha@acme.test",
	"phone": "+91 98200 12345",
	"company": "Acme Industries",
	"designation": "CTO/CIO",
	"number_of_employees": "51-200",
	"message": "We run ERPNext on two servers and want support.",
}


class TestSalesEnquiry(FrappeTestCase):
	def setUp(self):
		self.team = create_team_with_billing_address("India")
		self.client = MagicMock(url="https://frappe.test", headers={})

	def tearDown(self):
		frappe.db.rollback()

	def sent(self, details, post_error: Exception | None = None) -> MagicMock:
		if post_error:
			self.client.session.post.side_effect = post_error
		with patch(CONNECTION, return_value=self.client):
			send_enquiry(self.team, details)
		return self.client.session.post

	def assert_refused(self, details, message: str):
		frappe.clear_messages()
		with self.assertRaisesRegex(frappe.ValidationError, re.escape(message)):
			self.sent(details)
		self.client.session.post.assert_not_called()
		# A bare raise reaches the dashboard as "Internal Server Error"; the message log is what it shows.
		self.assertIn(message, frappe.as_json(frappe.message_log))

	def test_sends_the_details_with_the_team(self):
		post = self.sent(DETAILS)

		post.assert_called_once()
		self.assertEqual(post.call_args.args[0], "https://frappe.test/api/method/create-enterprise-lead")
		self.assertEqual(
			post.call_args.kwargs["data"],
			{
				**DETAILS,
				"apps": "[]",
				"team": self.team.name,
				"account_email": "Administrator",
				"country": "India",
				"currency": "INR",
			},
		)
		self.assertIn("timeout", post.call_args.kwargs)

	def test_fields_mandatory_on_frappe_io_are_required(self):
		for key, label in (
			("first_name", "first name"),
			("last_name", "last name"),
			("phone", "phone number"),
			("company", "organization name"),
		):
			with self.subTest(key=key):
				self.assert_refused({**DETAILS, key: " "}, label)

	def test_choices_must_be_frappe_io_options(self):
		for key, value in (
			("designation", ""),
			("designation", "Chief Wizard"),
			("number_of_employees", "50"),
		):
			with self.subTest(key=key, value=value):
				self.assert_refused({**DETAILS, key: value}, "Please choose")

	def test_sends_the_apps_of_the_enabled_plan_asked_about(self):
		plan = create_test_enterprise_plan(apps_covered="ERPNext\n Frappe HR \n")
		disabled = create_test_enterprise_plan(apps_covered="Helpdesk", enabled=0)

		self.assertEqual(self.sent_apps(plan.name), ["ERPNext", "Frappe HR"])
		self.assertEqual(self.sent_apps(disabled.name), [])
		self.assertEqual(self.sent_apps(["not", "a", "name"]), [])

	def sent_apps(self, plan) -> list[str]:
		self.client.session.post.reset_mock()
		post = self.sent({**DETAILS, "plan": plan})
		return json.loads(post.call_args.kwargs["data"]["apps"])

	def test_one_valid_email_is_required(self):
		for email in (
			"",
			"not-an-address",
			"a@acme.test, b@acme.test",
			"a@acme.test;b@acme.test",
			"Asha <asha@acme.test>",
			"(c)asha@acme.test",
		):
			with self.subTest(email=email):
				self.assert_refused({**DETAILS, "email": email}, INVALID_EMAIL)

	def test_phone_needs_a_valid_number_with_country_code(self):
		for phone in ("9820012345", "+91 12", "call me"):
			with self.subTest(phone=phone):
				self.assert_refused({**DETAILS, "phone": phone}, INVALID_PHONE)
		self.sent({**DETAILS, "phone": "+1 415 555 2671"})

	def test_team_without_a_country_is_asked_for_its_address(self):
		self.team.country = None
		self.assert_refused(DETAILS, NO_COUNTRY)

	def test_long_fields_are_refused(self):
		self.assert_refused({**DETAILS, "message": "x" * 2001}, "message")
		self.assert_refused({**DETAILS, "phone": "9" * 141}, "phone")
		self.sent({**DETAILS, "company": "x" * 140, "message": "x" * 2000})

	def test_details_must_be_a_form(self):
		self.assert_refused(["Asha"], "form")

	def test_frappe_io_failure_is_logged_and_shown(self):
		with (
			patch("frappe.log_error") as log_error,
			self.assertRaisesRegex(frappe.ValidationError, COULD_NOT_SEND),
		):
			self.sent(DETAILS, post_error=ConnectionError("frappe.io is down"))

		self.client.session.post.assert_called_once()
		# Deferred, or the throw's rollback would remove the log in production.
		self.assertTrue(log_error.call_args.kwargs["defer_insert"])
		self.assertEqual(log_error.call_args.kwargs["reference_name"], self.team.name)

	def test_dashboard_api_sends_for_the_current_team(self):
		from press.api.enterprise_contract import contact_sales

		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(self.team.user)
		with patch("press.api.enterprise_contract.send_enquiry") as send:
			contact_sales(frappe.as_json(DETAILS))

		team, details = send.call_args.args
		self.assertEqual(team.name, self.team.name)
		self.assertEqual(details, DETAILS)
