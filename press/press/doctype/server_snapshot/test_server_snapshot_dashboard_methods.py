# Copyright (c) 2026, Frappe and Contributors
# See license.txt
"""Server Snapshot methods called the way the dashboard calls them, through `run_doc_method`."""

import json

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.server.test_server import create_test_server
from press.press.doctype.team.test_team import create_test_press_admin_team
from press.utils.test import call_from_dashboard


def create_completed_snapshot(server, site_list: list[str]) -> str:
	"""A finished snapshot record, without the disk snapshots that the cloud would make."""
	snapshot = frappe.get_doc(
		{
			"doctype": "Server Snapshot",
			"app_server": server.name,
			"team": server.team,
			"cluster": server.cluster,
			"provider": "AWS EC2",
			"status": "Completed",
			"site_list": json.dumps(site_list),
		}
	)
	snapshot.db_insert()
	return snapshot.name


class TestServerSnapshotDashboardMethods(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		self.snapshot = create_completed_snapshot(create_test_server(team=self.team.name), ["a.example.com"])

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def call(self, method: str, args: dict | None = None):
		return call_from_dashboard(self.team, "Server Snapshot", self.snapshot, method, args)

	def test_recovery_is_refused_while_it_is_turned_off(self):
		frappe.db.set_single_value("Press Settings", "enable_server_snapshot_recovery", 0)

		with self.assertRaisesRegex(frappe.ValidationError, "Server Snapshot Recovery is currently disabled"):
			self.call("recover_sites", {"sites": ["a.example.com"]})

		self.assertFalse(frappe.db.exists("Server Snapshot Recovery", {"snapshot": self.snapshot}))
