# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import json
from urllib.parse import quote

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import set_request

from press.api.cookies import update_preferences

ANALYTICS_ON = json.dumps({"analytics": True, "functionality": True, "performance": False})
ANALYTICS_OFF = json.dumps({"analytics": False, "functionality": True, "performance": False})


class TestCookies(FrappeTestCase):
	def setUp(self):
		frappe.local.cookie_manager = None

	def tearDown(self):
		frappe.local.cookie_manager = None
		frappe.local.request = None
		frappe.db.rollback()

	def update(self, preferences: str, cookie: str | None = None) -> int:
		headers = {"Cookie": f"cookie_perms={quote(cookie)}"} if cookie else {}
		set_request(method="POST", headers=headers)
		before = frappe.db.count("Cookie Preference Log")
		update_preferences(preferences)
		return frappe.db.count("Cookie Preference Log") - before

	def test_logs_first_consent_to_analytics(self):
		self.assertEqual(self.update(ANALYTICS_ON), 1)
		self.assertEqual(frappe.local.cookie_manager.cookies["cookie_perms"]["value"], ANALYTICS_ON)

	def test_logs_change_read_from_the_cookie(self):
		self.assertEqual(self.update(ANALYTICS_OFF, cookie=ANALYTICS_ON), 1)

	def test_skips_log_when_analytics_choice_is_unchanged(self):
		self.assertEqual(self.update(ANALYTICS_ON, cookie=ANALYTICS_ON), 0)
