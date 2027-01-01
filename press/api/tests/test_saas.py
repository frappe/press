# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.api.saas import account_request, get_site_url_and_sid
from press.press.doctype.account_request.test_account_request import create_test_account_request
from press.press.doctype.site.site import Site
from press.press.doctype.site.test_site import create_test_site


class TestAccountRequest(FrappeTestCase):
	@patch("press.api.saas.check_subdomain_availability", return_value=True)
	def test_invalid_country_is_escaped_in_the_error(self, _):
		country = "<img src=x onerror=alert(1)>"

		with self.assertRaises(frappe.ValidationError) as context:
			account_request("subdomain", "guest@example.com", "Guest", "User", country, "frappe")

		message = str(context.exception)
		self.assertNotIn(country, message)
		self.assertIn(frappe.utils.escape_html(country), message)


class TestAPISaas(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.site = create_test_site()
		self.account_request = create_test_account_request(subdomain=self.site.subdomain)
		self.site.db_set("account_request", self.account_request.name)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def get_url(self, key, domain_side_effect=None):
		frappe.set_user("Guest")
		with (
			patch(
				"press.api.saas.get_erpnext_domain",
				return_value=self.site.domain,
				side_effect=domain_side_effect,
			),
			patch.object(Site, "login_as_admin", return_value="https://site/app?sid=x"),
		):
			return get_site_url_and_sid(key)

	def test_setup_key_logs_in_once(self):
		key = self.account_request.request_key
		self.assertEqual(self.get_url(key), "https://site/app?sid=x")
		self.assertFalse(frappe.db.get_value("Account Request", self.account_request.name, "request_key"))

		with self.assertRaises(frappe.ValidationError):
			self.get_url(key)

	def test_expired_setup_key_is_rejected(self):
		self.account_request.db_set("request_key_expiration_time", frappe.utils.add_to_date(hours=-1))

		with self.assertRaises(frappe.ValidationError):
			self.get_url(self.account_request.request_key)

	def test_setup_key_spent_by_concurrent_request_is_rejected(self):
		def spend_key_concurrently():
			# Another request spends the key after this one's lookup but before the locked re-check
			frappe.db.set_value("Account Request", self.account_request.name, "request_key", "")
			return self.site.domain

		with self.assertRaises(frappe.ValidationError):
			self.get_url(self.account_request.request_key, domain_side_effect=spend_key_concurrently)

	def get_team_user_url(self):
		self.site.db_set("additional_system_user_created", 1)
		frappe.set_user("Guest")
		with (
			patch("press.api.saas.get_erpnext_domain", return_value=self.site.domain),
			patch.object(Site, "get_login_sid", return_value="x"),
		):
			return get_site_url_and_sid(self.account_request.request_key)

	def test_setup_key_logs_guest_in_as_team_user_without_consent_check_or_notification(self):
		url = self.get_team_user_url()
		self.assertEqual(url, f"https://{self.site.host_name or self.site.name}/app?sid=x")
		notification = {"team": self.site.team, "type": "Resource Access", "reference_name": self.site.name}
		self.assertFalse(frappe.db.exists("Press Notification", notification))

	def test_setup_key_refuses_team_user_login_to_inactive_site(self):
		self.site.db_set("status", "Suspended")
		with self.assertRaisesRegex(frappe.ValidationError, "Site is in .*suspended.* state"):
			self.get_team_user_url()
