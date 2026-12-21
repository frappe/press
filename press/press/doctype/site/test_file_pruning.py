# Copyright (c) 2026, Frappe and Contributors
# See license.txt
import json
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, now_datetime

from press.agent import Agent
from press.api.client import run_doc_method
from press.api.tests.test_client import sign_in_as
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.agent_job.test_agent_job import create_test_agent_job
from press.press.doctype.site.file_pruning import (
	PRUNE_FILES_JOB_TYPE,
	get_prunable_files,
	process_prune_files_job_update,
	validate_prune_request,
)
from press.press.doctype.site.site import Site
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.site_backup.test_site_backup import create_test_site_backup
from press.press.doctype.team.test_team import create_test_press_admin_team


class TestValidatePruneFilesRequest(FrappeTestCase):
	def test_accepts_a_json_list_and_drops_duplicates(self):
		self.assertEqual(
			validate_prune_request('["Backups", "Public Files", "Backups"]', 30), ["Backups", "Public Files"]
		)

	def test_refuses_file_types_outside_the_allowlist(self):
		with self.assertRaisesRegex(frappe.ValidationError, "These files cannot be pruned: Logs"):
			validate_prune_request(["Backups", "Logs"], 30)

	def test_refuses_an_empty_selection(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Select at least one kind of file"):
			validate_prune_request([], 30)

	def test_refuses_bad_days(self):
		for days in (0, -1, 3651, "abc", "1.5", None):
			with self.subTest(days=days), self.assertRaisesRegex(frappe.ValidationError, "whole number"):
				validate_prune_request(["Backups"], days)


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
@patch("press.press.doctype.site.site._change_dns_record", new=Mock())
class TestFilePruning(FrappeTestCase):
	def setUp(self):
		self.team = create_test_press_admin_team()
		self.site = create_test_site(team=self.team.name)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def _create_prune_job(self, status: str, file_types=None, older_than_days=30) -> AgentJob:
		job = create_test_agent_job(PRUNE_FILES_JOB_TYPE, server=self.site.server, status=status)
		request = {"file_types": file_types or ["Backups"], "older_than_days": older_than_days}
		job.db_set({"site": self.site.name, "request_data": json.dumps(request)})
		return job

	def _run_from_dashboard(self, method: str, args: dict | None = None):
		sign_in_as(self.team)
		frappe.local.request = frappe._dict(method="POST", headers={})
		self.addCleanup(delattr, frappe.local, "request")
		return run_doc_method(dt="Site", dn=self.site.name, method=method, args=args)

	def test_prune_from_the_dashboard_sends_the_request_to_the_agent(self):
		with patch.object(Agent, "create_agent_job", return_value=frappe._dict(name="job-1")) as create:
			self._run_from_dashboard(
				"prune_files", {"file_types": ["Public Files", "Backups"], "older_than_days": 90}
			)

		create.assert_called_once_with(
			PRUNE_FILES_JOB_TYPE,
			f"benches/{self.site.bench}/sites/{self.site.name}/files/prune",
			data={"file_types": ["Public Files", "Backups"], "older_than_days": 90},
			bench=self.site.bench,
			site=self.site.name,
		)

	def test_prune_is_refused_while_another_prune_runs(self):
		self._create_prune_job("Running")

		with (
			patch.object(Agent, "prune_files") as prune,
			self.assertRaisesRegex(frappe.ValidationError, "Files are already being pruned on this site"),
		):
			self.site.prune_files(["Backups"], 90)
		prune.assert_not_called()

	def test_sizes_come_from_the_last_site_usage_in_bytes(self):
		frappe.get_doc(
			{"doctype": "Site Usage", "site": self.site.name, "public": 3, "private": 2, "backups": 5}
		).insert()

		files = get_prunable_files(self.site)

		sizes = {d["file_type"]: d["size"] for d in files["file_types"]}
		self.assertEqual(
			sizes, {"Public Files": 3 * 1024**2, "Private Files": 2 * 1024**2, "Backups": 5 * 1024**2}
		)
		self.assertEqual(files["total_size"], 10 * 1024**2)

	def test_sizes_are_zero_before_the_first_site_usage(self):
		frappe.db.delete("Site Usage", {"site": self.site.name})

		self.assertEqual(get_prunable_files(self.site)["total_size"], 0)

	def test_running_job_is_reported(self):
		job = self._create_prune_job("Pending")

		self.assertEqual(get_prunable_files(self.site)["running_job"], job.name)

	def _backup(self, days_old: int, offsite: bool = False) -> str:
		return create_test_site_backup(
			self.site.name, creation=add_days(now_datetime(), -days_old), offsite=offsite
		).name

	def _availability(self, backup: str) -> str:
		return frappe.db.get_value("Site Backup", backup, "files_availability")

	def test_successful_backup_prune_expires_only_old_onsite_backups(self):
		old_onsite, new_onsite, old_offsite = (
			self._backup(40),
			self._backup(5),
			self._backup(40, offsite=True),
		)
		job = self._create_prune_job("Success", ["Backups"], 30)

		with patch.object(Site, "sync_info") as sync_info:
			process_prune_files_job_update(job)

		self.assertEqual(self._availability(old_onsite), "Unavailable")
		self.assertEqual(self._availability(new_onsite), "Available")
		self.assertEqual(self._availability(old_offsite), "Available")
		sync_info.assert_called_once_with()

	def test_prune_without_backups_leaves_backups_available(self):
		old_onsite = self._backup(40)
		job = self._create_prune_job("Success", ["Public Files"], 30)

		with patch.object(Site, "sync_info") as sync_info:
			process_prune_files_job_update(job)

		self.assertEqual(self._availability(old_onsite), "Available")
		sync_info.assert_called_once_with()

	def test_failed_prune_changes_nothing(self):
		old_onsite = self._backup(40)
		job = self._create_prune_job("Failure", ["Backups"], 30)

		with patch.object(Site, "sync_info") as sync_info:
			process_prune_files_job_update(job)

		self.assertEqual(self._availability(old_onsite), "Available")
		sync_info.assert_not_called()

	def test_prune_is_a_dangerous_site_action(self):
		action = next(a for a in self.site.get_actions() if a["action"] == "Prune old files")

		self.assertEqual(action["group"], "Dangerous Actions")
		self.assertEqual(action["doc_method"], "prune_files")
