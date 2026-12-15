# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, PropertyMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, cstr, now_datetime

from press.access import dashboard_access_rules
from press.access.test_employee_consent import create_test_employee
from press.agent import Agent
from press.api import access, analytics, bench, client, log_browser
from press.api import server as server_api
from press.api import site as site_api
from press.overrides import before_request
from press.press.doctype.bench.bench import Bench
from press.press.doctype.database_server.test_database_server import create_test_database_server
from press.press.doctype.server.test_server import create_test_server
from press.press.doctype.site.site import Site
from press.press.doctype.site.test_site import create_test_bench, create_test_site
from press.press.doctype.sql_playground_log.sql_playground_log import SQLPlaygroundLog
from press.press.doctype.team.test_team import create_test_press_admin_team

QUERY_RESULT = {"success": True, "data": []}
REFUSED = "Request Support Access from the team"


class DevToolsConsentTestCase(FrappeTestCase):
	"""A customer team with a bench and a site, and an employee from another team."""

	def setUp(self):
		super().setUp()
		customer = create_test_press_admin_team()
		self.team = str(customer.name)
		self.bench = create_test_bench(str(customer.user))
		self.group = str(self.bench.group)
		self.site = str(create_test_site(bench=self.bench.name, team=self.team).name)
		self.employee = create_test_employee()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local._current_team = None
		frappe.db.rollback()

	def act_as_employee_in_site_team(self):
		frappe.set_user(str(self.employee.user))
		switched = patch("press.utils.get_current_team", side_effect=self.site_team)
		switched.start()
		self.addCleanup(switched.stop)

	def site_team(self, get_doc: bool = False):
		return frappe.get_doc("Team", self.team) if get_doc else self.team

	def grant(self, document_type: str = "Site", document_name: str | None = None, **permissions):
		access = frappe.get_doc(
			{
				"doctype": "Support Access",
				"requested_by": self.employee.user,
				"requested_team": self.employee.name,
				"reason": "Debugging",
				"resources": [{"document_type": document_type, "document_name": document_name or self.site}],
			}
		).insert(ignore_permissions=True)
		allowed_till = add_to_date(now_datetime(), hours=1)
		access.db_set({"status": "Accepted", "access_allowed_till": allowed_till, **permissions})


