# Copyright (c) 2026, Frappe and Contributors
# See license.txt
"""Site settings and devtools methods called the way the dashboard calls them, through `run_doc_method`."""

import json
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.site_domain.test_site_domain import create_test_site_domain
from press.press.doctype.site_plan.test_site_plan import create_test_plan
from press.press.doctype.team.test_team import create_test_press_admin_team, create_test_team
from press.utils.test import call_from_dashboard


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
@patch("press.press.doctype.site.site._change_dns_record", new=Mock())
class TestSiteDashboardSettings(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		self.site = create_test_site(team=self.team.name)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def call(self, method: str, args: dict | None = None):
		return call_from_dashboard(self.team, "Site", self.site.name, method, args)

	def last_job_data(self, job_type: str) -> dict:
		request_data = frappe.db.get_value(
			"Agent Job",
			{"site": self.site.name, "job_type": job_type},
			"request_data",
			order_by="creation desc",
		)
		return json.loads(request_data)

	def test_default_domain_is_not_removed(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Cannot delete default site_domain"):
			self.call("remove_domain", {"domain": self.site.name})

		self.assertTrue(frappe.db.exists("Site Domain", {"site": self.site.name, "domain": self.site.name}))

	def test_remove_domain_deletes_the_custom_domain(self):
		create_test_site_domain(self.site.name, "shop.example.com")

		self.call("remove_domain", {"domain": "shop.example.com"})

		self.assertFalse(
			frappe.db.exists("Site Domain", {"site": self.site.name, "domain": "shop.example.com"})
		)

	def test_primary_domain_must_belong_to_the_site(self):
		create_test_site_domain(create_test_site().name, "elsewhere.example.com")

		with self.assertRaisesRegex(frappe.LinkValidationError, "does not exist"):
			self.call("set_host_name", {"domain": "elsewhere.example.com"})

		self.assertNotEqual(frappe.db.get_value("Site", self.site.name, "host_name"), "elsewhere.example.com")

	def test_update_config_sends_the_typed_values_to_the_agent(self):
		self.call(
			"update_config",
			{"config": {"max_file_size": 20, "disable_website_cache": True, "mail_footer": "x"}},
		)

		config = self.last_job_data("Update Site Configuration")["config"]
		self.assertEqual(config["max_file_size"], 20)
		self.assertIs(config["disable_website_cache"], True)
		self.assertEqual(config["mail_footer"], "x")

	def test_blacklisted_config_key_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "is blacklisted or internal"):
			self.call("update_config", {"config": {"db_password": "x"}})

	def test_delete_config_removes_the_key(self):
		self.site.update_site_config({"mail_footer": "x"})

		self.call("delete_config", {"key": "mail_footer"})

		self.assertNotIn("mail_footer", self.last_job_data("Update Site Configuration")["config"])

	def test_plan_change_is_refused_for_a_team_without_a_card_or_credits(self):
		plan = create_test_plan("Site")
		frappe.db.set_value("User", self.team.user, "user_type", "Website User")

		with self.assertRaisesRegex(
			frappe.ValidationError, "neither added a card nor have enough credit balance"
		):
			self.call("set_plan", {"plan": plan.name})

		self.assertNotEqual(frappe.db.get_value("Site", self.site.name, "plan"), plan.name)

	@patch("frappe.sendmail", new=Mock())
	def test_change_team_request_creates_a_team_change_for_the_receiving_team(self):
		receiving_team = create_test_team()

		self.call("send_change_team_request", {"team_mail_id": receiving_team.user, "reason": ""})

		self.assertTrue(
			frappe.db.exists(
				"Team Change",
				{"document_type": "Site", "document_name": self.site.name, "to_team": receiving_team.name},
			)
		)

	def test_change_team_request_with_an_empty_email_names_the_problem(self):
		# ConfirmDialog sends null for a field that the user left empty
		with self.assertRaisesRegex(frappe.ValidationError, "couldn't find an active team"):
			self.call("send_change_team_request", {"team_mail_id": None, "reason": ""})

	def test_turning_offsite_backups_off_skips_them(self):
		self.call("update_backup_schedule", {"offsite": False})

		self.assertTrue(frappe.db.get_value("Site", self.site.name, "skip_offsite_backups"))

	def test_communication_infos_are_saved(self):
		values = [{"channel": "Email", "type": "General", "value": "ops@example.com"}]

		self.call("update_communication_infos", {"values": values})

		self.assertEqual(
			frappe.db.get_value(
				"Communication Info", {"parenttype": "Site", "parent": self.site.name}, "value"
			),
			"ops@example.com",
		)

	def test_prune_logs_sends_the_doctypes_and_days_to_the_agent(self):
		self.call("prune_logs", {"doctypes": ["Error Log"], "older_than_days": 30})

		self.assertEqual(
			self.last_job_data("Prune Logs"),
			{"doctypes": ["Error Log"], "older_than_days": 30},
		)

	def test_prune_logs_refuses_a_doctype_that_is_not_a_log(self):
		with self.assertRaisesRegex(frappe.ValidationError, "These DocTypes cannot be pruned: User"):
			self.call("prune_logs", {"doctypes": ["User"], "older_than_days": 30})

	def test_optimize_tables_sends_the_selected_tables(self):
		self.call("optimize_tables", {"tables": ["tabError Log"]})

		self.assertEqual(self.last_job_data("Optimize Tables"), {"tables": ["tabError Log"]})

	def test_add_database_index_sends_the_doctype_and_column(self):
		self.call("add_database_index", {"table": "tabError Log", "column": "method"})

		self.assertEqual(
			self.last_job_data("Add Database Index"), {"doctype": "Error Log", "columns": ["method"]}
		)

	def test_tag_is_added_once_and_removed(self):
		self.call("add_resource_tag", {"tag": "prod"})
		self.call("add_resource_tag", {"tag": "prod"})
		self.assertEqual([row.tag_name for row in self.site.reload().tags], ["prod"])

		self.call("remove_resource_tag", {"tag": "prod"})
		self.assertEqual(self.site.reload().tags, [])
