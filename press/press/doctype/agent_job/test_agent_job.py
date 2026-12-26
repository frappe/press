# Copyright (c) 2020, Frappe and Contributors
# See license.txt
from __future__ import annotations

import json
import re
from contextlib import contextmanager
from typing import TYPE_CHECKING, Literal, TypedDict
from unittest.mock import Mock, patch

import frappe
import responses
from frappe.handler import run_doc_method as frappe_run_doc_method
from frappe.model.naming import make_autoname
from frappe.tests.ui_test_helpers import create_test_user
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days

from press.agent import Agent
from press.overrides import before_request
from press.press.doctype.agent_job.agent_job import (
	AgentJob,
	cancel_job_from_dashboard,
	fail_old_jobs,
	get_undelivered_jobs_for_server,
	lock_doc_updated_by_job,
	update_job,
	update_step,
)
from press.press.doctype.agent_job.agent_job_notifications import (
	DOC_URLS,
	JobErr,
	get_details,
	send_job_failure_notification,
)
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.app_release.test_app_release import create_test_app_release
from press.press.doctype.app_source.test_app_source import create_test_app_source
from press.press.doctype.release_group.test_release_group import create_test_release_group
from press.press.doctype.site.test_site import create_test_bench, create_test_site
from press.press.doctype.team.test_team import create_test_press_admin_team
from press.utils.redact import redact_secrets
from press.utils.test import foreground_enqueue, foreground_enqueue_doc

if TYPE_CHECKING:
	from collections.abc import Callable


def fn_appender(before_insert: Callable, prepare_agent_responses: Callable):
	def new_before_insert(self):
		before_insert(self)
		prepare_agent_responses(self)

	return new_before_insert


def before_insert(self):
	return None


def fake_agent_job_req(
	job_type: str | list[str] | dict,
	status: Literal["Success", "Pending", "Running", "Failure"] | None = None,
	data: dict | None = None,
	steps: list[StepDict] | None = None,
) -> Callable:
	"""
	Fake successful (or custom status) delivery for one or more job types.

	Args:
	    job_type:
	        - str → single job type
	        - list[str] → multiple job types (all share same status/data/steps)
	        - dict → {job_type: {"status": ..., "data": ..., "steps": ...}}
	    status: Status for single job type OR for all in list.
	    data: Data for single job type OR for all in list.
	    steps: Steps for single job type OR for all in list.
	"""  # noqa: E101
	# Normalize into dict form: {job_type: {"status": ..., "data": ..., "steps": ...}}
	if isinstance(job_type, dict):
		job_specs = {
			jt: {
				"status": spec.get("status", "Success"),
				"data": spec.get("data", {}),
				"steps": spec.get("steps", []),
			}
			for jt, spec in job_type.items()
		}
	elif isinstance(job_type, list):
		job_specs = {jt: {"status": status, "data": data or {}, "steps": steps or []} for jt in job_type}
	else:  # str
		job_specs = {job_type: {"status": status, "data": data or {}, "steps": steps or []}}

	if isinstance(job_type, dict) and data and steps:
		raise ValueError(
			"Cannot provide 'data' and 'steps' when job_type is a dict. "
			"Use job_type['job_type'] = {'status': ..., 'data': ..., 'steps': ...} instead."
		)

	job_polling_response: dict[int, dict] = dict()

	def _fake_bulk_polling(request):
		match = re.search(r"/agent/jobs/([\d,]+)", request.url)
		if match:
			job_ids_str = match.group(1)
			job_ids = [int(j) for j in job_ids_str.split(",")]
		else:
			job_ids = []

		output = []
		for job_id in job_ids:
			if job_id not in job_polling_response:
				continue
			output.append(job_polling_response[job_id])
		return (200, {"Content-Type": "application/json"}, json.dumps(output))

	responses.add_callback(
		responses.GET, re.compile(r"^https://[^/]+:443/agent/jobs/\d+(?:,\d+)+$"), callback=_fake_bulk_polling
	)

	def prepare_agent_responses(self):
		# Only fake jobs we have specs for
		if self.job_type not in job_specs:
			return

		spec = job_specs[self.job_type]
		job_id = int(make_autoname(".#"))
		steps_for_job = list(spec["steps"]) or []

		# Fill missing steps for this job type
		if steps_for_job:
			needed_steps = frappe.get_all("Agent Job Type Step", {"parent": self.job_type}, pluck="step_name")
			for step in needed_steps:
				if not any(step == s["name"] for s in steps_for_job):
					steps_for_job.append({"name": step, "status": "Success", "data": {}})

		# Add timestamps and other fields
		for step in steps_for_job:
			step["start"] = "2023-08-20 18:24:28.024885"
			step["data"] = step.get("data", {})
			if step["status"] in ["Success", "Failure"]:
				step["duration"] = "00:00:13.464445"
				step["end"] = "2023-08-20 18:24:41.489330"
			if step["status"] in ["Success", "Failure", "Running"]:
				step["start"] = "2023-08-20 18:24:28.024885"
				step["end"] = None
				step["duration"] = None
			if step["status"] in ["Skipped", "Pending"]:
				step["start"] = None
				step["end"] = None
				step["duration"] = None

		# Fake POST and DELETE
		responses.post(
			f"https://{self.server}:443/agent/{self.request_path}",
			json={"job": job_id},
			status=200,
		)
		responses.delete(
			f"https://{self.server}:443/agent/{self.request_path}",
			json={"job": job_id},
			status=200,
		)

		# Fake polling data
		job_polling_response[job_id] = {
			"data": spec["data"],
			# TODO: uncomment lines as needed and make new parameters #
			"duration": "00:00:13.496281",
			"output": spec["data"].get("output", ""),
			"end": "2023-08-20 18:24:41.506067",
			"id": job_id,
			"start": "2023-08-20 18:24:28.009786",
			"status": spec["status"],
			"steps": steps_for_job
			or [
				{
					"data": {},
					"duration": "00:00:13.464445",
					"end": "2023-08-20 18:24:41.489330",
					"name": self.job_type,
					"start": "2023-08-20 18:24:28.024885",
					"status": spec["status"],
				}
			],
		}
		# Fake GET polling
		responses.add(
			responses.GET,
			f"https://{self.server}:443/agent/jobs/{job_id!s}",
			json=job_polling_response[job_id],
			status=200,
		)

	global before_insert
	before_insert = fn_appender(before_insert, prepare_agent_responses)
	return before_insert


