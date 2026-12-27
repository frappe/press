# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from __future__ import annotations

from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.agent import Agent
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.site.test_site import create_test_site

TURNED_ON = {"success": True, "data": [{}, {}, {}, {}]}


def state(already_on: int = 0, sends_email: int = 1) -> dict:
	return {"success": True, "data": [{"output": {"data": [[already_on, sends_email]]}}]}


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestTwoFactorLogin(FrappeTestCase):
	def setUp(self):
		self.site = create_test_site("twofactorlogin")

	def tearDown(self):
		frappe.db.rollback()

	def turn_on(self, *responses, **kwargs) -> list:
		"""The queries that ran, as (query, commit)."""
		with patch.object(Agent, "run_sql_query_in_database", side_effect=responses) as run_query:
			self.run_query = run_query
			self.site.require_two_factor_login(**kwargs)
		return [call.args[1:3] for call in run_query.call_args_list]

	def test_asks_only_system_managers_by_default(self):
		(_state, state_commit), (query, commit) = self.turn_on(state(), TURNED_ON)

		self.assertFalse(state_commit)
		self.assertTrue(commit)
		self.assertIn("('System Settings', 'enable_two_factor_auth', '1')", query)
		self.assertIn("('System Settings', 'two_factor_method', 'OTP App')", query)
		self.assertIn("IF(name = 'System Manager', 1, 0)", query)
		self.assertIn("'_otpsecret'", query)

	def test_can_ask_everyone(self):
		_state, (query, _commit) = self.turn_on(state(), TURNED_ON, everyone=True)

		self.assertIn("IF(name = 'System Manager', 1, 1)", query)

	def test_clears_the_cache_and_logs_who_needs_a_code(self):
		self.turn_on(state(), TURNED_ON)

		job = frappe.db.get_value("Agent Job", {"site": self.site.name, "job_type": "Clear Cache"})
		self.assertEqual(
			frappe.db.get_value("Site Activity", {"site": self.site.name, "job": job}, "reason"),
			"Require two-factor login for System Managers",
		)

	def test_changes_nothing_when_people_could_be_locked_out_or_it_is_on(self):
		cases = (
			(state(sends_email=0), "hasn't sent any email"),
			(state(already_on=1), "already on"),
			(None, "couldn't read"),
		)
		for response, message in cases:
			with self.subTest(message=message):
				with self.assertRaisesRegex(frappe.ValidationError, message):
					self.turn_on(response)
				self.run_query.assert_called_once()

	def test_failed_change_says_that_nothing_changed(self):
		with self.assertRaisesRegex(frappe.ValidationError, "nothing has changed"):
			self.turn_on(state(), {"success": False, "data": "Lock wait timeout"})
