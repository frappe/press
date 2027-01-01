# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import frappe
import pyotp
from frappe.utils.password import get_decrypted_password

from press.utils import otp as otp_purpose
from press.utils.otp import OneTimePassword

MAX_ATTEMPTS = 5
ATTEMPTS_WINDOW = 60 * 60
# Someone with a stolen login can turn on 2FA with their own app, so a new app doesn't count yet
TRUST_APP_AFTER_DAYS = 7


class ConfirmationCode:
	"""A code that the logged in user enters before a site action that can't be undone.

	It comes from their authenticator app, or by email when they don't use 2FA.
	"""

	def __init__(self, user: str, site: str):
		self.user = user
		self.site = site
		self.emailed_code = OneTimePassword(otp_purpose.SITE_ACTION, f"{user}:{site}")

	def request(self, action: str) -> dict:
		"""Email a code if the user needs one, and say where to find the code."""
		if self.uses_app:
			return {"method": "app"}

		email = frappe.db.get_value("User", self.user, "email")
		sent = not self.emailed_code.issued_recently
		if sent:
			self._send(email, action)
		return {"method": "email", "email": email, "sent": sent}

	def check(self, code: str | int | None):
		code = "".join(str(code or "").split())
		if not code:
			frappe.throw("Enter your verification code. If you can't see a field for it, reload this page.")

		self._count_attempt()
		if not self._matches(code):
			frappe.throw("This code is wrong or has expired. Check it, or get a new one.")
		frappe.cache.delete(self._attempts_key)

	@property
	def uses_app(self) -> bool:
		two_fa = frappe.db.get_value(
			"User 2FA", self.user, ["enabled", "recovery_codes_last_viewed_at"], as_dict=True
		)
		if not two_fa or not two_fa.enabled:
			return False
		# Turning on 2FA sets this too, because it shows the recovery codes
		viewed_at = two_fa.recovery_codes_last_viewed_at
		return not viewed_at or viewed_at < frappe.utils.add_days(
			frappe.utils.now_datetime(), -TRUST_APP_AFTER_DAYS
		)

	def _matches(self, code: str) -> bool:
		if self.uses_app:
			return pyotp.TOTP(get_decrypted_password("User 2FA", self.user, "totp_secret")).verify(code)
		return self.emailed_code.consume(code)

	def _send(self, email: str, action: str):
		from press.api.account import send_mail_in_background

		code = self.emailed_code.generate()
		send_mail_in_background(
			recipients=email,
			subject=f"{code} - Code to {action} on {self.site}",
			template="site_action_otp",
			args={"otp": code, "action": action, "site": self.site},
		)

	@property
	def _attempts_key(self) -> bytes:
		return frappe.cache.make_key(f"press_confirmation_attempts:{self.user}")

	def _count_attempt(self):
		# Counted before the check, so that guesses sent at the same time count too
		frappe.cache.set(self._attempts_key, 0, ex=ATTEMPTS_WINDOW, nx=True)
		if frappe.cache.incr(self._attempts_key) > MAX_ATTEMPTS:
			frappe.throw("Too many wrong codes. Try again in an hour.")
