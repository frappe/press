from datetime import datetime
from unittest.mock import patch

import frappe
import pytz
from frappe.tests.utils import FrappeTestCase
from frappe.utils import get_system_timezone

from press.api import analytics
from press.api.analytics import deadlocks, slow_queries
from press.api.tests.test_troubleshoot import sign_in
from press.mcp.whitelist import whitelisted
from press.press.doctype.press_role.test_press_role import create_test_site_record
from press.press.doctype.site_plan.test_site_plan import create_test_plan
from press.press.doctype.team.test_team import create_test_team

SLOW_REPORT = "press.api.analytics.execute"
DEADLOCK_REPORT = "press.press.report.mariadb_deadlock_browser.mariadb_deadlock_browser.execute"
RAW_QUERY = "UPDATE `tabContact` SET email_id = 'jane@example.com' WHERE name = 'CONT-0001'"


def slow_row(duration: float) -> dict:
	query = "UPDATE `tabContact` SET email_id = ? WHERE name = ?"
	return {"query": query, "duration": duration, "rows_examined": 9, "rows_sent": 1, "example": RAW_QUERY}


class TestAnalyticsTools(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_team()
		self.plan = create_test_plan("Site").name
		frappe.db.set_value("Site Plan", self.plan, "monitor_access", 1)
		self.site = self.create_site(self.team.name)
		sign_in(self.team.user, self.team.name)
		frappe.flags.in_team_context = True

	def tearDown(self):
		frappe.flags.in_team_context = False
		if hasattr(frappe.local, "request"):
			del frappe.local.request
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def create_site(self, team: str) -> str:
		name = f"tools-{frappe.generate_hash(length=6)}.example.com"
		create_test_site_record(name, name.split(".")[0], team)
		frappe.db.set_value("Site", name, "plan", self.plan)
		return name

	@patch(SLOW_REPORT)
	def test_slow_queries_leave_out_the_raw_example(self, report):
		report.return_value = ([], [slow_row(1.0), slow_row(5.0), slow_row(3.0)])

		rows = slow_queries(
			name=self.site, start="2026-12-07T05:00:00Z", end="2026-12-07T06:00:00Z", max_queries=2
		)

		self.assertEqual([row["duration"] for row in rows], [5.0, 3.0])
		self.assertNotIn("jane@example.com", frappe.as_json(rows))
		self.assertTrue(report.call_args.kwargs["filters"].normalize_queries)

	@patch(SLOW_REPORT)
	def test_slow_queries_take_the_window_in_the_system_time_zone(self, report):
		report.return_value = ([], [])

		slow_queries(name=self.site, start="2026-12-07T05:00:00Z", end="2026-12-07T06:00:00Z")

		expected = (
			datetime(2026, 12, 7, 5, tzinfo=pytz.utc)
			.astimezone(pytz.timezone(get_system_timezone()))
			.replace(tzinfo=None)
		)
		self.assertEqual(report.call_args.kwargs["filters"].start_datetime, expected)

	@patch(DEADLOCK_REPORT)
	def test_deadlocks_pair_the_queries_with_their_values_replaced(self, report):
		report.return_value = (
			[],
			[
				{"timestamp": "2026-12-07 05:10:00", "table": "tabContact", "query": RAW_QUERY},
				{
					"timestamp": "",
					"table": "tabContact",
					"query": "DELETE FROM `tabContact` WHERE name = 'X'",
				},
				{},
			],
		)

		found = deadlocks(name=self.site, start="2026-12-07T05:00:00Z", end="2026-12-07T06:00:00Z")

		self.assertEqual(len(found), 1)
		self.assertEqual(found[0]["holding"]["table"], "tabContact")
		self.assertNotIn("jane@example.com", frappe.as_json(found))
		self.assertNotIn("CONT-0001", frappe.as_json(found))

	@patch(DEADLOCK_REPORT)
	@patch(SLOW_REPORT)
	def test_a_plan_without_monitor_access_is_refused_before_the_reports(self, slow, deadlock):
		frappe.db.set_value("Site Plan", self.plan, "monitor_access", 0)

		for tool in (slow_queries, deadlocks):
			with self.subTest(tool=tool.__name__), self.assertRaises(frappe.PermissionError):
				tool(name=self.site, start="2026-12-07T05:00:00Z", end="2026-12-07T06:00:00Z")
		slow.assert_not_called()
		deadlock.assert_not_called()

	@patch(DEADLOCK_REPORT)
	@patch(SLOW_REPORT)
	def test_another_teams_site_is_refused(self, slow, deadlock):
		other = self.create_site(create_test_team().name)

		for tool in (slow_queries, deadlocks):
			with self.subTest(tool=tool.__name__), self.assertRaises(frappe.PermissionError):
				tool(name=other, start="2026-12-07T05:00:00Z", end="2026-12-07T06:00:00Z")
		slow.assert_not_called()
		deadlock.assert_not_called()

	def test_the_new_tools_are_served_and_the_raw_reports_are_not(self):
		names = {fn.__name__ for fn in whitelisted if fn.__module__ == analytics.__name__}

		for served in ("get_request_count_by_ip", "daily_usage", "slow_queries", "deadlocks"):
			self.assertIn(served, names)
		for raw in ("mariadb_slow_queries", "deadlock_report", "mariadb_add_suggested_index"):
			self.assertNotIn(raw, names)
