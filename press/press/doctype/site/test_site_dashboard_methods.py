# Copyright (c) 2026, Frappe and Contributors
# See license.txt
"""Site methods called the way the dashboard calls them, through `run_doc_method`."""

import json
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, now_datetime

from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.deploy_candidate_difference.test_deploy_candidate_difference import (
	create_test_deploy_candidate_differences,
)
from press.press.doctype.release_group.test_release_group import create_test_release_group
from press.press.doctype.remote_file.remote_file import RemoteFile
from press.press.doctype.remote_file.test_remote_file import create_test_remote_file
from press.press.doctype.server.test_server import create_test_server
from press.press.doctype.site.site import Site
from press.press.doctype.site.test_site import create_test_bench, create_test_site
from press.press.doctype.team.test_team import create_test_press_admin_team
from press.utils.test import call_from_dashboard


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
@patch("press.press.doctype.site.site._change_dns_record", new=Mock())
class TestSiteDashboardMethods(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		self.site = create_test_site(team=self.team.name)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def call(self, method: str, args: dict | None = None, site: str | None = None):
		return call_from_dashboard(self.team, "Site", site or self.site.name, method, args)

	def last_job_data(self, job_type: str) -> dict:
		request_data = frappe.db.get_value(
			"Agent Job",
			{"site": self.site.name, "job_type": job_type},
			"request_data",
			order_by="creation desc",
		)
		return json.loads(request_data)

	def test_archive_sends_the_dialog_options_to_the_agent(self):
		self.call("archive", {"force": False, "create_offsite_backup": True})

		job_data = self.last_job_data("Archive Site")
		self.assertIs(job_data["force"], False)
		self.assertIn("offsite", job_data)

	def test_migrate_with_an_untouched_checkbox_starts_a_migrate_job(self):
		# ConfirmDialog sends null for a checkbox that the user did not touch
		self.call("migrate", {"skip_failing_patches": None})

		self.assertTrue(frappe.db.exists("Agent Job", {"site": self.site.name, "job_type": "Migrate Site"}))
		self.assertEqual(frappe.db.get_value("Site", self.site.name, "status"), "Pending")

	def test_migrate_skips_failing_patches_when_asked(self):
		self.call("migrate", {"skip_failing_patches": True})

		self.assertTrue(self.last_job_data("Migrate Site")["skip_failing_patches"])

	def test_restore_tables_button_is_refused_without_a_failed_update(self):
		with self.assertRaisesRegex(frappe.ValidationError, "This site has no failed update"):
			self.call("restore_tables", None)

	@patch.object(RemoteFile, "exists", new=Mock(return_value=True))
	@patch.object(RemoteFile, "download_link", new="https://example.com/database.sql.gz")
	def test_restore_from_files_starts_a_restore_job(self):
		remote_file = create_test_remote_file(file_path="somewhere/database.sql.gz")
		remote_file.db_set("team", self.team.name)

		self.call(
			"restore_site_from_files",
			{"files": {"database": remote_file.name, "public": None, "private": None, "config": None}},
		)

		self.assertEqual(
			frappe.db.get_value("Site", self.site.name, "remote_database_file"), remote_file.name
		)
		self.assertTrue(frappe.db.exists("Agent Job", {"site": self.site.name, "job_type": "Restore Site"}))

	def test_uninstall_app_starts_an_uninstall_job(self):
		app = self.site.apps[-1].app

		self.call("uninstall_app", {"app": app, "create_offsite_backup": True, "feedback": ""})

		self.assertIn("offsite", self.last_job_data("Uninstall App from Site"))
		self.assertEqual(frappe.db.get_value("Site", self.site.name, "status"), "Pending")

	def test_move_to_another_server_creates_a_site_action(self):
		site = self.site_with_an_available_update()
		destination = create_test_server(team=self.team.name).name

		self.call(
			"create_migration_plan",
			{
				"type": "Move Site To Different Server / Bench",
				"group": None,
				"server": destination,
				"new_group_name": None,
				"skip_failing_patches": False,
				"cluster": "",
			},
			site=site.name,
		)

		arguments = frappe.db.get_value(
			"Site Action",
			{"site": site.name, "action_type": "Move Site To Different Server / Bench"},
			"arguments",
		)
		self.assertEqual(json.loads(arguments)["destination_server"], destination)

	def test_move_scheduled_in_the_past_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Scheduled time must be in the future"):
			self.call(
				"create_migration_plan",
				{
					"type": "Move Site To Different Server / Bench",
					"server": self.site.server,
					"scheduled_time": str(add_days(now_datetime(), -1)),
				},
			)

		self.assertFalse(frappe.db.exists("Site Action", {"site": self.site.name}))

	def test_schedule_update_with_the_dialog_time_format_creates_a_scheduled_update(self):
		site = self.site_with_an_available_update()

		self.call(
			"schedule_update",
			{
				"skip_failing_patches": False,
				"skip_backups": False,
				"scheduled_time": self.dialog_time(days=1),
				"cancel_ongoing_backups": False,
			},
			site=site.name,
		)

		self.assertEqual(frappe.db.get_value("Site Update", {"site": site.name}, "status"), "Scheduled")

	def test_edit_scheduled_update_changes_its_options(self):
		site = self.site_with_an_available_update()
		site_update = self.schedule_update(site)

		self.call(
			"edit_scheduled_update",
			{
				"name": site_update,
				"skip_failing_patches": True,
				"skip_backups": False,
				"scheduled_time": self.dialog_time(days=2),
			},
			site=site.name,
		)

		self.assertTrue(frappe.db.get_value("Site Update", site_update, "skipped_failing_patches"))

	def test_cancel_scheduled_update_cancels_it(self):
		site = self.site_with_an_available_update()
		site_update = self.schedule_update(site)

		self.call("cancel_scheduled_update", {"site_update": site_update}, site=site.name)

		self.assertEqual(frappe.db.get_value("Site Update", site_update, "status"), "Cancelled")

	def test_schedule_backup_creates_a_backup_with_files(self):
		self.call("schedule_backup", {"with_files": True, "physical": False})

		self.assertTrue(frappe.db.exists("Site Backup", {"site": self.site.name, "with_files": True}))

	def test_physical_backup_is_refused_when_not_enabled_for_the_site(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Physical backup is not enabled for this site"):
			self.call("schedule_backup", {"with_files": False, "physical": True})

		self.assertFalse(frappe.db.exists("Site Backup", {"site": self.site.name}))

	def site_with_an_available_update(self):
		"""A site on the team's own bench group, with a newer bench to update to."""
		group = create_test_release_group([create_test_app()], user=self.team.user)
		bench = create_test_bench(user=self.team.user, group=group)
		newer_bench = create_test_bench(user=self.team.user, group=group, server=bench.server)
		create_test_deploy_candidate_differences(newer_bench.candidate)
		return create_test_site(bench=bench.name, team=self.team.name)

	def schedule_update(self, site) -> str:
		return Site("Site", site.name).schedule_update(scheduled_time=self.dialog_time(days=1))

	def dialog_time(self, days: int) -> str:
		"""The `YYYY-MM-DDTHH:mm` format of the update dialog's datetime field."""
		return add_days(now_datetime(), days).strftime("%Y-%m-%dT%H:%M")
