# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from __future__ import annotations

import json
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.agent import Agent
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.site.test_site import create_test_site
from press.utils.confirmation_code import ConfirmationCode

QUERY_SUCCESS = {"success": True, "data": [{}, {}, {}]}


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestResetUserPasswords(FrappeTestCase):
	def setUp(self):
		self.site = create_test_site("resetuserpasswords")
		check = patch.object(ConfirmationCode, "check")
		self.check_code = check.start()
		self.addCleanup(check.stop)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def clear_cache_jobs(self) -> list[str]:
		return frappe.get_all("Agent Job", {"site": self.site.name, "job_type": "Clear Cache"}, pluck="name")

	def request_data(self, job: str) -> dict:
		return json.loads(frappe.db.get_value("Agent Job", job, "request_data"))

	def test_reset_deletes_login_passwords_reset_links_and_sessions(self):
		with patch.object(Agent, "run_sql_query_in_database", return_value=QUERY_SUCCESS) as run_query:
			self.site.reset_user_passwords("123456")

		_site, query, commit = run_query.call_args.args
		self.assertTrue(commit)
		passwords, reset_links, sessions = query.split(";\n")
		self.assertEqual(passwords, "DELETE FROM `__Auth` WHERE doctype = 'User' AND fieldname = 'password'")
		self.assertIn("SET reset_password_key = NULL", reset_links)
		self.assertEqual(sessions, "DELETE FROM `tabSessions`")

	def test_reset_clears_the_cache_in_its_own_job_and_logs_the_activity(self):
		with patch.object(Agent, "run_sql_query_in_database", return_value=QUERY_SUCCESS):
			# This one could clear the cache before the sessions are deleted
			self.site.clear_site_cache()
			earlier = self.clear_cache_jobs()
			self.site.reset_user_passwords("123456")

		(job,) = set(self.clear_cache_jobs()) - set(earlier)
		self.assertEqual(self.request_data(job), {"clear_sessions": True})
		self.assertEqual(self.request_data(earlier[0]), {})
		self.assertEqual(
			frappe.db.get_value("Site Activity", {"site": self.site.name, "job": job}, "reason"),
			"Reset all user passwords",
		)

	def test_nothing_happens_without_the_right_code(self):
		self.check_code.side_effect = frappe.ValidationError
		with (
			patch.object(Agent, "run_sql_query_in_database") as run_query,
			self.assertRaises(frappe.ValidationError),
		):
			self.site.reset_user_passwords("000000")

		self.check_code.assert_called_once_with("000000")
		run_query.assert_not_called()
		self.assertFalse(self.clear_cache_jobs())

	def test_failed_reset_says_that_nothing_changed(self):
		for response in (None, {"success": False, "data": "Lock wait timeout"}):
			with (
				self.subTest(response=response),
				patch.object(Agent, "run_sql_query_in_database", return_value=response),
				self.assertRaisesRegex(frappe.ValidationError, "nothing has changed"),
			):
				self.site.reset_user_passwords("123456")

	def test_security_actions_have_their_own_section(self):
		groups = {action["action"]: action.get("group") for action in self.site.get_actions()}

		security = {action for action, group in groups.items() if group == "Security Actions"}
		self.assertEqual(
			security,
			{
				"Reset all user passwords",
				"Require two-factor login",
				"Change database password",
				"Change encryption key",
			},
		)
