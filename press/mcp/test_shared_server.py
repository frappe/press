# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import datetime
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.api.tests.test_troubleshoot import sign_in
from press.mcp.shared_server import shared_server_analytics
from press.press.doctype.team.test_team import create_test_press_admin_team

METRICS = "press.mcp.shared_server.server_metrics"
WINDOW = ("Asia/Kolkata", "2026-12-07T05:00:00Z", "2026-12-07T11:00:00Z")


def create_database_server_record(team: str, public: int) -> str:
	"""Insert a bare Database Server row without running any hooks. For use in tests only."""
	name = f"m{frappe.generate_hash(length=6)}.example.com"
	DatabaseServer = frappe.qb.DocType("Database Server")
	frappe.qb.into(DatabaseServer).columns("name", "team", "status", "public").insert(
		name, team, "Active", public
	).run()
	return name


def create_server_record(team: str, public: int, database_server: str | None) -> str:
	"""Insert a bare Server row without running any hooks. For use in tests only."""
	name = f"f{frappe.generate_hash(length=6)}.example.com"
	Server = frappe.qb.DocType("Server")
	frappe.qb.into(Server).columns("name", "team", "status", "public", "database_server").insert(
		name, team, "Active", public, database_server
	).run()
	return name


def create_site_record(team: str, server: str) -> str:
	"""Insert a bare Site row without running any hooks. For use in tests only."""
	name = f"site-{frappe.generate_hash(length=6)}.example.com"
	Site = frappe.qb.DocType("Site")
	frappe.qb.into(Site).columns("name", "team", "subdomain", "status", "server").insert(
		name, team, name.split(".")[0], "Active", server
	).run()
	return name


@patch(METRICS, return_value={"datasets": [], "labels": []})
class TestSharedServerAnalytics(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		self.public_team = create_test_press_admin_team().name

	def tearDown(self):
		frappe.flags.in_team_context = False
		if hasattr(frappe.local, "request"):
			del frappe.local.request
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def sign_in(self):
		sign_in(self.team.user, self.team.name)
		frappe.flags.in_team_context = True

	def site_on(self, server_public: int = 1, database_public: int = 1, team: str | None = None) -> str:
		owner = self.public_team if database_public else self.team.name
		database = create_database_server_record(owner, database_public)
		owner = self.public_team if server_public else self.team.name
		server = create_server_record(owner, server_public, database)
		return create_site_record(team or self.team.name, server)

	def test_reads_the_shared_application_server_under_the_site(self, metrics):
		site = self.site_on()
		server = frappe.db.get_value("Site", site, "server")
		self.sign_in()
		result = shared_server_analytics(site, "cpu", *WINDOW)
		metrics.assert_called_once_with(server, "cpu", *WINDOW, "Application Server")
		self.assertEqual(result, {"server": server, "datasets": [], "labels": []})

	def test_returns_the_metrics_dates_as_text(self, metrics):
		metrics.return_value = {"datasets": [], "labels": [datetime.datetime(2026, 12, 7, 10, 30)]}
		site = self.site_on()
		self.sign_in()
		result = shared_server_analytics(site, "cpu", *WINDOW)
		self.assertEqual(result["labels"], ["2026-12-07 10:30:00"])

	def test_reads_the_shared_database_server_under_the_site(self, metrics):
		site = self.site_on()
		server = frappe.db.get_value("Site", site, "server")
		database = frappe.db.get_value("Server", server, "database_server")
		self.sign_in()
		result = shared_server_analytics(site, "database_connections", *WINDOW, server="database")
		metrics.assert_called_once_with(database, "database_connections", *WINDOW, "Database Server")
		self.assertEqual(result["server"], database)

	def test_refuses_another_teams_site(self, metrics):
		site = self.site_on(team=self.public_team)
		self.sign_in()
		with self.assertRaisesRegex(frappe.PermissionError, f"You don't have access to Site {site}"):
			shared_server_analytics(site, "cpu", *WINDOW)
		metrics.assert_not_called()

	def test_points_a_site_on_the_teams_own_server_to_server_analytics(self, metrics):
		site = self.site_on(server_public=0)
		server = frappe.db.get_value("Site", site, "server")
		self.sign_in()
		with self.assertRaisesRegex(frappe.ValidationError, f'server_analytics with name "{server}"'):
			shared_server_analytics(site, "cpu", *WINDOW)
		metrics.assert_not_called()

	def test_points_a_site_on_the_teams_own_database_server_to_server_analytics(self, metrics):
		site = self.site_on(database_public=0)
		self.sign_in()
		with self.assertRaisesRegex(frappe.ValidationError, "own database server"):
			shared_server_analytics(site, "memory", *WINDOW, server="database")
		metrics.assert_not_called()

	def test_doesnt_name_a_private_server_of_another_team(self, metrics):
		other_team = create_test_press_admin_team().name
		database = create_database_server_record(other_team, 0)
		server = create_server_record(other_team, 0, database)
		site = create_site_record(self.team.name, server)
		self.sign_in()
		for kind, host in (("application", server), ("database", database)):
			with self.assertRaisesRegex(frappe.ValidationError, "aren't available") as raised:
				shared_server_analytics(site, "cpu", *WINDOW, server=kind)
			self.assertNotIn(host, str(raised.exception))
			self.assertNotIn("server_analytics", str(raised.exception))
		metrics.assert_not_called()

	def test_says_when_the_site_has_no_database_server(self, metrics):
		server = create_server_record(self.public_team, 1, None)
		site = create_site_record(self.team.name, server)
		self.sign_in()
		with self.assertRaisesRegex(frappe.ValidationError, f"Site {site} has no database server on record"):
			shared_server_analytics(site, "cpu", *WINDOW, server="database")
		metrics.assert_not_called()

	def test_refuses_a_database_metric_on_the_application_server(self, metrics):
		site = self.site_on()
		self.sign_in()
		with self.assertRaisesRegex(frappe.ValidationError, "query must be one of: cpu, network"):
			shared_server_analytics(site, "database_connections", *WINDOW)
		metrics.assert_not_called()

	def test_refuses_an_unknown_server_kind(self, metrics):
		site = self.site_on()
		self.sign_in()
		with self.assertRaisesRegex(frappe.ValidationError, 'Use "application" or "database"'):
			shared_server_analytics(site, "cpu", *WINDOW, server="proxy")
		metrics.assert_not_called()
