# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
from frappe.tests import IntegrationTestCase

from press.access.support_access import AI_ASSISTANT_ROLE, has_support_access
from press.agent import Agent
from press.api.ai_assistant import MAX_ROWS, read_bench_code, run_sql_query
from press.press.doctype.release_group.test_release_group import create_test_release_group
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.team.test_team import create_test_press_admin_team


def create_test_ai_assistant():
	team = create_test_press_admin_team()
	user = frappe.get_doc("User", team.user)
	user.remove_roles("Press User")
	user.add_roles(AI_ASSISTANT_ROLE)
	return team


@patch("frappe.sendmail", new=Mock())
@patch.object(Agent, "run_sql_query_in_database", return_value={"success": True, "data": []})
@patch.object(Agent, "read_bench_code", return_value={"output": "", "returncode": 0, "truncated": False})
class TestAIAssistant(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.site = create_test_site(team=create_test_press_admin_team().name)
		self.assistant = create_test_ai_assistant()

	def tearDown(self):
		frappe.set_user("Administrator")

	def request_access(self, requester, **fields):
		return frappe.get_doc(
			{
				"doctype": "Support Access",
				"requested_by": requester.user,
				"requested_team": requester.name,
				"reason": "Ticket 1234",
				"resources": [{"document_type": "Site", "document_name": self.site.name}],
				**fields,
			}
		).insert(ignore_permissions=True)

	def grant(self, requester):
		access = self.request_access(requester)
		allowed_till = frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=1)
		frappe.db.set_value(
			"Support Access", access.name, {"status": "Accepted", "access_allowed_till": allowed_till}
		)
		return access

	def test_the_assistant_requests_access_with_its_own_role(self, *_):
		frappe.set_user(self.assistant.user)
		access = frappe.get_doc(
			{
				"doctype": "Support Access",
				"requested_team": self.assistant.name,
				"reason": "Ticket 1234",
				"resources": [{"document_type": "Site", "document_name": self.site.name}],
			}
		).insert()
		self.assertTrue(access.ai_assistant)
		self.assertEqual(access.status, "Pending")

	def test_a_new_request_cannot_start_accepted(self, *_):
		frappe.set_user(self.assistant.user)
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc(
				{
					"doctype": "Support Access",
					"requested_team": self.assistant.name,
					"status": "Accepted",
					"resources": [{"document_type": "Site", "document_name": self.site.name}],
				}
			).insert()

	def test_a_request_from_administrator_is_not_marked(self, *_):
		access = frappe.get_doc(
			{
				"doctype": "Support Access",
				"requested_by": "Administrator",
				"requested_team": self.assistant.name,
				"reason": "Ticket 1234",
				"resources": [{"document_type": "Site", "document_name": self.site.name}],
			}
		).insert(ignore_permissions=True)
		self.assertFalse(access.ai_assistant)

	def test_the_assistant_cannot_ask_for_extra_permissions(self, *_):
		with self.assertRaises(frappe.ValidationError):
			self.request_access(self.assistant, login_as_administrator=1)

	def test_the_assistant_can_ask_for_sites_only(self, *_):
		with self.assertRaises(frappe.ValidationError):
			self.request_access(
				self.assistant,
				resources=[{"document_type": "Release Group", "document_name": self.site.group}],
			)

	def test_the_assistant_runs_a_read_only_query_with_limits(self, _, run_sql):
		self.grant(self.assistant)
		frappe.set_user(self.assistant.user)
		run_sql_query(self.site.name, "SELECT name FROM tabUser")
		self.assertEqual(run_sql.call_args.args[1:], ("SELECT name FROM tabUser", False))
		self.assertEqual(run_sql.call_args.kwargs["max_rows"], MAX_ROWS)

	def test_a_query_that_writes_is_refused_before_the_agent(self, _, run_sql):
		self.grant(self.assistant)
		frappe.set_user(self.assistant.user)
		for query in (
			"DELETE FROM tabUser",
			"SELECT * FROM __Auth",
			"SELECT sid FROM tabSessions",
			"SELECT client_secret FROM `tabOAuth Client`",
			"SELECT 1; SELECT 2",
		):
			with self.subTest(query=query), self.assertRaises(frappe.PermissionError):
				run_sql_query(self.site.name, query)
		run_sql.assert_not_called()

	def test_the_assistant_reads_the_code_of_the_site_bench(self, read_code, _):
		frappe.db.set_value("Release Group", self.site.group, "team", self.site.team)
		self.grant(self.assistant)
		frappe.set_user(self.assistant.user)
		read_bench_code(self.site.name, "grep", ["-rn", "-e", "def validate", "frappe"])
		self.assertEqual(read_code.call_args.args[0], self.site.bench)

	def test_the_assistant_cannot_read_a_bench_of_another_team(self, read_code, _):
		bench_group = frappe.get_doc("Release Group", self.site.group)
		apps = [frappe.get_doc("App", row.app) for row in bench_group.apps]
		# The site's own record points at a shared group, but its bench is another team's
		frappe.db.set_value(
			"Site", self.site.name, "group", create_test_release_group(apps, public=True).name
		)
		frappe.db.set_value(
			"Release Group", bench_group.name, {"team": create_test_press_admin_team().name, "public": 0}
		)
		self.grant(self.assistant)
		frappe.set_user(self.assistant.user)
		with self.assertRaises(frappe.PermissionError):
			read_bench_code(self.site.name, "ls", ["frappe"])
		read_code.assert_not_called()

	def test_the_assistant_without_a_grant_is_refused(self, read_code, run_sql):
		frappe.set_user(self.assistant.user)
		with self.assertRaises(frappe.PermissionError):
			run_sql_query(self.site.name, "SELECT 1")
		with self.assertRaises(frappe.PermissionError):
			read_bench_code(self.site.name, "ls", ["frappe"])
		run_sql.assert_not_called()
		read_code.assert_not_called()

	def test_a_grant_ends_when_the_site_moves_to_another_team(self, _, run_sql):
		self.grant(self.assistant)
		frappe.db.set_value("Site", self.site.name, "team", create_test_press_admin_team().name)
		frappe.set_user(self.assistant.user)
		with self.assertRaises(frappe.PermissionError):
			run_sql_query(self.site.name, "SELECT 1")

	def test_saving_a_grant_after_the_site_moves_keeps_the_team_that_accepted(self, _, run_sql):
		access = self.grant(self.assistant)
		frappe.db.set_value("Site", self.site.name, "team", create_test_press_admin_team().name)
		access = frappe.get_doc("Support Access", access.name)
		access.allowed_for = "6"
		access.save(ignore_permissions=True)
		self.assertNotEqual(access.target_team, self.site_team())
		frappe.set_user(self.assistant.user)
		with self.assertRaises(frappe.PermissionError):
			run_sql_query(self.site.name, "SELECT 1")

	def test_an_answered_request_cannot_take_more_resources(self, *_):
		access = frappe.get_doc("Support Access", self.grant(self.assistant).name)
		other_site = create_test_site(team=self.site.team)
		access.append("resources", {"document_type": "Site", "document_name": other_site.name})
		with self.assertRaises(frappe.ValidationError):
			access.save(ignore_permissions=True)

	def test_an_answered_grant_cannot_change_whom_it_is_for(self, *_):
		access = frappe.get_doc("Support Access", self.grant(self.assistant).name)
		access.ai_assistant = 0
		with self.assertRaises(frappe.CannotChangeConstantError):
			access.save(ignore_permissions=True)

	def site_team(self):
		return frappe.db.get_value("Site", self.site.name, "team")

	def test_a_grant_to_another_assistant_user_does_not_count(self, _, run_sql):
		self.grant(create_test_ai_assistant())
		frappe.set_user(self.assistant.user)
		with self.assertRaises(frappe.PermissionError):
			run_sql_query(self.site.name, "SELECT 1")

	def test_the_assistant_grant_does_not_open_the_site_to_employees(self, *_):
		self.grant(self.assistant)
		employee = create_test_press_admin_team()
		frappe.get_doc("User", employee.user).add_roles("Press Employee")
		frappe.set_user(employee.user)
		self.assertFalse(has_support_access("Site", self.site.name))

	def test_the_assistant_gets_no_other_access_from_a_grant(self, *_):
		self.grant(self.assistant)
		# Even with the employee role, which would make the grant count everywhere
		frappe.get_doc("User", self.assistant.user).add_roles("Press Employee")
		frappe.set_user(self.assistant.user)
		self.assertFalse(has_support_access("Site", self.site.name))

	def test_a_user_without_the_role_cannot_use_the_methods(self, _, run_sql):
		employee = create_test_press_admin_team()
		frappe.get_doc("User", employee.user).add_roles("Press Employee")
		self.grant(employee)
		frappe.set_user(employee.user)
		with self.assertRaises(frappe.PermissionError):
			run_sql_query(self.site.name, "SELECT 1")
