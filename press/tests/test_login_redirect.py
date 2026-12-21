# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import set_request

from press.api.google import redirect_after_login
from press.www.login import get_context, same_origin_path

AUTHORIZE_PATH = "/api/method/frappe.integrations.oauth2.authorize?client_id=abc&state=xyz"


class TestLoginRedirect(IntegrationTestCase):
	def setUp(self):
		set_request(method="GET", path="/login", base_url="http://cloud.test")

	def tearDown(self):
		frappe.form_dict.pop("redirect-to", None)
		frappe.local.flags.redirect_location = None

	def redirect_location(self, redirect_to: str | None = None) -> str:
		frappe.form_dict["redirect-to"] = redirect_to
		with self.assertRaises(frappe.Redirect) as raised:
			get_context(frappe._dict())
		self.assertEqual(raised.exception.http_status_code, 302)
		return frappe.local.flags.redirect_location

	def test_same_origin_full_url_becomes_path_with_query(self):
		self.assertEqual(same_origin_path(f"http://cloud.test{AUTHORIZE_PATH}"), AUTHORIZE_PATH)

	def test_other_host_scheme_relative_and_backslash_urls_are_dropped(self):
		for url in ("https://evil.test/x", "//evil.test/x", "/\\evil.test/x", "javascript:alert(1)", "x"):
			with self.subTest(url=url):
				self.assertIsNone(same_origin_path(url))

	def test_redirect_to_is_passed_to_dashboard_login_as_redirect(self):
		self.assertEqual(
			self.redirect_location(f"http://cloud.test{AUTHORIZE_PATH}"),
			"/dashboard/login?redirect=%2Fapi%2Fmethod%2Ffrappe.integrations.oauth2.authorize"
			"%3Fclient_id%3Dabc%26state%3Dxyz",
		)

	def test_missing_or_foreign_redirect_to_goes_to_plain_dashboard_login(self):
		self.assertEqual(self.redirect_location(), "/dashboard/login")
		self.assertEqual(self.redirect_location("https://evil.test/x"), "/dashboard/login")

	def test_google_login_keeps_dashboard_login_redirect(self):
		url_args = frappe.as_json({"redirect": AUTHORIZE_PATH, "utm_source": "x"})
		self.assertEqual(redirect_after_login({"url_args": url_args}), AUTHORIZE_PATH)

	def test_google_login_ignores_missing_foreign_or_list_redirect(self):
		for url_args in (None, "[]", '{"redirect": "//evil.test/x"}', '{"redirect": ["/a", "/b"]}'):
			with self.subTest(url_args=url_args):
				self.assertIsNone(redirect_after_login({"url_args": url_args}))