@patch("frappe.sendmail", new=Mock())
@patch.object(Agent, "run_sql_query_in_database", new=Mock(return_value=QUERY_RESULT))
@patch.object(Site, "server_logs", new_callable=PropertyMock, return_value=["frappe.log"])
@patch.object(Bench, "server_logs", new_callable=PropertyMock, return_value=["bench.log"])
@patch.object(Site, "get_server_log", new=Mock(return_value={"frappe.log": ""}))
class TestDevToolsConsent(DevToolsConsentTestCase):
	"""The dev tools of a site need an accepted Support Access of its team."""

	def run_query(self) -> dict:
		return Site("Site", self.site).run_sql_query_in_database("select 1", commit=False)

	def test_employee_switched_into_site_team_cannot_run_sql_playground_query_without_consent(self, *_):
		self.act_as_employee_in_site_team()
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			self.run_query()
		self.assertFalse(frappe.db.exists("SQL Playground Log", {"site": self.site}))

	def test_employee_with_grant_runs_sql_playground_query(self, *_):
		self.grant()
		self.act_as_employee_in_site_team()
		self.assertEqual(self.run_query(), QUERY_RESULT)

	def test_employee_grant_with_any_permission_opens_sql_playground(self, *_):
		self.grant(login_as_administrator=1)
		self.act_as_employee_in_site_team()
		self.assertEqual(self.run_query(), QUERY_RESULT)

	def test_employee_who_is_member_of_site_team_runs_sql_playground_query_without_grant(self, *_):
		team = frappe.get_doc("Team", self.team)
		team.append("team_members", {"user": self.employee.user})
		team.save()
		self.act_as_employee_in_site_team()
		self.assertEqual(self.run_query(), QUERY_RESULT)

	def test_system_manager_runs_sql_playground_query_on_any_site_without_grant(self, *_):
		self.employee = create_test_employee("System Manager")
		self.act_as_employee_in_site_team()
		self.assertEqual(self.run_query(), QUERY_RESULT)

	def test_team_owner_runs_sql_playground_query_without_grant(self, *_):
		frappe.set_user(cstr(frappe.db.get_value("Team", self.team, "user")))
		self.assertEqual(self.run_query(), QUERY_RESULT)

	def test_employee_cannot_read_database_processes_in_database_analyzer_without_consent(self, *_):
		self.act_as_employee_in_site_team()
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			Site("Site", self.site).fetch_database_processes()

	def test_employee_cannot_search_binlogs_without_consent(self, *_):
		self.act_as_employee_in_site_team()
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			Site("Site", self.site).search_binlogs(start=0, end=60)

	def test_employee_cannot_add_suggested_index_from_performance_report_without_consent(self, *_):
		self.act_as_employee_in_site_team()
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			analytics.mariadb_add_suggested_index(name=self.site, table="tabUser", column="email")

	def test_employee_cannot_read_raw_slow_queries_in_site_analytics_without_consent(self, *_):
		self.act_as_employee_in_site_team()
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			analytics.get_slow_logs_by_query(
				name=self.site, agg_type="count", timezone="UTC", start="2026-01-01", end="2026-01-02"
			)

	def list_sql_playground_history(self):
		query = frappe.qb.from_("SQL Playground Log").select("name")
		return SQLPlaygroundLog.get_list_query(query, filters={"site": self.site})

	def test_employee_cannot_list_sql_playground_history_without_consent(self, *_):
		self.act_as_employee_in_site_team()
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			self.list_sql_playground_history()

	def test_employee_with_grant_and_team_owner_list_sql_playground_history(self, *_):
		self.grant()
		self.act_as_employee_in_site_team()
		self.assertIsNotNone(self.list_sql_playground_history())
		frappe.set_user(cstr(frappe.db.get_value("Team", self.team, "user")))
		self.assertIsNotNone(self.list_sql_playground_history())

	def test_employee_cannot_list_or_read_site_logs_without_consent(self, *_):
		self.act_as_employee_in_site_team()
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			site_api.logs(name=self.site)
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			log_browser.get_raw_log(log_browser.LOG_TYPE.SITE, self.site, "frappe.log")

	def test_employee_with_grant_lists_and_reads_site_logs(self, *_):
		self.grant()
		self.act_as_employee_in_site_team()
		self.assertEqual(site_api.logs(name=self.site), ["frappe.log"])
		self.assertEqual(
			log_browser.get_raw_log(log_browser.LOG_TYPE.SITE, self.site, "frappe.log"),
			{"frappe.log": ""},
		)

	def test_employee_in_troubleshoot_team_context_cannot_run_sql_playground_query_without_consent(self, *_):
		self.act_as_employee_in_site_team()
		frappe.flags.in_team_context = True
		self.addCleanup(setattr, frappe.flags, "in_team_context", False)
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			self.run_query()
		self.grant()
		self.assertEqual(self.run_query(), QUERY_RESULT)

	def test_employee_cannot_list_or_read_logs_with_log_browser_tools_without_consent(self, *_):
		self.act_as_employee_in_site_team()
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			log_browser.list_logs("site", self.site)
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			log_browser.read_log("site", self.site, "frappe.log")
		self.grant()
		self.assertEqual(log_browser.list_logs("site", self.site), ["frappe.log"])

	def test_employee_cannot_see_or_prune_site_logs_without_consent(self, *_):
		self.act_as_employee_in_site_team()
		site = Site("Site", self.site)
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			site.get_prunable_logs()
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			site.prune_logs(["Error Log"], older_than_days=30)

	def test_grant_opens_sql_playground_to_every_employee_as_other_grants_do(self, *_):
		self.grant()
		self.employee = create_test_employee()
		self.act_as_employee_in_site_team()
		self.assertEqual(self.run_query(), QUERY_RESULT)

	def test_employee_cannot_read_one_sql_playground_log_without_consent(self, *_):
		log = frappe.get_doc(
			{"doctype": "SQL Playground Log", "site": self.site, "team": self.team, "query": "select 1"}
		).insert(ignore_permissions=True)
		self.act_as_employee_in_site_team()
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			client.get("SQL Playground Log", log.name)
		self.grant()
		self.assertEqual(client.get("SQL Playground Log", log.name).query, "select 1")

	def slow_queries_of_server(self, name: str):
		with patch.object(server_api, "slow_logs_by_query", return_value=[]):
			return server_api.get_slow_logs_by_query(name, "count", "UTC", "2026-01-01", "2026-01-02")

	def test_employee_cannot_read_slow_queries_of_server_without_grant_on_it(self, *_):
		database_server = create_test_database_server()
		database_server.db_set("team", self.team)
		server = str(create_test_server(database_server=database_server.name, team=self.team).name)
		self.act_as_employee_in_site_team()
		for name in (server, database_server.name):
			with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
				self.slow_queries_of_server(name)
		self.grant("Server", server)
		for name in (server, database_server.name):
			self.assertEqual(self.slow_queries_of_server(name), [])

	def test_employee_cannot_list_bench_logs_without_grant_on_release_group(self, *_):
		self.act_as_employee_in_site_team()
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			bench.logs(name=self.group, bench=self.bench.name)

	def test_employee_with_grant_on_release_group_lists_bench_logs(self, *_):
		self.grant("Release Group", self.group)
		self.act_as_employee_in_site_team()
		self.assertEqual(bench.logs(name=self.group, bench=self.bench.name), ["bench.log"])

	def test_employee_dashboard_hides_dev_tools_without_consent_and_shows_them_with_it(self, *_):
		self.act_as_employee_in_site_team()
		data = frappe._dict(doctype="Site", name=self.site, team=self.team)
		self.assertFalse((dashboard_access_rules(data).actions_access or {})["Dev Tools"])
		self.grant()
		self.assertTrue((dashboard_access_rules(data).actions_access or {})["Dev Tools"])

	def search_sites_as_employee_in_site_team(self) -> dict:
		"""The site picker of the dev tools pages, in a request the employee made from the customer team."""
		self.act_as_employee_in_site_team()
		before_request()
		return {row.value: row.locked for row in access.search_dev_tools_link("Site")}

	def test_employee_site_picker_locks_site_of_team_without_grant(self, *_):
		self.assertTrue(self.search_sites_as_employee_in_site_team()[self.site])

	def test_employee_site_picker_unlocks_site_once_team_grants_access(self, *_):
		self.grant()
		self.assertFalse(self.search_sites_as_employee_in_site_team()[self.site])

	def test_team_owner_site_picker_shows_no_lock(self, *_):
		frappe.set_user(cstr(frappe.db.get_value("Team", self.team, "user")))
		before_request()
		rows = access.search_dev_tools_link("Site")
		self.assertEqual({row.value: row.locked for row in rows}, {self.site: False})

	def test_employee_requests_access_for_bench_logs_on_its_release_group(self, *_):
		self.act_as_employee_in_site_team()
		lock = access.dev_tools_lock("Bench", str(self.bench.name))
		self.assertEqual(lock, {"locked": True, "doctype": "Release Group", "docname": self.group})

	def test_customer_cannot_check_dev_tools_lock_of_site_of_another_team(self, *_):
		frappe.set_user(str(create_test_press_admin_team().user))
		before_request()
		with self.assertRaises(frappe.PermissionError):
			access.dev_tools_lock("Site", self.site)

	def test_employee_bench_logs_unlock_once_team_grants_access_on_its_release_group(self, *_):
		self.grant("Release Group", self.group)
		self.act_as_employee_in_site_team()
		self.assertFalse(access.dev_tools_lock("Bench", str(self.bench.name))["locked"])

	def test_dev_tools_lock_refuses_doctypes_the_dev_tools_do_not_open(self, *_):
		with self.assertRaisesRegex(frappe.ValidationError, "do not open Team documents"):
			access.dev_tools_lock("Team", self.team)
		with self.assertRaisesRegex(frappe.ValidationError, "do not open App documents"):
			access.search_dev_tools_link("App")
