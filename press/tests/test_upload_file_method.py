# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import set_request

from press.overrides import upload_file
from press.tests.test_auth_disabled_user import create_user

BLOCKED_FRAMEWORK_METHOD = "frappe.client.get_time_zone"
ALLOWED_PRESS_METHOD = "press.api.account.country_list"


class TestUploadFileAppliesPressAllowlistToMethod(IntegrationTestCase):
	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.request = None
		frappe.db.rollback()

	def upload_as(self, user: str, method: str):
		frappe.set_user(user)
		set_request(method="POST", path="/api/method/upload_file")
		frappe.local.form_dict = frappe._dict(method=method)
		return upload_file()

	def test_website_user_cannot_call_blocked_framework_method_through_upload_file(self):
		with self.assertRaises(frappe.AuthenticationError) as context:
			self.upload_as(create_user(), BLOCKED_FRAMEWORK_METHOD)
		self.assertEqual(str(context.exception), "Access not allowed for this URL")

	def test_website_user_can_call_press_api_method_through_upload_file(self):
		countries = self.upload_as(create_user(), ALLOWED_PRESS_METHOD)
		self.assertIsInstance(countries, list)

	def test_system_user_can_call_framework_method_through_upload_file(self):
		user = create_user()
		frappe.get_doc("User", user).add_roles("System Manager")
		response = self.upload_as(user, BLOCKED_FRAMEWORK_METHOD)
		self.assertIn("time_zone", response)
