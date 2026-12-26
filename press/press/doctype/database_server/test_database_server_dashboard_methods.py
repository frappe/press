# Copyright (c) 2026, Frappe and Contributors
# See license.txt
"""Database Server methods called the way the dashboard calls them, through `run_doc_method`."""

from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.agent import Agent
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.database_server.database_server import DatabaseServer
from press.press.doctype.database_server.test_database_server import create_test_database_server
from press.press.doctype.team.test_team import create_test_press_admin_team
from press.utils.test import call_from_dashboard

BINLOGS_ON_DISK = {"binlogs_in_disk": [{"name": "mysql-bin.000123"}, {"name": "mysql-bin.000124"}]}


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestDatabaseServerDashboardMethods(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		self.server = create_test_database_server()
		self.server.db_set("team", self.team.name)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def call(self, method: str, args: dict | None = None):
		return call_from_dashboard(self.team, "Database Server", self.server.name, method, args)

	def mariadb_variable(self, variable: str):
		return DatabaseServer("Database Server", self.server.name).get_mariadb_variable_value(variable)

	@patch.object(DatabaseServer, "get_binlogs_raw_data", new=Mock(return_value=BINLOGS_ON_DISK))
	@patch.object(Agent, "purge_binlog", return_value=True)
	def test_purge_binlogs_purges_up_to_and_including_the_chosen_binlog(self, purge_binlog):
		self.call("purge_binlogs", {"to_binlog": "mysql-bin.000123"})

		self.assertEqual(purge_binlog.call_args.kwargs["to_binlog"], "mysql-bin.000124")

	@patch.object(DatabaseServer, "get_binlogs_raw_data", new=Mock(return_value=BINLOGS_ON_DISK))
	@patch.object(Agent, "purge_binlog", new=Mock(return_value=False))
	def test_purge_binlogs_reports_binlogs_that_stay_on_disk(self):
		with self.assertRaisesRegex(frappe.ValidationError, "are still on disk"):
			self.call("purge_binlogs", {"to_binlog": "mysql-bin.000123"})

	def test_forced_purge_with_an_empty_count_asks_for_a_number(self):
		# parseInt of an empty field is NaN, which JSON sends as null
		with self.assertRaisesRegex(frappe.ValidationError, "positive whole number"):
			self.call("purge_binlogs_forcefully", {"no_of_binlogs": None})

	def test_binlog_size_limit_is_set(self):
		self.call("update_binlog_size_limit", {"enabled": True, "percent_of_disk_size": 50})

		self.assertEqual(
			frappe.db.get_value(
				"Database Server",
				self.server.name,
				["auto_purge_binlog_based_on_size", "binlog_max_disk_usage_percent"],
			),
			(1, 50),
		)

	def test_binlog_size_limit_with_unset_fields_turns_the_limit_off(self):
		# The dialog sends null for a switch and a number that were stored as 0
		self.call("update_binlog_size_limit", {"enabled": None, "percent_of_disk_size": None})

		self.assertEqual(
			frappe.db.get_value(
				"Database Server",
				self.server.name,
				["auto_purge_binlog_based_on_size", "binlog_max_disk_usage_percent"],
			),
			(0, 100),
		)

	def test_binlog_size_limit_out_of_range_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "between 10 and 90"):
			self.call("update_binlog_size_limit", {"enabled": True, "percent_of_disk_size": 95})

	def test_binlog_retention_is_set(self):
		self.call("update_binlog_retention", {"days": 7})

		self.assertEqual(frappe.db.get_value("Database Server", self.server.name, "binlog_retention_days"), 7)

	def test_innodb_buffer_pool_size_is_set(self):
		size_mb = int(self.server.ram_for_mariadb * 0.5)

		self.call("update_innodb_buffer_pool_size", {"size_mb": size_mb})

		self.assertEqual(self.mariadb_variable("innodb_buffer_pool_size"), size_mb)

	def test_innodb_buffer_pool_size_above_the_limit_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "InnoDB Buffer Size cannot be greater than"):
			self.call("update_innodb_buffer_pool_size", {"size_mb": self.server.ram_for_mariadb})

	def test_max_db_connections_is_set(self):
		self.call("update_max_db_connections", {"max_connections": 50})

		self.assertEqual(self.mariadb_variable("max_connections"), "50")

	def test_emptied_innodb_buffer_pool_size_field_is_refused_with_the_limit(self):
		# parseInt of an empty field is NaN, which JSON sends as null
		with self.assertRaisesRegex(frappe.ValidationError, "InnoDB Buffer Size cannot be less than"):
			self.call("update_innodb_buffer_pool_size", {"size_mb": None})

	def test_emptied_max_db_connections_field_is_refused_with_the_limit(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Max connections must be at least 10"):
			self.call("update_max_db_connections", {"max_connections": None})

	def test_emptied_binlog_retention_field_asks_for_a_number(self):
		with self.assertRaisesRegex(frappe.ValidationError, "binlog retention as a whole number"):
			self.call("update_binlog_retention", {"days": None})

	def test_binlog_indexing_on_demand_needs_indexing_enabled(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Binlog indexing isn't enabled"):
			self.call("index_binlogs_on_demand", {"binlog_file_names": ["mysql-bin.000123"]})

	def test_audit_logs_of_the_server_are_listed(self):
		logs = self.call("get_audit_logs", {"start": 0, "limit": 10})

		self.assertEqual(logs, {"logs": [], "total": 0})

	def test_audit_log_with_an_empty_retention_field_is_refused(self):
		# v-model.number leaves an emptied field as an empty string
		with self.assertRaisesRegex(frappe.ValidationError, "audit log retention as a whole number"):
			self.call(
				"configure_database_audit_log",
				{"enabled": True, "capture_reads": False, "retention_days": ""},
			)

		self.assertEqual(
			frappe.db.get_value("Database Server", self.server.name, "database_audit_log_status"), "Disabled"
		)
