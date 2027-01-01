# Copyright (c) 2026, Frappe and Contributors
# See license.txt
"""Bench methods called the way the dashboard calls them, through `run_doc_method`."""

import json
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.bench.bench import Bench
from press.press.doctype.release_group.test_release_group import create_test_release_group
from press.press.doctype.site.test_site import create_test_bench, create_test_site
from press.press.doctype.team.test_team import create_test_press_admin_team
from press.utils.test import call_from_dashboard


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
@patch("press.press.doctype.bench.bench.frappe.db.commit", new=Mock())
class TestBenchDashboardMethods(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		group = create_test_release_group([create_test_app()], user=self.team.user)
		self.bench = create_test_bench(user=self.team.user, group=group)
		self.finish_agent_jobs()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def call(self, method: str, args: dict | None = None):
		return call_from_dashboard(self.team, "Bench", self.bench.name, method, args)

	def finish_agent_jobs(self):
		"""The fixtures queue setup jobs that a real bench would have finished."""
		frappe.db.set_value("Agent Job", {"bench": self.bench.name}, "status", "Success")

	def job_data(self, job_type: str) -> dict:
		return json.loads(
			frappe.db.get_value("Agent Job", {"bench": self.bench.name, "job_type": job_type}, "request_data")
		)

	def test_archive_is_refused_while_a_site_is_on_the_bench(self):
		create_test_site(bench=self.bench.name, team=self.team.name)
		self.finish_agent_jobs()

		with self.assertRaisesRegex(frappe.ValidationError, "Cannot archive bench due to unarchived sites"):
			self.call("archive", {"force": False})

		self.assertFalse(
			frappe.db.exists("Agent Job", {"bench": self.bench.name, "job_type": "Archive Bench"})
		)

	def test_archive_starts_an_archive_job(self):
		self.call("archive", {"force": False})

		self.assertTrue(
			frappe.db.exists("Agent Job", {"bench": self.bench.name, "job_type": "Archive Bench"})
		)

	def test_rebuild_is_refused_on_a_public_server(self):
		frappe.db.set_value("Server", self.bench.server, "public", 1)

		with self.assertRaisesRegex(frappe.ValidationError, "Bench rebuild is not allowed on public servers"):
			self.call("rebuild", None)

	@patch.object(Bench, "get_free_memory", new=Mock(return_value=None))
	def test_rebuild_button_starts_a_rebuild_job(self):
		# The button sends no args, so the first parameter gets None
		self.call("rebuild", None)

		self.assertTrue(
			frappe.db.exists("Agent Job", {"bench": self.bench.name, "job_type": "Rebuild Bench Assets"})
		)

	def test_restart_button_restarts_the_whole_bench(self):
		self.call("restart", None)

		self.assertFalse(self.job_data("Bench Restart")["web_only"])
