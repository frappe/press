# Copyright (c) 2026, Frappe and Contributors
# See license.txt
"""Site Database User methods called the way the dashboard calls them, through `run_doc_method`."""

from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.site_plan.test_site_plan import create_test_plan
from press.press.doctype.team.test_team import create_test_press_admin_team
from press.utils.test import call_from_dashboard

THIRTY_ONE_DAYS = 31 * 24 * 60 * 60


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestSiteDatabaseUserDashboardMethods(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		site = create_test_site(team=self.team.name)
		plan = create_test_plan("Site")
		frappe.db.set_value("Site Plan", plan.name, "database_access", 1)
		site.db_set("plan", plan.name)
		self.user = self.database_user_of(site.name)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def call(self, method: str, args: dict | None = None):
		return call_from_dashboard(self.team, "Site Database User", self.user, method, args)

	def database_user_of(self, site: str) -> str:
		user = frappe.get_doc(
			{
				"doctype": "Site Database User",
				"site": site,
				"team": self.team.name,
				"label": "Analytics",
				"mode": "read_only",
				"status": "Active",
			}
		)
		user.flags.ignore_after_insert_hooks = True  # No user in the database to create
		user.insert()
		user.db_set("status", "Active")  # As the create job leaves it
		return user.name

	def test_archive_button_archives_the_user(self):
		# The dialog sends no args, so the first parameter gets None
		self.call("archive", None)

		self.assertEqual(frappe.db.get_value("Site Database User", self.user, "status"), "Archived")

	def test_archived_user_is_not_changed(self):
		frappe.db.set_value("Site Database User", self.user, "status", "Archived")

		with self.assertRaisesRegex(frappe.ValidationError, "You can't modify information in Archived state"):
			self.call("save_and_apply_changes", {"label": "Renamed", "mode": "read_only", "permissions": []})

		self.assertEqual(frappe.db.get_value("Site Database User", self.user, "label"), "Analytics")

	def test_label_change_is_saved(self):
		self.call("save_and_apply_changes", {"label": "Renamed", "mode": "read_only", "permissions": []})

		self.assertEqual(frappe.db.get_value("Site Database User", self.user, "label"), "Renamed")

	def test_logs_over_more_than_thirty_days_are_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "at max 30 days of logs"):
			self.call(
				"fetch_logs",
				{
					"start_timestamp": 0,
					"end_timestamp": THIRTY_ONE_DAYS,
					"search_string": "",
					"client_ip": "",
				},
			)
