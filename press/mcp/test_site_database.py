# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.access.test_employee_consent import create_test_employee
from press.api.tests.test_troubleshoot import enable_troubleshoot, sign_in
from press.mcp.site_database import (
	MAX_ROWS,
	MAX_STATEMENT_TIME_SECONDS,
	read_only_statement,
	run_read_only_query,
)
from press.press.doctype.press_role.test_press_role import create_test_site_record
from press.press.doctype.site_plan.test_site_plan import create_test_plan
from press.press.doctype.team.test_team import create_test_team

AGENT = "press.mcp.site_database.Agent"


class TestReadOnlyStatement(FrappeTestCase):
	def test_one_read_is_sent_without_comments(self):
		for query, sent in (
			("SELECT name FROM tabUser LIMIT 5;", "SELECT name FROM tabUser LIMIT 5"),
			("-- why\nSHOW TABLES", "SHOW TABLES"),
			("  /* why */ select 1", "select 1"),
			("DESCRIBE tabUser", "DESCRIBE tabUser"),
			("EXPLAIN SELECT 1", "EXPLAIN SELECT 1"),
			("WITH x AS (SELECT 1) SELECT * FROM x", "WITH x AS (SELECT 1) SELECT * FROM x"),
		):
			with self.subTest(query=query):
				self.assertEqual(read_only_statement(query), sent)

	def test_anything_but_one_read_is_refused(self):
		for query in (
			"",
			"SELECT 1; DROP TABLE tabUser",
			"UPDATE tabUser SET enabled = 0",
			"/* hidden */ DELETE FROM tabUser",
			"/*!DROP TABLE tabUser */",
			"WITH x AS (SELECT 1) DELETE FROM tabUser",
			"COMMIT",
			"SET SESSION TRANSACTION READ WRITE",
			"SELECT * FROM tabUser INTO OUTFILE '/tmp/users'",
		):
			with self.subTest(query=query), self.assertRaises(frappe.ValidationError):
				read_only_statement(query)