def create_test_agent_job(
	job_type: str = "Force Remove Zombie Benches",
	server: str | None = None,
	server_type: str = "Server",
	status: str = "Undelivered",
	job_id: int = 0,
) -> AgentJob:
	"""Create a test Agent Job doc."""
	from press.press.doctype.server.test_server import create_test_server

	if not server:
		server = create_test_server().name

	return frappe.get_doc(
		{
			"doctype": "Agent Job",
			"server": server,
			"server_type": server_type,
			"job_type": job_type,
			"status": status,
			"job_id": job_id,
			"request_method": "POST",
			"request_path": "benches",
			"request_data": "{}",
		}
	).insert(ignore_permissions=True)


class StepDict(TypedDict):
	name: str
	status: Literal["Success", "Pending", "Running", "Failure", "Skipped"]


@contextmanager
def fake_agent_job(
	job_type: str,
	status: Literal["Success", "Pending", "Running", "Failure"] = "Success",
	data: dict | None = None,
	steps: list[StepDict] | None = None,
):
	"""Fakes agent job request and response.

	HEADS UP: Don't use this when you're mocking enqueue_http_request in your test context
	"""
	with (
		responses.mock,
		patch.object(
			AgentJob,
			"before_insert",
			fake_agent_job_req(job_type, status, data, steps),
			create=True,
		),
		patch(
			"press.press.doctype.agent_job.agent_job.frappe.enqueue_doc",
			new=foreground_enqueue_doc,
		),
		patch(
			"press.press.doctype.agent_job.agent_job.frappe.enqueue",
			new=foreground_enqueue,
		),
		patch("press.press.doctype.agent_job.agent_job.frappe.db.commit", new=Mock()),
		patch("press.press.doctype.agent_job.agent_job.frappe.db.rollback", new=Mock()),
	):
		frappe.local.role_permissions = {}  # due to bug in FF related to only_if_creator docperm
		yield
		global before_insert
		before_insert = lambda self: None  # noqa


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestAgentJob(FrappeTestCase):
	def setUp(self):
		super().setUp()

		self.team = create_test_press_admin_team()
		self.team.allocate_credit_amount(1000, source="Prepaid Credits", remark="Test")
		self.team.payment_mode = "Prepaid Credits"
		self.team.save()

	def tearDown(self):
		frappe.db.rollback()
		frappe.set_user("Administrator")

	def test_lock_doc_updated_by_job_respects_hierarchy(self):
		"""
		Site > Bench > Server
		"""
		site = create_test_site()  # creates job
		site.update_site_config({"maintenance_mode": "1"})
		job = frappe.get_last_doc("Agent Job", {"job_type": "Update Site Configuration"})
		doc_name = lock_doc_updated_by_job(job.name)
		self.assertIsNone(doc_name)
		job = frappe.get_last_doc("Agent Job", {"job_type": "New Site"})
		doc_name = lock_doc_updated_by_job(job.name)
		self.assertEqual(site.name, doc_name)
		job.db_set("site", None)
		doc_name = lock_doc_updated_by_job(job.name)
		self.assertEqual(site.bench, doc_name)
		job.db_set("bench", None)
		doc_name = lock_doc_updated_by_job(job.name)
		self.assertEqual(site.server, doc_name)
		job.db_set("server", None)  # will realistically never happen
		doc_name = lock_doc_updated_by_job(job.name)
		self.assertIsNone(doc_name)

	@patch("press.press.doctype.site.site.create_dns_record", new=Mock())
	@patch("press.press.doctype.site.site._change_dns_record", new=Mock())
	def test_lock_doc_updated_by_job_locks_on_site_rename(self):
		site = create_test_site()
		site.subdomain = "renamed-domain"
		site.save()
		job = frappe.get_last_doc("Agent Job", {"job_type": "Rename Site"})
		doc_name = lock_doc_updated_by_job(job.name)
		self.assertEqual(site.name, doc_name)
		job = frappe.get_last_doc("Agent Job", {"job_type": "Rename Site on Upstream"})
		doc_name = lock_doc_updated_by_job(job.name)
		self.assertEqual(site.name, doc_name)

	def _make_old(self, job_name: str):
		# Age the job past the 2-day cutoff that fail_old_jobs uses
		frappe.db.set_value("Agent Job", job_name, "creation", add_days(None, -3), update_modified=False)

	def test_fail_old_jobs_marks_stuck_running_job_as_failure(self):
		job = create_test_agent_job(status="Running", job_id=42)
		self._make_old(job.name)

		fail_old_jobs()

		self.assertEqual(frappe.db.get_value("Agent Job", job.name, "status"), "Failure")

	def test_fail_old_jobs_marks_undelivered_job_as_delivery_failure(self):
		job = create_test_agent_job(status="Undelivered", job_id=0)
		self._make_old(job.name)

		fail_old_jobs()

		self.assertEqual(frappe.db.get_value("Agent Job", job.name, "status"), "Delivery Failure")

	def test_fail_old_jobs_leaves_finished_jobs_that_were_never_delivered_alone(self):
		# The agent refused these with a 4xx, so they finished without a job_id
		failed = create_test_agent_job(status="Failure", job_id=0)
		succeeded = create_test_agent_job(status="Success", job_id=0)
		self._make_old(failed.name)
		self._make_old(succeeded.name)

		fail_old_jobs()

		self.assertEqual(frappe.db.get_value("Agent Job", failed.name, "status"), "Failure")
		self.assertEqual(frappe.db.get_value("Agent Job", succeeded.name, "status"), "Success")

	def test_retry_skips_undelivered_jobs_that_fail_old_jobs_gives_up_on(self):
		recent = create_test_agent_job()
		old = create_test_agent_job(server=recent.server)
		for job in (recent, old):
			frappe.db.set_value("Agent Job", job.name, "retry_count", 1, update_modified=False)
		self._make_old(old.name)
		server = frappe._dict(server=recent.server, server_type="Server")

		jobs = get_undelivered_jobs_for_server(server, [recent.job_type])

		self.assertEqual(jobs[(recent.server, "Server")], [recent.name])

	def test_no_duplicate_undelivered_job(self):
		site = create_test_site()
		site.update_site_config({"maintenance_mode": "1"})
		job = frappe.get_last_doc("Agent Job", {"job_type": "Update Site Configuration"})

		frappe.db.set_single_value("Press Settings", "disable_agent_job_deduplication", False)

		# create a new job with same type and site
		job_name = site.update_site_config({"host_name": f"https://{site.host_name}"})

		self.assertEqual(job_name.name, job.name)

	def test_get_similar_in_execution_job(self):
		site = create_test_site()
		site.update_site_config({"maintenance_mode": "1"})
		job = frappe.get_last_doc("Agent Job", {"job_type": "Update Site Configuration"})

		frappe.db.set_single_value("Press Settings", "disable_agent_job_deduplication", False)

		# check if similar job exists
		agent = Agent(site.server)
		in_execution_job = agent.get_similar_in_execution_job(
			job_type="Update Site Configuration",
			path=f"benches/{site.bench}/sites/{site.name}/config",
			bench=site.bench,
			site=site.name,
		)

		self.assertEqual(in_execution_job.name, job.name)

		frappe.db.set_single_value("Press Settings", "disable_agent_job_deduplication", True)


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestCancelJob(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_cancelling_a_finished_job_is_rejected(self):
		job = create_test_agent_job(job_type="Restore Site", status="Success", job_id=42)

		self.assertRaisesRegex(frappe.ValidationError, "job that is Success", job.cancel_job)

	def test_dashboard_cant_cancel_a_job_type_without_a_failure_path(self):
		job = create_test_agent_job(job_type="Migrate Site", status="Running", job_id=42)

		self.assertRaisesRegex(
			frappe.ValidationError,
			"Migrate Site jobs can't be cancelled",
			job.validate_dashboard_cancellation,
		)

	def test_dashboard_can_cancel_a_running_restore(self):
		job = create_test_agent_job(job_type="Restore Site", status="Running", job_id=42)

		job.validate_dashboard_cancellation()  # doesn't raise

	def test_dashboard_can_cancel_a_site_update_that_skipped_backups(self):
		job = create_test_agent_job(job_type="Update Site Migrate", status="Running", job_id=42)
		site_update = frappe.get_doc(
			doctype="Site Update",
			name="test-site-update-cancel",
			status="Running",
			update_job=job.name,
			skipped_backups=1,
		)
		site_update.db_insert()

		job.validate_dashboard_cancellation()  # doesn't raise


class TestCancelJobFromDashboard(FrappeTestCase):
	"""Two teams, each holding the Press User role and nothing else.

	A job always names a server, a bench sometimes and a site sometimes. The
	endpoint answers only to the team that owns the site the job belongs to.
	"""

	def setUp(self):
		self.team = create_test_press_admin_team()
		self.other_team = create_test_press_admin_team()
		self.mine = self.jobs_of(self.team)
		self.theirs = self.jobs_of(self.other_team)

	def tearDown(self):
		if hasattr(frappe.local, "request"):
			del frappe.local.request
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def sign_in_as(self, team):
		"""Put the request-scoped team in place the way `before_request` does."""
		frappe.set_user(team.user)
		before_request()

	def jobs_of(self, team) -> dict[str, AgentJob]:
		"""One running backup of each shape a job comes in."""
		bench = create_test_bench()
		frappe.db.set_value("Bench", bench.name, "team", team.name)
		site = create_test_site(bench=bench.name, team=team.name)

		def backup(**fields) -> AgentJob:
			job = create_test_agent_job(job_type="Backup Site", server=bench.server, job_id=42)
			job.db_set({"status": "Running", **fields})
			return job

		return {
			"server": backup(),
			"bench": backup(bench=bench.name),
			"site": backup(bench=bench.name, site=site.name),
		}

	def test_a_team_cancels_the_running_backup_of_its_own_site(self):
		self.sign_in_as(self.team)

		with patch.object(Agent, "cancel_job") as cancel_job:
			cancel_job_from_dashboard(self.mine["site"].name)

		cancel_job.assert_called_once_with(42)

	@responses.activate
	def test_a_dashboard_cancel_reaches_the_agent_and_records_the_team_user(self):
		"""The agent call runs as Administrator, and the comment names the caller."""
		job = self.mine["site"]
		responses.post(re.compile(rf".*/agent/jobs/{job.job_id}/cancel"), json={})
		self.sign_in_as(self.team)

		cancel_job_from_dashboard(job.name)

		self.assertEqual(len(responses.calls), 1)
		comment = frappe.get_last_doc("Comment", {"reference_name": job.name, "comment_type": "Info"})
		self.assertEqual((comment.content, comment.owner), ("Cancelled the job", self.team.user))

	def test_a_team_cannot_cancel_the_backup_of_another_teams_site(self):
		self.sign_in_as(self.team)

		with patch.object(Agent, "cancel_job") as cancel_job:
			self.assertRaisesRegex(
				frappe.PermissionError,
				"Not permitted",
				cancel_job_from_dashboard,
				self.theirs["site"].name,
			)

		cancel_job.assert_not_called()
		self.assertEqual(frappe.db.get_value("Agent Job", self.theirs["site"].name, "status"), "Running")

	def test_a_job_that_names_no_site_belongs_to_nobody(self):
		"""The endpoint asks the site who owns the job, so a job without one is
		refused to its own team as well."""
		self.sign_in_as(self.team)

		for shape in ("server", "bench"):
			for owner, jobs in (("mine", self.mine), ("theirs", self.theirs)):
				with self.subTest(shape=shape, owner=owner):
					with patch.object(Agent, "cancel_job") as cancel_job:
						self.assertRaises(frappe.PermissionError, cancel_job_from_dashboard, jobs[shape].name)

					cancel_job.assert_not_called()

	def test_a_team_cannot_cancel_a_job_type_that_has_no_failure_path(self):
		self.sign_in_as(self.team)
		self.mine["site"].db_set("job_type", "Migrate Site")

		with patch.object(Agent, "cancel_job") as cancel_job:
			self.assertRaisesRegex(
				frappe.ValidationError,
				"Migrate Site jobs can't be cancelled",
				cancel_job_from_dashboard,
				self.mine["site"].name,
			)

		cancel_job.assert_not_called()

	def test_an_operator_cancels_a_job_from_the_desk_form(self):
		"""The desk button calls `frm.call('cancel_job')`, so the method stays
		whitelisted. Only the dashboard route moved to the endpoint."""
		operator = frappe.mock("email")
		create_test_user(operator)
		frappe.set_user(operator)
		frappe.local.request = frappe._dict(method="POST", headers=frappe._dict())

		with patch.object(Agent, "cancel_job") as cancel_job:
			frappe_run_doc_method("cancel_job", dt="Agent Job", dn=self.mine["site"].name)

		cancel_job.assert_called_once_with(42)
		comment = frappe.get_last_doc("Comment", {"reference_name": self.mine["site"].name})
		self.assertEqual((comment.content, comment.owner), ("Cancelled the job", operator))

	def test_the_endpoint_refuses_a_name_that_is_not_a_string(self):
		"""`frappe.get_doc` reads a dict as a new document, and frappe validates
		the annotation only in a request."""
		self.sign_in_as(self.team)

		with patch.object(Agent, "cancel_job") as cancel_job:
			self.assertRaisesRegex(
				frappe.ValidationError,
				"must be a string",
				cancel_job_from_dashboard,
				{"status": "Running"},
			)

		cancel_job.assert_not_called()

	def test_a_team_reads_no_job_of_another_team(self):
		"""Agent Job grants a dashboard user nothing, so `get` refuses every shape."""
		from press.api.client import get

		self.sign_in_as(self.team)

		for shape, job in self.theirs.items():
			with self.subTest(shape=shape):
				self.assertRaises(frappe.PermissionError, get, "Agent Job", job.name)


class TestAgentJobNotifications(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	PKG_RESOURCES_TRACEBACK = (
		'  File "/home/frappe/frappe-bench/apps/frappe/frappe/__init__.py", line 1461, in get_module\n'
		'  File "/home/frappe/frappe-bench/apps/dummy_app/dummy_app/utils.py", line 6, in <module>\n'
		"    import razorpay\n"
		'  File "/home/frappe/frappe-bench/env/lib/python3.11/site-packages/razorpay/client.py", line 4, in <module>\n'
		"    import pkg_resources\n"
		"ModuleNotFoundError: No module named 'pkg_resources'"
	)

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_missing_pkg_resources_points_at_the_app_and_the_doc(self):
		site, bench = self.site_with_app("dummy_app", owned_by_site_team=False, newer_release=True)
		job = self.update_job(site, bench, self.PKG_RESOURCES_TRACEBACK)

		details = get_details(job, "", "")

		self.assertTrue(details["is_actionable"])
		self.assertEqual(details["title"], "Update failed because of the dummy_app app")
		self.assertIn("<code>pkg_resources</code>", details["message"])
		self.assertEqual(details["assistance_url"], DOC_URLS[JobErr.PKG_RESOURCES])

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_missing_pkg_resources_in_teams_own_app_points_at_the_same_doc(self):
		site, bench = self.site_with_app("dummy_app", newer_release=True)
		job = self.update_job(site, bench, self.PKG_RESOURCES_TRACEBACK)

		details = get_details(job, "", "")

		self.assertIn("<code>pkg_resources</code>", details["message"])
		self.assertEqual(details["assistance_url"], DOC_URLS[JobErr.PKG_RESOURCES])

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_missing_pkg_resources_gets_a_banner_even_when_the_app_is_on_its_latest_release(self):
		site, bench = self.site_with_app("dummy_app", owned_by_site_team=False)
		job = self.update_job(site, bench, self.PKG_RESOURCES_TRACEBACK)

		details = get_details(job, "", "")

		self.assertTrue(details["is_actionable"])
		self.assertEqual(details["assistance_url"], DOC_URLS[JobErr.PKG_RESOURCES])

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_known_traceback_wins_over_the_app_update_suggestion(self):
		site, bench = self.site_with_app("dummy_app", owned_by_site_team=False, newer_release=True)
		job = self.update_job(
			site,
			bench,
			'  File "/home/frappe/frappe-bench/apps/dummy_app/dummy_app/patches/fix_rates.py", line 12, in execute\n'
			"pymysql.err.OperationalError: (1118, 'Row size too large')",
		)

		details = get_details(job, "", "")

		self.assertEqual(details["title"], "Row size too large error")
		self.assertEqual(details["assistance_url"], DOC_URLS[JobErr.ROW_SIZE_TOO_LARGE])

	def test_missing_pkg_resources_on_a_job_without_bench_is_not_actionable(self):
		job = frappe.get_doc(
			{
				"doctype": "Agent Job",
				"job_type": "Update Agent",
				"server": "test.frappe.cloud",
				"traceback": "ImportError: Module import failed for Dropbox Settings, the DocType you're trying to open might be deleted.\nError: No module named 'pkg_resources'",
			}
		)

		details = get_details(job, "", "")

		self.assertFalse(details["is_actionable"])
		self.assertIsNone(details["assistance_url"])

	DISK_FULL_TRACEBACK = (
		"redis.exceptions.ResponseError: MISCONF Errors writing to the AOF file: No space left on device"
	)

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_disk_full_on_dedicated_server_links_the_disk_chart(self):
		job = self.restore_job(public=False)

		details = get_details(job, "", "")

		self.assertTrue(details["is_actionable"])
		self.assertEqual(details["title"], "Server disk full")
		self.assertIn(f"/dashboard/servers/{job.server}/analytics", details["message"])
		self.assertEqual(details["assistance_url"], DOC_URLS[JobErr.DISK_FULL])

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_disk_full_on_public_server_is_not_actionable(self):
		details = get_details(self.restore_job(public=True), "", "")

		self.assertFalse(details["is_actionable"])

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_disk_full_in_lowercase_from_docker_on_dedicated_server_is_actionable(self):
		job = self.new_bench_job(
			"docker: failed to register layer: write /home/frappe/frappe-bench/apps/frappe/setup.py:"
			" no space left on device"
		)
		frappe.db.set_value("Server", job.server, "public", False)

		details = get_details(job, "", "")

		self.assertTrue(details["is_actionable"])
		self.assertEqual(details["title"], "Server disk full")

	DOCKER_DISK_FULL_OUTPUT = (
		"docker: failed to register layer: write /home/frappe/frappe-bench/apps/frappe/setup.py:"
		" no space left on device"
	)

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_deploy_on_full_shared_server_suggests_another_shared_server(self):
		job = self.new_bench_job(self.DOCKER_DISK_FULL_OUTPUT)
		frappe.db.set_value("Server", job.server, "provider", "Hetzner")

		details = get_details(job, "", "")

		self.assertTrue(details["is_actionable"])
		self.assertEqual(details["title"], "Deploy failed because the shared server is out of disk space")
		self.assertIn("Move Site To Another Shared Server", details["message"])
		group = frappe.db.get_value("Bench", job.bench, "group")
		self.assertIn(f"/dashboard/groups/{group}/sites", details["message"])
		self.assertEqual(details["assistance_url"], DOC_URLS[JobErr.SHARED_SERVER_DISK_FULL])

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_deploy_on_full_aws_shared_server_is_not_actionable(self):
		job = self.new_bench_job(self.DOCKER_DISK_FULL_OUTPUT)
		frappe.db.set_value("Server", job.server, "provider", "AWS EC2")

		self.assertFalse(get_details(job, "", "")["is_actionable"])

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	@patch("press.press.doctype.agent_job.agent_job_notifications.frappe.db.commit", new=Mock())
	def test_deploy_on_full_shared_server_notifies_the_bench_team(self):
		job = self.new_bench_job(self.DOCKER_DISK_FULL_OUTPUT)
		frappe.db.set_value("Server", job.server, "provider", "Hetzner")

		send_job_failure_notification(job)

		notification = frappe.get_last_doc(
			"Press Notification", {"document_type": "Agent Job", "document_name": job.name}
		)
		self.assertEqual(notification.team, frappe.db.get_value("Bench", job.bench, "team"))
		self.assertTrue(notification.is_actionable)

	NODE_MODULES_OUTPUT = "cp: cannot stat 'sites/./assets/dummy_app/node_modules': No such file or directory"

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_committed_node_modules_symlink_tells_the_team_to_fix_the_app(self):
		details = get_details(self.new_bench_job(self.NODE_MODULES_OUTPUT), "", "")

		self.assertTrue(details["is_actionable"])
		self.assertEqual(details["title"], "New Bench failed because of the dummy_app app")
		self.assertIn("git rm --cached dummy_app/public/node_modules", details["message"])

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_node_modules_error_outside_new_bench_is_not_actionable(self):
		job = self.new_bench_job(self.NODE_MODULES_OUTPUT)
		job.job_type = "Rebuild Bench Assets"

		self.assertFalse(get_details(job, "", "")["is_actionable"])

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	@patch("press.press.doctype.agent_job.agent_job_notifications.frappe.db.commit", new=Mock())
	def test_new_bench_on_public_server_notifies_the_bench_team_of_a_broken_app(self):
		job = self.new_bench_job(self.NODE_MODULES_OUTPUT)

		send_job_failure_notification(job)

		notification = frappe.get_last_doc(
			"Press Notification", {"document_type": "Agent Job", "document_name": job.name}
		)
		self.assertEqual(notification.team, frappe.db.get_value("Bench", job.bench, "team"))
		self.assertTrue(notification.is_actionable)

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	@patch("press.press.doctype.agent_job.agent_job_notifications.frappe.db.commit", new=Mock())
	def test_new_bench_on_public_server_does_not_notify_of_an_unknown_error(self):
		job = self.new_bench_job("docker: Error response from daemon: pull access denied")

		send_job_failure_notification(job)

		self.assertFalse(
			frappe.db.exists("Press Notification", {"document_type": "Agent Job", "document_name": job.name})
		)

	def new_bench_job(self, output: str) -> AgentJob:
		bench = create_test_bench()
		frappe.db.set_value("Server", bench.server, "public", True)
		return frappe.get_doc(
			{
				"doctype": "Agent Job",
				"job_type": "New Bench",
				"request_path": "benches",
				"request_data": "{}",
				"bench": bench.name,
				"server_type": "Server",
				"server": bench.server,
				"status": "Failure",
				"output": output,
			}
		).insert(ignore_permissions=True)

	FOLDER_IN_BACKUPS_TRACEBACK = (
		'  File "apps/frappe/frappe/utils/backups.py", line 662, in delete_temp_backups\n'
		"    os.remove(this_file_path)\n"
		"IsADirectoryError: [Errno 21] Is a directory: './test.frappe.dev/private/backups/uom-night-20261102'"
	)

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_folder_in_backups_folder_names_the_folder_to_delete(self):
		details = get_details(self.backup_job(self.FOLDER_IN_BACKUPS_TRACEBACK), "", "")

		self.assertTrue(details["is_actionable"])
		self.assertEqual(details["title"], "Backup failed because of a folder in the backups folder")
		self.assertIn("<code>./test.frappe.dev/private/backups/uom-night-20261102</code>", details["message"])

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_folder_error_outside_backups_folder_is_not_actionable(self):
		traceback = "IsADirectoryError: [Errno 21] Is a directory: './test.frappe.dev/public/files/reports'"

		details = get_details(self.backup_job(traceback), "", "")

		self.assertFalse(details["is_actionable"])

	def backup_job(self, traceback: str) -> AgentJob:
		site = create_test_site()
		return frappe.get_doc(
			{
				"doctype": "Agent Job",
				"job_type": "Backup Site",
				"site": site.name,
				"server_type": "Server",
				"server": site.server,
				"traceback": traceback,
			}
		)

	def restore_job(self, public: bool) -> AgentJob:
		site = create_test_site()
		frappe.db.set_value("Server", site.server, "public", public)
		return frappe.get_doc(
			{
				"doctype": "Agent Job",
				"job_type": "Restore Site",
				"site": site.name,
				"server_type": "Server",
				"server": site.server,
				"traceback": self.DISK_FULL_TRACEBACK,
			}
		)

	def site_with_app(
		self, app_name: str, owned_by_site_team: bool = True, newer_release: bool = False
	) -> tuple[str, str]:
		"""Site on a bench that has app_name installed"""
		frappe_app = create_test_app()
		other_app = create_test_app(app_name, app_name.title())
		app_source = create_test_app_source(
			"Version 14", other_app, repository_url=f"https://github.com/dummy/{app_name}"
		)
		group = create_test_release_group(
			[frappe_app, other_app],
			app_sources=[create_test_app_source("Version 14", frappe_app).name, app_source.name],
		)
		bench = create_test_bench(group=group)

		if newer_release:
			create_test_app_release(app_source)

		site = create_test_site(bench=bench.name)
		if not owned_by_site_team:
			app_source.db_set("team", self.team_other_than(site.team))

		return site.name, bench.name

	def team_other_than(self, team: str) -> str:
		"""Reuse an existing team, creating one per test gets rate limited"""
		return frappe.db.get_value("Team", {"name": ("!=", team), "enabled": 1}, "name")

	def update_job(self, site: str, bench: str, traceback: str) -> AgentJob:
		return frappe.get_doc(
			{
				"doctype": "Agent Job",
				"job_type": "Update Site Migrate",
				"site": site,
				"bench": bench,
				"traceback": traceback,
			}
		)

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_update_failing_inside_teams_own_app_asks_them_to_debug_it(self):
		site, bench = self.site_with_app("dummy_app")
		job = self.update_job(
			site,
			bench,
			'  File "/home/frappe/frappe-bench/apps/frappe/frappe/modules/patch_handler.py", line 90, in execute\n'
			'  File "/home/frappe/frappe-bench/apps/dummy_app/dummy_app/patches/fix_rates.py", line 12, in execute\n'
			"KeyError: 'rate'",
		)

		details = get_details(job, "", "")

		self.assertTrue(details["is_actionable"])
		self.assertEqual(details["title"], "Update failed because of the dummy_app app")
		self.assertIn("failed inside your app <b>dummy_app</b>", details["message"])
		self.assertEqual(details["assistance_url"], DOC_URLS[JobErr.APP_DEBUG])

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_update_failing_inside_someone_elses_app_suggests_updating_it(self):
		site, bench = self.site_with_app("dummy_app", owned_by_site_team=False, newer_release=True)
		job = self.update_job(
			site,
			bench,
			'  File "/home/frappe/frappe-bench/apps/dummy_app/dummy_app/patches/fix_rates.py", line 12, in execute\n'
			"KeyError: 'rate'",
		)

		details = get_details(job, "", "")

		self.assertTrue(details["is_actionable"])
		self.assertEqual(details["title"], "Update failed because of the dummy_app app")
		self.assertIn("newer release of <b>dummy_app</b> is available", details["message"])
		self.assertEqual(details["assistance_url"], DOC_URLS[JobErr.APP_UPDATE])

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_error_raised_by_frappe_db_layer_blames_the_app_that_called_it(self):
		site, bench = self.site_with_app("dummy_app")
		job = self.update_job(
			site,
			bench,
			'  File "/home/frappe/frappe-bench/apps/frappe/frappe/modules/patch_handler.py", line 90, in execute\n'
			'  File "/home/frappe/frappe-bench/apps/dummy_app/dummy_app/patches/fix_rates.py", line 12, in execute\n'
			'  File "/home/frappe/frappe-bench/apps/frappe/frappe/database/database.py", line 230, in sql\n'
			"pymysql.err.OperationalError: (1054, \"Unknown column 'rate' in 'field list'\")",
		)

		details = get_details(job, "", "")

		self.assertEqual(details["title"], "Update failed because of the dummy_app app")
		self.assertEqual(details["assistance_url"], DOC_URLS[JobErr.APP_DEBUG])

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_traceback_with_only_frappe_frames_gets_no_banner(self):
		site, bench = self.site_with_app("dummy_app")
		job = self.update_job(
			site,
			bench,
			'  File "/home/frappe/frappe-bench/apps/frappe/frappe/migrate.py", line 120, in run\n'
			'  File "/home/frappe/frappe-bench/apps/frappe/frappe/database/database.py", line 230, in sql\n'
			"pymysql.err.OperationalError: (2013, 'Lost connection')",
		)

		details = get_details(job, "", "")

		self.assertFalse(details["is_actionable"])
		self.assertEqual(details["title"], "Site Migrate")

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_timed_out_update_does_not_blame_an_app_that_printed_a_warning(self):
		site, bench = self.site_with_app("dummy_app")
		job = self.update_job(
			site,
			bench,
			"rq.timeouts.JobTimeoutException: Task exceeded maximum timeout value (14400 seconds)",
		)
		job.output = (
			"/home/frappe/frappe-bench/apps/dummy_app/dummy_app/hooks.py:3: DeprecationWarning: old\n"
			"Executing dummy_app.patches.fix_rates"
		)

		details = get_details(job, "", "")

		self.assertFalse(details["is_actionable"])
		self.assertEqual(details["title"], "Site Migrate")

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_app_name_with_digits_is_not_skipped(self):
		site, bench = self.site_with_app("dummy_app2")
		job = self.update_job(
			site,
			bench,
			'  File "/home/frappe/frappe-bench/apps/frappe/frappe/modules/patch_handler.py", line 90, in execute\n'
			'  File "/home/frappe/frappe-bench/apps/dummy_app2/dummy_app2/patches/fix_rates.py", line 12, in execute\n'
			"KeyError: 'rate'",
		)

		details = get_details(job, "", "")

		self.assertEqual(details["title"], "Update failed because of the dummy_app2 app")
		self.assertEqual(details["assistance_url"], DOC_URLS[JobErr.APP_DEBUG])

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_someone_elses_app_already_on_latest_release_gets_no_banner(self):
		site, bench = self.site_with_app("dummy_app", owned_by_site_team=False)
		job = self.update_job(
			site,
			bench,
			'  File "/home/frappe/frappe-bench/apps/dummy_app/dummy_app/patches/fix_rates.py", line 12, in execute\n'
			"KeyError: 'rate'",
		)

		details = get_details(job, "", "")

		self.assertFalse(details["is_actionable"])
		self.assertIsNone(details["assistance_url"])

	QUEUED_JOBS_TRACEBACK = (
		"Traceback (most recent call last):\n"
		'  File "/home/frappe/agent/repo/agent/site.py", line 700, in wait_till_ready\n'
		"Exception: Site not ready for migration after 300s. Site might have lot of jobs in queue. Try again later."
		' Queued jobs: {"my_app.tasks.sync_orders": 12, "<b>bad</b>": 1}'
	)

	def queued_jobs_job(self, traceback: str) -> AgentJob:
		return frappe.get_doc(
			{"doctype": "Agent Job", "job_type": "Update Site Migrate", "traceback": traceback}
		)

	def test_queued_jobs_error_lists_the_jobs_that_blocked_the_update(self):
		details = get_details(self.queued_jobs_job(self.QUEUED_JOBS_TRACEBACK), "", "")

		self.assertTrue(details["is_actionable"])
		self.assertEqual(details["title"], "High number of queued jobs")
		self.assertIn(
			'<li><code class="break-all">my_app.tasks.sync_orders</code> (12 jobs)</li>', details["message"]
		)
		self.assertIn('<li><code class="break-all">&lt;b&gt;bad&lt;/b&gt;</code></li>', details["message"])

	def test_queued_jobs_error_from_an_older_agent_keeps_the_generic_message(self):
		traceback = self.QUEUED_JOBS_TRACEBACK.split(" Queued jobs:")[0]

		details = get_details(self.queued_jobs_job(traceback), "", "")

		self.assertTrue(details["is_actionable"])
		self.assertNotIn("<ul", details["message"])
		self.assertIn("<b>deactivate</b>", details["message"])


class TestAgentJobOutputRedaction(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_creation_log_leaves_out_the_request_that_carries_passwords(self):
		job = frappe.new_doc("Agent Job")
		job.job_type = "Create User"
		job.request_data = json.dumps({"mariadb_root_password": "fake-root-password"})
		job.request_files = json.dumps({"config": "fake-file-secret"})
		cache = Mock()

		with patch("press.press.doctype.agent_job.agent_job.frappe.cache", return_value=cache):
			job.log_creation()

		logged = cache.rpush.call_args.args[1]
		self.assertNotIn("fake-root-password", logged)
		self.assertNotIn("fake-file-secret", logged)
		self.assertEqual(json.loads(logged)["job"]["job_type"], "Create User")

	def test_masks_password_attribute_in_traceback_variables(self):
		text = "self = BackupGenerator(db_name='_db1', password='fake-db-password', user='_db1')"

		redacted = redact_secrets(text)

		self.assertNotIn("fake-db-password", redacted)
		self.assertIn("password='********'", redacted)
		self.assertIn("db_name='_db1'", redacted)

	def test_masks_command_line_and_json_secrets(self):
		self.assertEqual(
			redact_secrets("docker login -u frappe -p ghp_token123 registry.frappe.cloud"),
			"docker login -u frappe -p ******** registry.frappe.cloud",
		)
		self.assertEqual(redact_secrets('{"db_password": "xyz"}'), '{"db_password": "********"}')
		self.assertEqual(
			redact_secrets("aws_secret_access_key=AKIA1 x=1"), "aws_secret_access_key=******** x=1"
		)

	def test_masks_mysql_attached_password_and_password_flags(self):
		self.assertEqual(
			redact_secrets("mariadb -h db -P 3306 -u _db1 -pfakevalue _db1 -e 'select 1'"),
			"mariadb -h db -P 3306 -u _db1 -p******** _db1 -e 'select 1'",
		)
		self.assertEqual(
			redact_secrets("bench restore --mariadb-root-password fakeroot --admin-password fakeadmin"),
			"bench restore --mariadb-root-password ******** --admin-password ********",
		)

	def test_masks_list_command_and_keeps_list_without_secrets(self):
		self.assertEqual(
			redact_secrets(["docker", "login", "-u", "frappe", "-p", "fakevalue", "registry.frappe.cloud"]),
			"docker login -u frappe -p ******** registry.frappe.cloud",
		)
		self.assertEqual(redact_secrets(["ls", "-la"]), ["ls", "-la"])

	def test_masks_credentials_in_url_and_keeps_commit_hash(self):
		self.assertEqual(
			redact_secrets(
				"hash 6c876ea06963ec90ffbc0673e65b48328680fdd8: https://x-access-token:ghs_abc@github.com/a/b"  # pragma: allowlist secret
			),
			"hash 6c876ea06963ec90ffbc0673e65b48328680fdd8: https://********@github.com/a/b",
		)

	def test_keeps_text_without_secret_values(self):
		for text in (
			"Access denied for user 'u'@'h' (using password: YES)",
			"Password reset email sent",
			"docker login --password-stdin registry.frappe.cloud",
			"mysqldump -u root -p --all-databases",
			"ssh -p 22 host && docker run -p 3306:6033 image",
			"primary_key=name keyword=value",
		):
			self.assertEqual(redact_secrets(text), text)

	def test_update_job_stores_redacted_output_traceback_and_data(self):
		job = create_test_agent_job(status="Running")

		update_job(
			job.name,
			{
				"start": None,
				"end": None,
				"duration": None,
				"status": "Failure",
				"data": {
					"output": "password='leaked-output'",  # pragma: allowlist secret
					"traceback": "self = Conn(password='leaked-traceback')",
					"result": {"token": "kept-for-callbacks"},
				},
			},
		)

		job.reload()
		for field in ("output", "traceback", "data"):
			self.assertNotIn("leaked", job.get(field))
		self.assertIn("kept-for-callbacks", job.data)

	def test_update_step_stores_redacted_output(self):
		step = {
			"start": None,
			"end": None,
			"duration": None,
			"status": "Failure",
			"data": {
				"output": "--password=leaked",
				"traceback": "token: leaked",
				"command": "docker login -u frappe -p leaked registry.frappe.cloud",
			},
		}

		with patch("press.press.doctype.agent_job.agent_job.frappe.db.set_value") as set_value:
			update_step("step-name", step)

		values = set_value.call_args.args[2]
		for field in ("output", "traceback", "data"):
			self.assertNotIn("leaked", values[field])

	def test_update_step_redacts_commands_nested_under_table_results_and_keeps_structure(self):
		table_result = {
			"command": "mysqldump -h db -P 3306 -u _db1 -pleaked _db1 tabUser",
			"output": "",
			"returncode": 0,
		}
		step = {
			"start": None,
			"end": None,
			"duration": None,
			"status": "Success",
			"data": {
				"tables": {"tabUser": table_result},
				"restored": [{"command": ["mariadb", "-P", 3306, "-u", "_db1", "-pleaked"]}],
				"command": ["mysqldump", "-P", 3306, "-pleaked"],
			},
		}

		with patch("press.press.doctype.agent_job.agent_job.frappe.db.set_value") as set_value:
			update_step("step-name", step)

		stored = set_value.call_args.args[2]["data"]
		self.assertNotIn("leaked", stored)
		data = json.loads(stored)
		self.assertEqual(
			data["tables"]["tabUser"]["command"],
			"mysqldump -h db -P 3306 -u _db1 -p******** _db1 tabUser",
		)
		self.assertEqual(data["tables"]["tabUser"]["returncode"], 0)
		self.assertEqual(data["command"], "mysqldump -P 3306 -p********")
