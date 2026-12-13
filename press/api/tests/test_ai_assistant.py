# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import unittest
from unittest.mock import Mock, patch

import frappe
from frappe.tests import IntegrationTestCase

from press.access.actions import SiteActions
from press.access.support_access import (
	AI_ASSISTANT_ROLE,
	has_grant,
	has_support_access,
	is_ai_assistant,
)
from press.agent import Agent
from press.api.ai_assistant import (
	MAX_ROWS,
	call_tool,
	list_documents,
	list_tools,
	read_bench_code,
	run_sql_query,
)
from press.auth import hook
from press.mcp import frappe_mcp
from press.overrides import before_request
from press.press.doctype.agent_job.test_agent_job import create_test_agent_job
from press.press.doctype.release_group.test_release_group import create_test_release_group
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.team.test_team import create_test_press_admin_team


def create_test_ai_assistant():
	team = create_test_press_admin_team()
	user = frappe.get_doc("User", team.user)
	user.remove_roles("Press User")
	user.add_roles(AI_ASSISTANT_ROLE)
	return team


def create_test_employee():
	team = create_test_press_admin_team()
	frappe.get_doc("User", team.user).add_roles("Press Employee")
	return team


@patch("frappe.sendmail", new=Mock())
@patch.object(Agent, "run_sql_query_in_database", return_value={"success": True, "data": []})
@patch.object(Agent, "read_bench_code", return_value={"output": "", "returncode": 0, "truncated": False})
class TestAIAssistant(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.site = create_test_site(team=create_test_press_admin_team().name)
		self.employee = create_test_employee()
		self.assistant = create_test_ai_assistant()

	def tearDown(self):
		if hasattr(frappe.local, "request"):
			del frappe.local.request
		frappe.set_user("Administrator")

	def grant(self, ai_assistant=1, **fields):
		"""The employee asks for the site, and its team accepts."""
		frappe.set_user(self.employee.user)
		access = self.request(ai_assistant=ai_assistant, **fields).insert()
		frappe.set_user(frappe.db.get_value("Team", self.site.team, "user"))
		with patch(
			"press.press.doctype.support_access.support_access.get_current_team", return_value=self.site.team
		):
			access.status = "Accepted"
			access.save()
		frappe.set_user("Administrator")
		return access

	def request(self, **fields):
		return frappe.get_doc(
			{
				"doctype": "Support Access",
				"requested_by": self.employee.user,
				"requested_team": self.employee.name,
				"reason": "Ticket 1234",
				"resources": [{"document_type": "Site", "document_name": self.site.name}],
				**fields,
			}
		)

	def act_as_assistant(self):
		frappe.set_user(self.assistant.user)

	def sign_in_as_assistant(self, cmd: str = "press.api.ai_assistant.list_tools"):
		"""Sign in with the assistant's own team, the way a request does."""
		self.act_as_assistant()
		headers = {"X-Press-Team": self.assistant.name}
		frappe.local.request = frappe._dict(method="POST", path=f"/api/method/{cmd}", headers=headers)
		before_request()

	def test_a_new_request_cannot_start_accepted(self, *_):
		frappe.set_user(self.employee.user)
		with self.assertRaises(frappe.ValidationError):
			self.request(ai_assistant=1, status="Accepted").insert()

	def test_the_assistant_cannot_request_access(self, *_):
		self.act_as_assistant()
		with self.assertRaises(frappe.PermissionError):
			self.request(requested_by=self.assistant.user, requested_team=self.assistant.name).insert()

	def test_the_assistant_runs_a_read_only_query_with_limits(self, _, run_sql):
		self.grant()
		self.act_as_assistant()
		run_sql_query(self.site.name, "SELECT name FROM tabUser")
		self.assertEqual(run_sql.call_args.args[1:], ("SELECT name FROM tabUser", False))
		self.assertEqual(run_sql.call_args.kwargs["max_rows"], MAX_ROWS)

	def test_a_query_that_writes_or_reads_secrets_is_refused_before_the_agent(self, _, run_sql):
		self.grant()
		self.act_as_assistant()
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
		self.grant()
		self.act_as_assistant()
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
		self.grant()
		self.act_as_assistant()
		with self.assertRaises(frappe.PermissionError):
			read_bench_code(self.site.name, "ls", ["frappe"])
		read_code.assert_not_called()

	def test_a_grant_without_the_assistant_does_not_let_it_in(self, read_code, run_sql):
		self.grant(ai_assistant=0)
		self.act_as_assistant()
		with self.assertRaises(frappe.PermissionError):
			run_sql_query(self.site.name, "SELECT 1")
		with self.assertRaises(frappe.PermissionError):
			read_bench_code(self.site.name, "ls", ["frappe"])
		run_sql.assert_not_called()
		read_code.assert_not_called()

	def test_a_grant_ends_when_the_site_moves_to_another_team(self, _, run_sql):
		self.grant()
		frappe.db.set_value("Site", self.site.name, "team", create_test_press_admin_team().name)
		self.act_as_assistant()
		with self.assertRaises(frappe.PermissionError):
			run_sql_query(self.site.name, "SELECT 1")

	def test_saving_a_grant_after_the_site_moves_keeps_the_team_that_accepted(self, _, run_sql):
		access = self.grant()
		frappe.db.set_value("Site", self.site.name, "team", create_test_press_admin_team().name)
		access.allowed_for = "6"
		access.save(ignore_permissions=True)
		self.assertNotEqual(access.target_team, frappe.db.get_value("Site", self.site.name, "team"))
		self.act_as_assistant()
		with self.assertRaises(frappe.PermissionError):
			run_sql_query(self.site.name, "SELECT 1")

	def test_a_pending_request_cannot_take_more_resources(self, *_):
		# The team must answer the sites it was shown
		access = self.request(ai_assistant=1).insert(ignore_permissions=True)
		other_site = create_test_site(team=self.site.team)
		access.append("resources", {"document_type": "Site", "document_name": other_site.name})
		with self.assertRaises(frappe.ValidationError):
			access.save(ignore_permissions=True)

	def test_an_answered_request_cannot_add_the_assistant(self, *_):
		access = self.grant(ai_assistant=0)
		access.ai_assistant = 1
		with self.assertRaises(frappe.CannotChangeConstantError):
			access.save(ignore_permissions=True)

	def test_the_grant_still_lets_the_employee_in(self, *_):
		self.grant()
		frappe.set_user(self.employee.user)
		self.assertTrue(has_support_access("Site", self.site.name))

	def test_the_assistant_gets_only_reads_from_a_grant(self, *_):
		self.grant(login_as_administrator=1)
		self.act_as_assistant()
		self.assertTrue(has_support_access("Site", self.site.name))
		self.assertFalse(has_grant("Site", self.site.name, SiteActions.LoginAsAdmin.value))

	def test_a_grant_without_the_assistant_gives_it_no_reads(self, *_):
		self.grant(ai_assistant=0)
		# Even with the employee role, which makes other grants count
		frappe.get_doc("User", self.assistant.user).add_roles("Press Employee")
		self.act_as_assistant()
		self.assertFalse(has_support_access("Site", self.site.name))

	def test_a_user_without_the_role_cannot_use_the_methods(self, _, run_sql):
		self.grant()
		frappe.set_user(self.employee.user)
		with self.assertRaises(frappe.PermissionError):
			run_sql_query(self.site.name, "SELECT 1")

	def test_a_request_for_a_bench_cannot_let_the_assistant_in(self, *_):
		bench = [{"document_type": "Bench", "document_name": self.site.bench}]
		with self.assertRaises(frappe.ValidationError):
			self.request(ai_assistant=1, resources=bench).insert(ignore_permissions=True)

	def test_administrator_is_not_the_assistant(self, *_):
		# Administrator holds every role, the AI assistant's among them
		self.assertFalse(is_ai_assistant("Administrator"))

	def test_the_old_team_cannot_accept_after_the_site_moves(self, *_):
		access = self.request(ai_assistant=1).insert(ignore_permissions=True)
		access = frappe.get_doc("Support Access", access.name)
		old_team = self.site.team
		frappe.db.set_value("Site", self.site.name, "team", create_test_press_admin_team().name)
		frappe.set_user(frappe.db.get_value("Team", old_team, "user"))
		with patch(
			"press.press.doctype.support_access.support_access.get_current_team", return_value=old_team
		):
			access.status = "Accepted"
			with self.assertRaises(frappe.ValidationError):
				access.save()

	def test_the_assistant_can_call_only_its_own_api(self, *_):
		with patch("press.auth.log"):
			self.sign_in_as_assistant("press.api.ai_assistant.call_tool")
			hook()
			self.sign_in_as_assistant("press.api.site.archive")
			with self.assertRaises(frappe.AuthenticationError):
				hook()
			# Frappe runs a `cmd` in the body before the method in the path, or the other way round
			self.sign_in_as_assistant("press.api.ai_assistant.list_tools")
			cmd = {"cmd": "press.api.site.archive"}
			with patch.dict(frappe.form_dict, cmd), self.assertRaises(frappe.AuthenticationError):
				hook()
			self.sign_in_as_assistant("press.api.site.archive")
			cmd = {"cmd": "press.api.ai_assistant.list_tools"}
			with patch.dict(frappe.form_dict, cmd), self.assertRaises(frappe.AuthenticationError):
				hook()

	def test_the_assistant_lists_the_jobs_of_a_granted_site(self, *_):
		job = create_test_agent_job(server=self.site.server)
		frappe.db.set_value("Agent Job", job.name, "site", self.site.name)
		self.grant()
		self.sign_in_as_assistant()
		rows = list_documents("Agent Job", {"site": self.site.name})
		self.assertIn(job.name, [row["name"] for row in rows])

	def test_the_assistant_lists_only_what_a_grant_covers(self, *_):
		self.grant()
		other_site = create_test_site(team=self.site.team)
		self.sign_in_as_assistant()
		for filters in ({"status": "Failure"}, {"site": other_site.name}):
			with self.subTest(filters=filters), self.assertRaises(frappe.PermissionError):
				list_documents("Agent Job", filters)

	@unittest.skipUnless(frappe_mcp, "the tools need frappe-mcp")
	def test_the_assistant_reads_a_granted_site_through_a_tool(self, *_):
		self.grant()
		self.sign_in_as_assistant()
		site = call_tool("get_document", {"doctype": "Site", "name": self.site.name})
		self.assertEqual(site["name"], self.site.name)

	@unittest.skipUnless(frappe_mcp, "the tools need frappe-mcp")
	def test_the_assistant_gets_only_dashboard_reads(self, *_):
		self.sign_in_as_assistant()
		names = {tool["name"] for tool in list_tools()}
		self.assertIn("list_documents", names)
		# The Troubleshoot assistant's SQL and ticket tools need the customer's own consent
		self.assertFalse(names & {"run_read_only_query", "draft_support_ticket"})
		with self.assertRaises(frappe.ValidationError):
			call_tool("run_read_only_query", {"query": "SELECT 1"})

	def test_the_assistant_lists_only_plain_dashboard_fields(self, *_):
		job = create_test_agent_job(server=self.site.server)
		frappe.db.set_value("Agent Job", job.name, "site", self.site.name)
		self.grant()
		self.sign_in_as_assistant()
		filters = {"site": self.site.name}
		rows = list_documents("Agent Job", filters, fields=["name", "site.name as x, request_data"])
		self.assertEqual({key for row in rows for key in row}, {"name"})
		with self.assertRaises(frappe.ValidationError):
			list_documents("Agent Job", filters, order_by="if(1, creation, name)")

	def test_a_server_grant_lists_the_server_jobs(self, *_):
		frappe.db.set_value("Server", self.site.server, "team", self.site.team)
		job = create_test_agent_job(server=self.site.server)
		self.grant(resources=[{"document_type": "Server", "document_name": self.site.server}])
		self.sign_in_as_assistant()
		rows = list_documents("Agent Job", {"server": self.site.server, "server_type": "Server"})
		self.assertIn(job.name, [row["name"] for row in rows])

	def test_the_assistant_lists_by_the_standard_fields(self, *_):
		job = create_test_agent_job(server=self.site.server)
		frappe.db.set_value("Agent Job", job.name, "site", self.site.name)
		self.grant()
		self.sign_in_as_assistant()
		# Agent Job does not list `modified` among its dashboard fields
		filters = {"site": self.site.name}
		rows = list_documents("Agent Job", filters, fields=["modified"], order_by="modified desc")
		self.assertTrue(rows and "modified" in rows[0])
