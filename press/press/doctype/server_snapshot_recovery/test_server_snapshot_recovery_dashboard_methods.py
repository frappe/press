# Copyright (c) 2026, Frappe and Contributors
# See license.txt
"""Server Snapshot Recovery methods called the way the dashboard calls them, through `run_doc_method`."""

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.server.test_server import create_test_server
from press.press.doctype.server_snapshot.test_server_snapshot_dashboard_methods import (
	create_completed_snapshot,
)
from press.press.doctype.team.test_team import create_test_press_admin_team
from press.utils.test import call_from_dashboard


class TestServerSnapshotRecoveryDashboardMethods(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		server = create_test_server(team=self.team.name)
		recovery = frappe.get_doc(
			{
				"doctype": "Server Snapshot Recovery",
				"snapshot": create_completed_snapshot(server, ["a.example.com"]),
				"team": self.team.name,
				"status": "Restored",
			}
		)
		recovery.db_insert()  # Without the servers that the insert hooks provision
		self.recovery = recovery.name

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def call(self, method: str, args: dict | None = None):
		return call_from_dashboard(self.team, "Server Snapshot Recovery", self.recovery, method, args)

	def test_download_of_an_unknown_file_type_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Invalid file type: config"):
			self.call("download_backup", {"site": "a.example.com", "file_type": "config"})
