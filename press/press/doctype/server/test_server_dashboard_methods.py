# Copyright (c) 2026, Frappe and Contributors
# See license.txt
"""Server methods called the way the dashboard calls them, through `run_doc_method`."""

import json
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.agent_job.test_agent_job import create_test_agent_job
from press.press.doctype.database_server.test_database_server import create_test_database_server
from press.press.doctype.server.server import BaseServer
from press.press.doctype.server.test_server import create_test_server
from press.press.doctype.server_plan.test_server_plan import create_test_server_plan
from press.press.doctype.team.test_team import create_test_press_admin_team, create_test_team
from press.utils.test import call_from_dashboard

ONE_GIB = 1024**3


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestServerDashboardMethods(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		self.server = create_test_server(team=self.team.name)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def call(self, method: str, args: dict | None = None):
		return call_from_dashboard(self.team, "Server", self.server.name, method, args)

	def database_server_of(self, team: str):
		database_server = create_test_database_server()
		database_server.db_set("team", team)
		return database_server

	@patch.object(BaseServer, "disk_capacity", new=Mock(return_value=50 * ONE_GIB))
	@patch.object(BaseServer, "free_space", new=Mock(return_value=20 * ONE_GIB))
	@patch.object(BaseServer, "increase_disk_size")
	def test_disk_increase_resizes_the_teams_own_database_server(self, increase_disk_size):
		database_server = self.database_server_of(self.team.name)

		self.call("increase_disk_size_for_server", {"server": database_server.name, "increment": 5})

		increase_disk_size.assert_called_once()
		self.assertEqual(increase_disk_size.call_args.kwargs["increment"], 5)
		self.assertTrue(frappe.db.exists("Add On Storage Log", {"database_server": database_server.name}))

	def test_cleanup_is_refused_while_another_cleanup_runs(self):
		create_test_agent_job("Cleanup Unused Files", server=self.server.name, status="Running")

		with self.assertRaisesRegex(frappe.ValidationError, "A cleanup job is already running"):
			self.call("cleanup_unused_files", {"force": True})

	@patch.object(BaseServer, "free_space", new=Mock(return_value=100 * ONE_GIB))
	def test_cleanup_starts_a_forced_cleanup_job(self):
		self.call("cleanup_unused_files", {"force": True})

		request_data = frappe.db.get_value(
			"Agent Job", {"server": self.server.name, "job_type": "Cleanup Unused Files"}, "request_data"
		)
		self.assertEqual(json.loads(request_data), {"force": True})

	def test_change_plan_is_refused_for_a_team_without_a_card_or_credits(self):
		plan = create_test_server_plan()
		frappe.db.set_value("User", self.team.user, "user_type", "Website User")

		with self.assertRaisesRegex(frappe.ValidationError, "please add a card or prepaid credits"):
			self.call("change_plan", {"plan": plan.name, "upgrade_disk": False})

		self.assertFalse(
			frappe.db.exists("Press Job", {"server": self.server.name, "job_type": "Resize Server"})
		)

	def test_auto_add_storage_is_set_on_the_teams_own_database_server(self):
		database_server = self.database_server_of(self.team.name)

		self.call(
			"configure_auto_add_storage",
			{"server": database_server.name, "enabled": True, "min": 10, "max": 50},
		)

		self.assertEqual(
			frappe.db.get_value(
				"Database Server",
				database_server.name,
				["auto_increase_storage", "auto_add_storage_min", "auto_add_storage_max"],
			),
			(1, 10, 50),
		)

	def test_rename_sets_the_title(self):
		self.call("rename", {"title": "Production"})

		self.assertEqual(frappe.db.get_value("Server", self.server.name, "title"), "Production")

	def test_toggle_malware_scan_turns_the_scan_on(self):
		self.call("toggle_malware_scan", {"enable": True})

		self.assertTrue(frappe.db.get_value("Server", self.server.name, "enable_malware_scan"))

	@patch("frappe.sendmail", new=Mock())
	def test_change_team_request_creates_a_team_change_for_the_receiving_team(self):
		receiving_team = create_test_team()
		receiving_team.db_set("servers_enabled", 1)

		self.call("send_change_team_request", {"team_mail_id": receiving_team.user, "reason": ""})

		self.assertTrue(
			frappe.db.exists(
				"Team Change",
				{
					"document_type": "Server",
					"document_name": self.server.name,
					"to_team": receiving_team.name,
				},
			)
		)

	def test_communication_infos_are_saved(self):
		values = [{"channel": "Email", "type": "General", "value": "ops@example.com"}]

		self.call("update_communication_infos", {"values": values})

		self.assertEqual(
			frappe.db.get_value(
				"Communication Info", {"parenttype": "Server", "parent": self.server.name}, "value"
			),
			"ops@example.com",
		)

	def test_locked_snapshot_is_not_deleted(self):
		snapshot = self.snapshot_of(self.server.name, locked=True)

		with self.assertRaisesRegex(frappe.ValidationError, "Snapshot is locked"):
			self.call("delete_snapshot", {"snapshot_name": snapshot})

	def test_delete_snapshot_marks_it_unavailable(self):
		snapshot = self.snapshot_of(self.server.name)

		self.call("delete_snapshot", {"snapshot_name": snapshot})

		self.assertEqual(frappe.db.get_value("Server Snapshot", snapshot, "status"), "Unavailable")

	def test_scaling_trigger_needs_a_secondary_server(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Can't autoscale without a secondary server"):
			self.call(
				"add_automated_scaling_triggers", {"metric": "CPU", "threshold": 75.0, "action": "Scale Up"}
			)

	@patch("press.press.doctype.server.server.update_or_delete_prometheus_rule_for_scaling", new=Mock())
	def test_remove_scaling_triggers_deletes_the_rows(self):
		self.server.append("auto_scale_trigger", {"metric": "CPU", "threshold": 75, "action": "Scale Up"})
		self.server.save()
		trigger = self.server.auto_scale_trigger[0].name

		self.call("remove_automated_scaling_triggers", {"triggers": [trigger]})

		self.assertFalse(frappe.db.exists("Auto Scale Trigger", trigger))

	def test_scale_up_is_refused_on_a_server_without_autoscale(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Server is not configured for auto scaling"):
			self.call("scale_up", {})

	def snapshot_of(self, server: str, locked: bool = False) -> str:
		snapshot = frappe.get_doc(
			{
				"doctype": "Server Snapshot",
				"app_server": server,
				"team": frappe.db.get_value("Server", server, "team"),
				"provider": "AWS EC2",
				"cluster": frappe.db.get_value("Server", server, "cluster"),
				"status": "Completed",
				"locked": locked,
			}
		)
		snapshot.db_insert()
		return snapshot.name
