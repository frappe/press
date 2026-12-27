# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from __future__ import annotations

from unittest.mock import patch

import frappe
import pyotp
from frappe.tests.utils import FrappeTestCase
from frappe.utils.password import get_decrypted_password

from press.press.doctype.team.test_team import create_test_press_admin_team
from press.press.doctype.user_2fa.test_user_2fa import create_test_user_2fa
from press.utils.confirmation_code import MAX_ATTEMPTS, ConfirmationCode

SITE = "acme.example.com"


@patch("press.api.account.send_mail_in_background")
class TestConfirmationCode(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.user = create_test_press_admin_team().user
		self.code = ConfirmationCode(self.user, SITE)

	def tearDown(self):
		frappe.cache.delete(self.code._attempts_key)
		frappe.cache.delete(self.code.emailed_code.resend_key)
		self.code.emailed_code.clear()
		frappe.db.rollback()

	def emailed(self, send_mail) -> str:
		self.code.request("reset all user passwords")
		return send_mail.call_args.kwargs["args"]["otp"]

	def turn_on_2fa(self, days_ago: int) -> str:
		create_test_user_2fa(self.user)
		turned_on = frappe.utils.add_days(frappe.utils.now_datetime(), -days_ago)
		frappe.db.set_value("User 2FA", self.user, "recovery_codes_last_viewed_at", turned_on)
		return pyotp.TOTP(get_decrypted_password("User 2FA", self.user, "totp_secret")).now()

	def test_user_without_2fa_gets_a_code_by_email_that_works_once(self, send_mail):
		code = self.emailed(send_mail)

		self.assertEqual(send_mail.call_args.kwargs["recipients"], self.user)
		self.code.check(f" {code[:3]} {code[3:]} ")
		self.assertRaisesRegex(frappe.ValidationError, "wrong or has expired", self.code.check, code)

	def test_emailed_code_only_works_for_its_own_site(self, send_mail):
		code = self.emailed(send_mail)

		with self.assertRaisesRegex(frappe.ValidationError, "wrong or has expired"):
			ConfirmationCode(self.user, "other.example.com").check(code)

	def test_second_request_soon_after_says_that_no_new_code_was_sent(self, send_mail):
		self.assertTrue(self.code.request("reset all user passwords")["sent"])
		self.assertFalse(self.code.request("reset all user passwords")["sent"])
		send_mail.assert_called_once()

	def test_user_with_2fa_uses_the_code_from_their_app(self, send_mail):
		code = self.turn_on_2fa(days_ago=30)

		self.assertEqual(self.code.request("reset all user passwords"), {"method": "app"})
		send_mail.assert_not_called()
		self.code.check(code)

	def test_app_that_was_just_set_up_does_not_count(self, send_mail):
		app_code = self.turn_on_2fa(days_ago=1)

		self.assertEqual(self.code.request("reset all user passwords")["method"], "email")
		self.assertRaisesRegex(frappe.ValidationError, "wrong or has expired", self.code.check, app_code)

	def test_right_code_is_refused_after_too_many_wrong_ones(self, send_mail):
		code = self.emailed(send_mail)
		for _ in range(MAX_ATTEMPTS):
			self.assertRaisesRegex(frappe.ValidationError, "wrong or has expired", self.code.check, "000000")

		self.assertRaisesRegex(frappe.ValidationError, "Too many wrong codes", self.code.check, code)
