# Copyright (c) 2026, Frappe and Contributors
# See license.txt
"""Release Group methods called the way the dashboard calls them, through `run_doc_method`."""

from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.release_group.release_group import ReleaseGroup
from press.press.doctype.release_group.test_release_group import create_test_release_group
from press.press.doctype.site.test_site import create_test_bench
from press.press.doctype.team.test_team import create_test_press_admin_team, create_test_team
from press.utils.test import call_from_dashboard


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestReleaseGroupDashboardMethods(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		self.app = create_test_app("erpnext", "ERPNext")
		self.group = create_test_release_group([create_test_app(), self.app], user=self.team.user)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def call(self, method: str, args: dict | list | None = None):
		return call_from_dashboard(self.team, "Release Group", self.group.name, method, args)

	def reloaded_group(self) -> ReleaseGroup:
		return ReleaseGroup("Release Group", self.group.name)

	def test_remove_app_takes_the_app_out_of_the_group(self):
		self.call("remove_app", {"app": self.app.name})

		self.assertNotIn(self.app.name, [row.app for row in self.reloaded_group().apps])

	def test_environment_variable_is_added(self):
		self.call("update_environment_variable", {"environment_variables": {"FEATURE_FLAG": "on"}})

		variables = {row.key: row.value for row in self.reloaded_group().environment_variables}
		self.assertEqual(variables["FEATURE_FLAG"], "on")

	def test_internal_environment_variable_is_not_updated(self):
		self.group.append("environment_variables", {"key": "INTERNAL", "value": "a", "internal": True})
		self.group.save()

		with self.assertRaisesRegex(frappe.ValidationError, "INTERNAL is internal and cannot be updated"):
			self.call("update_environment_variable", {"environment_variables": {"INTERNAL": "b"}})

	def test_environment_variable_is_deleted(self):
		self.group.append("environment_variables", {"key": "FEATURE_FLAG", "value": "on"})
		self.group.save()

		self.call("delete_environment_variable", {"key": "FEATURE_FLAG"})

		self.assertFalse(self.reloaded_group().environment_variables)

	def test_update_config_adds_the_key(self):
		self.call("update_config", {"config": {"mail_footer": "x"}})

		config = {row.key: row.value for row in self.reloaded_group().common_site_config_table}
		self.assertEqual(config["mail_footer"], "x")

	def test_blacklisted_config_key_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "is blacklisted or is internal"):
			self.call("update_config", {"config": {"db_password": "x"}})

	def test_delete_config_removes_the_key(self):
		self.call("update_config", {"config": {"mail_footer": "x"}})

		self.call("delete_config", {"key": "mail_footer"})

		self.assertNotIn("mail_footer", [row.key for row in self.reloaded_group().common_site_config_table])

	def test_dependency_version_is_updated(self):
		dependency = self.group.dependencies[0]

		self.call(
			"update_dependency", {"dependency_name": dependency.name, "version": "9.9.9", "is_custom": True}
		)

		updated = next(row for row in self.reloaded_group().dependencies if row.name == dependency.name)
		self.assertEqual((updated.version, updated.is_custom), ("9.9.9", 1))

	def test_add_region_without_a_server_names_the_region(self):
		with self.assertRaisesRegex(frappe.ValidationError, "No suitable server for new bench in Mumbai"):
			self.call("add_region", {"region": "Mumbai"})

	def test_the_only_region_is_not_removed(self):
		bench = create_test_bench(user=self.team.user, group=self.group)
		self.group.append("servers", {"server": bench.server})
		self.group.save()
		region = frappe.db.get_value("Server", bench.server, "cluster")

		with self.assertRaisesRegex(frappe.ValidationError, "You cannot remove the only region"):
			self.call("remove_region", {"region": region})

	def test_app_versions_of_a_bench_of_the_group_are_listed(self):
		bench = create_test_bench(user=self.team.user, group=self.group)

		versions = self.call("get_app_versions", {"bench": bench.name})

		self.assertEqual({row.app for row in versions}, {row.app for row in bench.apps})

	@patch("frappe.sendmail", new=Mock())
	def test_change_team_request_creates_a_team_change_for_the_receiving_team(self):
		receiving_team = create_test_team()

		self.call("send_change_team_request", {"team_mail_id": receiving_team.user, "reason": ""})

		self.assertTrue(
			frappe.db.exists(
				"Team Change",
				{
					"document_type": "Release Group",
					"document_name": self.group.name,
					"to_team": receiving_team.name,
				},
			)
		)
