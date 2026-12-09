# Copyright (c) 2026, Frappe and Contributors
# See license.txt
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.agent import Agent
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.agent_job.test_agent_job import create_test_agent_job
from press.press.doctype.site.log_pruning import (
	PRUNE_LOGS_JOB_TYPE,
	get_prunable_logs,
	process_prune_logs_job_update,
	stats_cache_key,
	validate_prune_request,
)
from press.press.doctype.site.site import Site
from press.press.doctype.site.test_site import create_test_site

STATS = [
	{"doctype": "Error Log", "size": 1024, "rows": 10},
	{"doctype": "Version", "size": 4096, "rows": 40},
]


class TestValidatePruneRequest(FrappeTestCase):
	def test_accepts_a_json_list_and_drops_duplicates(self):
		self.assertEqual(
			validate_prune_request('["Version", "Error Log", "Version"]', 30), ["Version", "Error Log"]
		)

	def test_refuses_doctypes_outside_the_allowlist(self):
		self.assertRaises(frappe.ValidationError, validate_prune_request, ["Version", "Sales Invoice"], 30)

	def test_refuses_an_empty_selection(self):
		self.assertRaises(frappe.ValidationError, validate_prune_request, [], 30)

	def test_refuses_bad_days(self):
		for days in (0, -1, 3651, "abc", "1.5", None):
			with self.subTest(days=days):
				self.assertRaises(frappe.ValidationError, validate_prune_request, ["Version"], days)


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
@patch("press.press.doctype.site.site._change_dns_record", new=Mock())
class TestLogPruning(FrappeTestCase):
	def setUp(self):
		self.site = create_test_site()
		frappe.cache.delete_value(stats_cache_key(self.site.name))

	def tearDown(self):
		frappe.cache.delete_value(stats_cache_key(self.site.name))
		frappe.db.rollback()

	def _create_prune_job(self, status: str) -> AgentJob:
		job = create_test_agent_job(PRUNE_LOGS_JOB_TYPE, server=self.site.server, status=status)
		job.db_set("site", self.site.name)
		return job

	def test_prune_sends_the_request_to_the_agent(self):
		with patch.object(Agent, "create_agent_job", return_value=Mock()) as create:
			self.site.prune_logs(["Version"], 90)

		create.assert_called_once_with(
			PRUNE_LOGS_JOB_TYPE,
			f"benches/{self.site.bench}/sites/{self.site.name}/logs/prune",
			data={"doctypes": ["Version"], "older_than_days": 90},
			bench=self.site.bench,
			site=self.site.name,
		)

	def test_prune_is_refused_while_another_prune_runs(self):
		self._create_prune_job("Running")

		with patch.object(Agent, "prune_logs") as prune:
			self.assertRaises(frappe.ValidationError, self.site.prune_logs, ["Version"], 90)
		prune.assert_not_called()

	def test_stats_are_cached_and_sorted_by_size(self):
		with patch.object(Agent, "fetch_prunable_logs", return_value=STATS) as fetch:
			first = get_prunable_logs(self.site)
			second = get_prunable_logs(self.site)

		fetch.assert_called_once()
		self.assertEqual(first, second)
		self.assertEqual([d["doctype"] for d in first["doctypes"]], ["Version", "Error Log"])
		self.assertEqual(first["total_size"], 5120)

	def test_reload_skips_the_cache(self):
		with patch.object(Agent, "fetch_prunable_logs", return_value=STATS) as fetch:
			get_prunable_logs(self.site)
			get_prunable_logs(self.site, reload=True)

		self.assertEqual(fetch.call_count, 2)

	def test_an_agent_error_gives_no_stats_and_is_not_cached(self):
		with patch.object(Agent, "fetch_prunable_logs", side_effect=Exception("timeout")):
			self.assertEqual(get_prunable_logs(self.site)["doctypes"], [])

		self.assertIsNone(frappe.cache.get_value(stats_cache_key(self.site.name)))

	def test_running_job_is_reported(self):
		job = self._create_prune_job("Pending")

		with patch.object(Agent, "fetch_prunable_logs", return_value=STATS):
			self.assertEqual(get_prunable_logs(self.site)["running_job"], job.name)

	def _process_job(self, status: str, schema_size_parser: int) -> tuple[Mock, Mock]:
		frappe.db.set_value(
			"Database Server", self.site.database_server_name, "enable_schema_size_parser", schema_size_parser
		)
		frappe.cache.set_value(stats_cache_key(self.site.name), "[]")
		job = self._create_prune_job(status)

		with (
			patch.object(Site, "sync_info") as sync_info,
			patch.object(Agent, "refresh_database_schema_size") as refresh_schema_size,
		):
			process_prune_logs_job_update(job)
		return sync_info, refresh_schema_size

	def test_successful_prune_syncs_usage_from_the_site(self):
		sync_info, refresh_schema_size = self._process_job("Success", schema_size_parser=0)

		self.assertIsNone(frappe.cache.get_value(stats_cache_key(self.site.name)))
		sync_info.assert_called_once_with(database_only=True)
		refresh_schema_size.assert_not_called()

	def test_successful_prune_refreshes_schema_sizes_on_the_database_server(self):
		sync_info, refresh_schema_size = self._process_job("Success", schema_size_parser=1)

		self.assertIsNone(frappe.cache.get_value(stats_cache_key(self.site.name)))
		refresh_schema_size.assert_called_once()
		sync_info.assert_not_called()

	def test_failed_prune_clears_stats_without_refreshing_usage(self):
		sync_info, refresh_schema_size = self._process_job("Failure", schema_size_parser=1)

		self.assertIsNone(frappe.cache.get_value(stats_cache_key(self.site.name)))
		sync_info.assert_not_called()
		refresh_schema_size.assert_not_called()

	def test_prune_is_a_dangerous_site_action(self):
		action = next(a for a in self.site.get_actions() if a["action"] == "Prune old logs")

		self.assertEqual(action["group"], "Dangerous Actions")
		self.assertEqual(action["doc_method"], "prune_logs")
