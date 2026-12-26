# Copyright (c) 2026, Frappe and Contributors
# See license.txt
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.api.client import run_doc_method
from press.api.tests.test_client import sign_in_as
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.team.test_team import create_test_press_admin_team


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestDatabaseUsageRefresh(FrappeTestCase):
	def setUp(self):
		self.team = create_test_press_admin_team()
		self.site = create_test_site(team=self.team.name)
		self.site.db_set("database_name", "_test_database")
		frappe.db.set_value("Database Server", self.site.database_server_name, "enable_schema_size_parser", 1)
		self.jobs = {"site": self.site.name, "job_type": "Refresh Database Usage"}

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def _refresh_from_dashboard(self) -> dict:
		sign_in_as(self.team)
		with patch.object(frappe.local, "request", frappe._dict(method="POST", headers={}), create=True):
			run_doc_method(dt="Site", dn=self.site.name, method="refresh_database_usage")
		return frappe.response.message

	def test_a_failed_job_is_reported_instead_of_starting_another(self):
		for status in ("Failure", "Delivery Failure"):
			with self.subTest(status=status):
				frappe.db.delete("Agent Job", self.jobs)
				self._refresh_from_dashboard()
				frappe.get_last_doc("Agent Job", self.jobs).db_set("status", status)

				response = self._refresh_from_dashboard()

				self.assertEqual(frappe.db.count("Agent Job", self.jobs), 1)
				self.assertTrue(response["failed"])
				self.assertFalse(response["synced"])

	def test_a_new_job_starts_15_minutes_after_a_failed_one(self):
		self._refresh_from_dashboard()
		frappe.get_last_doc("Agent Job", self.jobs).db_set(
			{"status": "Failure", "creation": frappe.utils.add_to_date(None, minutes=-16)}
		)

		response = self._refresh_from_dashboard()

		self.assertFalse(response["failed"])
		self.assertEqual(frappe.db.count("Agent Job", self.jobs), 2)