class TestRunReadOnlyQuery(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_team()
		enable_troubleshoot(self.team.name)
		self.site = f"db-{frappe.generate_hash(length=6)}.example.com"
		create_test_site_record(self.site, self.site.split(".")[0], self.team.name)
		plan = create_test_plan("Site")
		frappe.db.set_value("Site", self.site, "plan", plan.name)
		self.conversation = frappe.get_doc(
			{
				"doctype": "Troubleshoot Conversation",
				"team": self.team.name,
				"user": self.team.user,
				"provider": "OpenAI",
				"resource_type": "Site",
				"resource": self.site,
				"allow_database_queries": 1,
			}
		).insert(ignore_permissions=True)
		sign_in(self.team.user, self.team.name)
		frappe.flags.in_team_context = True
		frappe.flags.troubleshoot_conversation = self.conversation.name

	def tearDown(self):
		frappe.flags.in_team_context = False
		frappe.flags.troubleshoot_conversation = None
		if hasattr(frappe.local, "request"):
			del frappe.local.request
		frappe.set_user("Administrator")
		frappe.db.rollback()

	@patch(AGENT)
	def test_an_allowed_query_runs_read_only_and_is_logged(self, agent):
		agent.return_value.run_sql_query_in_database.return_value = {"success": True, "data": []}

		self.assertEqual(
			run_read_only_query(self.site, "SELECT name FROM tabUser"), {"success": True, "data": []}
		)

		_, query, commit = agent.return_value.run_sql_query_in_database.call_args.args
		self.assertEqual((query, commit), ("SELECT name FROM tabUser", False))
		self.assertEqual(
			agent.return_value.run_sql_query_in_database.call_args.kwargs,
			{"max_rows": MAX_ROWS, "max_statement_time": MAX_STATEMENT_TIME_SECONDS},
		)
		log = frappe.get_last_doc("SQL Playground Log", filters={"site": self.site})
		self.assertEqual(
			(log.source, log.committed, log.query), ("Troubleshoot", 0, "SELECT name FROM tabUser")
		)

	@patch(AGENT)
	def test_queries_need_the_users_leave_in_this_conversation(self, agent):
		frappe.db.set_value("Troubleshoot Conversation", self.conversation.name, "allow_database_queries", 0)
		with self.assertRaisesRegex(frappe.PermissionError, "hasn't allowed database queries"):
			run_read_only_query(self.site, "SELECT 1")

		frappe.flags.troubleshoot_conversation = None
		with self.assertRaisesRegex(frappe.PermissionError, "only in a Troubleshoot conversation"):
			run_read_only_query(self.site, "SELECT 1")
		agent.assert_not_called()

	@patch(AGENT)
	def test_queries_on_another_site_need_the_users_grant(self, agent):
		agent.return_value.run_sql_query_in_database.return_value = {"success": True, "data": []}
		other = f"other-{frappe.generate_hash(length=6)}.example.com"
		create_test_site_record(other, other.split(".")[0], self.team.name)

		with self.assertRaisesRegex(
			frappe.PermissionError, f"hasn't allowed database queries on {other} in this chat"
		):
			run_read_only_query(other, "SELECT 1")
		agent.assert_not_called()

		self.conversation.reload()
		self.conversation.append(
			"access_grants", {"resource_type": "Site", "resource": other, "database": 1, "bench": 0}
		)
		self.conversation.save(ignore_permissions=True)
		self.assertEqual(run_read_only_query(other, "SELECT 1"), {"success": True, "data": []})

	@patch(AGENT)
	def test_queries_run_on_a_plan_without_database_access_as_sql_playground_does(self, agent):
		agent.return_value.run_sql_query_in_database.return_value = {"success": True, "data": []}
		plan = frappe.db.get_value("Site", self.site, "plan")
		frappe.db.set_value("Site Plan", plan, "database_access", 0)

<<<<<<< HEAD
		with self.assertRaisesRegex(frappe.ValidationError, "need a plan with Database Access"):
			run_read_only_query(self.site, "SELECT 1")
		agent.assert_not_called()

	@patch("frappe.sendmail", new=Mock())
	@patch(AGENT)
	def test_employee_in_team_context_needs_consent_of_the_team(self, agent):
		agent.return_value.run_sql_query_in_database.return_value = {"success": True, "data": []}
		employee = create_test_employee()
		frappe.set_user("Administrator")
		frappe.db.set_value("Troubleshoot Conversation", self.conversation.name, "user", employee.user)
		frappe.set_user(str(employee.user))
		# As the reply job of an employee's conversation runs it
		frappe.local._current_team = frappe.get_doc("Team", self.team.name)
		frappe.flags.in_team_context = True

		with self.assertRaisesRegex(frappe.PermissionError, "Request Support Access from the team"):
			run_read_only_query(self.site, "SELECT 1")
		agent.assert_not_called()

		access = frappe.get_doc(
			{
				"doctype": "Support Access",
				"requested_by": employee.user,
				"requested_team": employee.name,
				"reason": "Debugging",
				"resources": [{"document_type": "Site", "document_name": self.site}],
			}
		).insert(ignore_permissions=True)
		access.db_set(
			{
				"status": "Accepted",
				"access_allowed_till": frappe.utils.add_to_date(None, hours=1),
			}
		)
=======
>>>>>>> e1c8fb1 (fix(troubleshoot): Let database queries run whatever the site's plan)
		self.assertEqual(run_read_only_query(self.site, "SELECT 1"), {"success": True, "data": []})

	@patch("frappe.sendmail", new=Mock())
	@patch(AGENT)
	def test_employee_in_team_context_needs_consent_of_the_team(self, agent):
		agent.return_value.run_sql_query_in_database.return_value = {"success": True, "data": []}
		employee = create_test_employee()
		frappe.set_user("Administrator")
		frappe.db.set_value("Troubleshoot Conversation", self.conversation.name, "user", employee.user)
		frappe.set_user(str(employee.user))
		# As the reply job of an employee's conversation runs it
		frappe.local._current_team = frappe.get_doc("Team", self.team.name)
		frappe.flags.in_team_context = True

		with self.assertRaisesRegex(frappe.PermissionError, "Request Support Access from the team"):
			run_read_only_query(self.site, "SELECT 1")
		agent.assert_not_called()

		access = frappe.get_doc(
			{
				"doctype": "Support Access",
				"requested_by": employee.user,
				"requested_team": employee.name,
				"reason": "Debugging",
				"resources": [{"document_type": "Site", "document_name": self.site}],
			}
		).insert(ignore_permissions=True)
		access.db_set(
			{
				"status": "Accepted",
				"access_allowed_till": frappe.utils.add_to_date(None, hours=1),
			}
		)
		self.assertEqual(run_read_only_query(self.site, "SELECT 1"), {"success": True, "data": []})
