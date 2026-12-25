# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe
from frappe.auth import validate_auth
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime, set_request

from press.auth import hook

DASHBOARD_API_PATH = "/api/method/press.api.account.get"
DENIED_API_PATH = "/api/method/frappe.client.get_list"
DISABLED_MESSAGE = "Your account is disabled"


def create_user(user_type: str = "Website User") -> str:
	user = frappe.get_doc(
		{
			"doctype": "User",
			"email": f"{frappe.generate_hash(length=10)}@auth-guard.test",
			"first_name": "Auth Guard",
			"user_type": user_type,
			"send_welcome_email": 0,
		}
	).insert(ignore_permissions=True)
	return str(user.name)


def create_bearer_token(user: str) -> str:
	client = frappe.get_doc(
		{
			"doctype": "OAuth Client",
			"app_name": "Auth Guard Test",
			"scopes": "all openid",
			"default_redirect_uri": "https://press.test.localhost/callback",
			"redirect_uris": "https://press.test.localhost/callback",
		}
	).insert(ignore_permissions=True)
	access_token = frappe.generate_hash(length=30)
	frappe.get_doc(
		{
			"doctype": "OAuth Bearer Token",
			"client": client.name,
			"user": user,
			"scopes": "all",
			"access_token": access_token,
			"expires_in": 3600,
			"expiration_time": add_to_date(now_datetime(), hours=1),
			"status": "Active",
		}
	).insert(ignore_permissions=True)
	return access_token


class TestAuthHookRejectsDisabledUsers(IntegrationTestCase):
	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.request = None
		frappe.db.rollback()

	def run_hook_as(self, user: str, path: str = DASHBOARD_API_PATH):
		frappe.set_user(user)
		set_request(method="GET", path=path)
		hook()

	def assert_rejected_as_disabled(self, user: str, path: str = DASHBOARD_API_PATH):
		with self.assertRaises(frappe.AuthenticationError) as context:
			self.run_hook_as(user, path)
		self.assertIs(type(context.exception), frappe.AuthenticationError)
		self.assertEqual(str(context.exception), DISABLED_MESSAGE)

	def test_enabled_website_user_passes_on_dashboard_api(self):
		self.run_hook_as(create_user())

	def test_disabled_website_user_with_resumed_session_is_rejected(self):
		user = create_user()
		frappe.db.set_value("User", user, "enabled", 0)
		self.assert_rejected_as_disabled(user)

	def test_disabled_website_user_is_rejected_on_public_page(self):
		user = create_user()
		frappe.db.set_value("User", user, "enabled", 0)
		self.assert_rejected_as_disabled(user, "/dashboard")

	def test_disabled_system_user_is_rejected_before_system_user_exemption(self):
		user = create_user("System User")
		frappe.db.set_value("User", user, "enabled", 0)
		self.assert_rejected_as_disabled(user, DENIED_API_PATH)

	def test_user_disabled_without_cache_invalidation_is_rejected(self):
		"""A stale cached User row with enabled = 1 must not let the user through."""
		user = create_user()
		self.assertEqual(frappe.get_cached_value("User", user, "enabled"), 1)
		frappe.db.sql("update `tabUser` set enabled = 0 where name = %s", (user,))
		self.assertEqual(frappe.get_cached_value("User", user, "enabled"), 1)
		self.assert_rejected_as_disabled(user)

	def test_session_of_nonexistent_user_is_rejected(self):
		self.assert_rejected_as_disabled(f"{frappe.generate_hash(length=10)}@auth-guard.test")

	def test_guest_passes_on_allowed_public_endpoint(self):
		self.run_hook_as("Guest", "/api/method/ping")

	def test_guest_can_reach_only_the_endpoint_of_bridge(self):
		self.run_hook_as("Guest", "/api/method/bridge.api.receive")
		with self.assertRaises(frappe.AuthenticationError):
			self.run_hook_as("Guest", "/api/method/bridge.api.other")

	def test_guest_is_still_rejected_on_denied_api_path(self):
		with self.assertRaises(frappe.AuthenticationError) as context:
			self.run_hook_as("Guest", DENIED_API_PATH)
		self.assertEqual(str(context.exception), "Access not allowed for this URL")

	def test_administrator_passes_on_denied_api_path(self):
		self.run_hook_as("Administrator", DENIED_API_PATH)

	def test_disabled_user_with_oauth_bearer_token_is_rejected(self):
		user = create_user()
		access_token = create_bearer_token(user)
		frappe.db.set_value("User", user, "enabled", 0)
		frappe.set_user("Guest")
		set_request(
			method="GET",
			path=DASHBOARD_API_PATH,
			base_url="https://press.test.localhost",
			headers={"Authorization": f"Bearer {access_token}"},
		)

		with self.assertRaises(frappe.AuthenticationError) as context:
			validate_auth()

		self.assertEqual(frappe.session.user, user)
		self.assertEqual(str(context.exception), DISABLED_MESSAGE)

	def test_enabled_user_with_oauth_bearer_token_passes(self):
		user = create_user()
		access_token = create_bearer_token(user)
		frappe.set_user("Guest")
		set_request(
			method="GET",
			path=DASHBOARD_API_PATH,
			base_url="https://press.test.localhost",
			headers={"Authorization": f"Bearer {access_token}"},
		)

		validate_auth()

		self.assertEqual(frappe.session.user, user)
