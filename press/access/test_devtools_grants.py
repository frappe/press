# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe

from press.access.test_devtools_consent import QUERY_RESULT, REFUSED, DevToolsConsentTestCase
from press.agent import Agent
from press.api import access, client
from press.overrides import before_request
from press.press.doctype.team.test_team import create_test_press_admin_team


@patch("frappe.sendmail", new=Mock())
@patch.object(Agent, "run_sql_query_in_database", new=Mock(return_value=QUERY_RESULT))
class TestDevToolsGrants(DevToolsConsentTestCase):
	"""An employee uses a grant from their own team, without switching into the customer team."""

	def act_as_employee_in_own_team(self):
		frappe.set_user(str(self.employee.user))
		before_request()

	def picker(self, doctype: str = "Site") -> dict:
		return {row.value: row for row in access.search_dev_tools_link(doctype)}

	def run_query_from_dashboard(self):
		args = {"query": "select 1", "commit": False}
		# The HTTP method check needs a request, which a test does not have
		with patch("frappe.handler.is_valid_http_method"):
			client.run_doc_method("Site", self.site, "run_sql_query_in_database", args)

	def playground_history(self, **filters) -> list:
		filters["skip_team_filter_for_system_user_and_support_agent"] = True
		return client.get_list("SQL Playground Log", fields=["query"], filters=filters)

	def test_employee_site_picker_lists_site_of_another_team_that_granted_access(self, *_):
		frappe.db.set_value("Team", self.team, "team_title", "Acme")
		self.grant()
		self.act_as_employee_in_own_team()
		row = self.picker()[self.site]
		self.assertFalse(row.locked)
		self.assertEqual(row.label, f"{self.site} (Acme)")

	def test_employee_site_picker_lists_site_granted_with_any_permission(self, *_):
		self.grant(login_as_administrator=1)
		self.act_as_employee_in_own_team()
		self.assertFalse(self.picker()[self.site].locked)

	def test_employee_bench_picker_lists_benches_of_release_group_that_granted_access(self, *_):
		self.grant("Release Group", self.group)
		self.act_as_employee_in_own_team()
		self.assertFalse(self.picker("Bench")[str(self.bench.name)].locked)

	def test_customer_site_picker_never_lists_sites_that_other_teams_granted(self, *_):
		self.grant()
		frappe.set_user(str(create_test_press_admin_team().user))
		before_request()
		self.assertNotIn(self.site, self.picker())

	def test_employee_runs_sql_playground_query_on_granted_site_from_own_team(self, *_):
		self.grant()
		self.act_as_employee_in_own_team()
		self.run_query_from_dashboard()
		self.assertFalse(access.dev_tools_lock("Site", self.site)["locked"])

	def test_employee_cannot_run_query_from_own_team_without_grant(self, *_):
		self.act_as_employee_in_own_team()
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			self.run_query_from_dashboard()

	def test_employee_reads_sql_playground_history_of_granted_site_from_own_team(self, *_):
		frappe.get_doc({"doctype": "SQL Playground Log", "site": self.site, "team": self.team}).insert(
			ignore_permissions=True
		)
		self.grant()
		self.act_as_employee_in_own_team()
		self.assertEqual(len(self.playground_history(site=self.site)), 1)

	def test_employee_in_own_team_cannot_read_sql_playground_history_without_grant(self, *_):
		self.act_as_employee_in_own_team()
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			self.playground_history(site=self.site)

	def test_employee_must_name_the_site_to_list_history_across_teams(self, *_):
		self.act_as_employee_in_own_team()
		with self.assertRaisesRegex(frappe.ValidationError, "Select a site"):
			self.playground_history()

	def test_employee_site_picker_leaves_out_site_whose_grant_expired_or_is_pending(self, *_):
		self.grant()
		frappe.db.set_value("Support Access", {"status": "Accepted"}, "access_allowed_till", "2000-01-01")
		self.act_as_employee_in_own_team()
		self.assertNotIn(self.site, self.picker())
		frappe.db.set_value("Support Access", {"status": "Accepted"}, "status", "Pending")
		self.assertNotIn(self.site, self.picker())

	def test_employee_bench_picker_lists_benches_of_release_group_granted_with_any_permission(self, *_):
		self.grant("Release Group", self.group, bench_ssh=1)
		self.act_as_employee_in_own_team()
		self.assertFalse(self.picker("Bench")[str(self.bench.name)].locked)

	def test_employee_cannot_widen_sql_playground_history_with_an_operator_site_filter(self, *_):
		self.act_as_employee_in_own_team()
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			self.playground_history(site=["like", "%"])

	def test_customer_skip_team_flag_does_not_open_history_of_another_team(self, *_):
		frappe.set_user(str(create_test_press_admin_team().user))
		before_request()
		with self.assertRaises(frappe.PermissionError):
			self.playground_history(site=self.site)
