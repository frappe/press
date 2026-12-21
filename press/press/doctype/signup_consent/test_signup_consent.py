# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from typing import TYPE_CHECKING

import frappe
from frappe.tests import IntegrationTestCase

from press.press.doctype.account_request.test_account_request import create_test_account_request
from press.press.doctype.signup_consent.signup_consent import record_signup_consent

if TYPE_CHECKING:
	from press.press.doctype.account_request.account_request import AccountRequest


class TestSignupConsent(IntegrationTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_signup_consent_cannot_be_changed_after_it_is_recorded(self):
		account_request: AccountRequest = create_test_account_request("consent")
		consent = record_signup_consent(account_request.email, str(account_request.name))

		consent.ip_address = "203.0.113.7"
		self.assertRaisesRegex(
			frappe.ValidationError, "A signup consent can't be changed once it's given", consent.save
		)
