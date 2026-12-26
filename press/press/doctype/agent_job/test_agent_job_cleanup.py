# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from unittest.mock import Mock, patch

import frappe
from frappe.database.database import Database
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, now_datetime

from press.press.doctype.agent_job import agent_job_cleanup
from press.press.doctype.agent_job.agent_job_cleanup import (
	delete_agent_jobs_for_archived_benches,
	delete_old_binlog_purge_jobs,
	delete_old_cleanup_unused_files_jobs,
	delete_old_database_schema_jobs,
	delete_site_updates_for_archived_sites,
)
from press.press.doctype.agent_job.test_agent_job import create_test_agent_job
from press.press.doctype.site.test_site import create_test_bench, create_test_site


def create_job(job_type="Force Remove Zombie Benches", **values) -> str:
	job = create_test_agent_job(job_type=job_type)
	frappe.get_doc(
		{"doctype": "Agent Job Step", "agent_job": job.name, "step_name": "Step", "status": "Success"}
	).insert(ignore_permissions=True)
	if values:
		frappe.db.set_value("Agent Job", job.name, values, update_modified=False)
	return job.name


def archive(doctype: str, name: str, months_ago: int):
	modified = add_to_date(now_datetime(), months=-months_ago)
	frappe.db.set_value(doctype, name, {"status": "Archived", "modified": modified}, update_modified=False)


def job_exists(job: str) -> bool:
	return bool(frappe.db.exists("Agent Job", job) or frappe.db.exists("Agent Job Step", {"agent_job": job}))


@patch.object(Database, "commit", Mock())
class TestAgentJobCleanup(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_deletes_only_old_cleanup_unused_files_jobs(self):
		old = create_job("Cleanup Unused Files", creation=add_to_date(now_datetime(), days=-6))
		recent = create_job("Cleanup Unused Files", creation=add_to_date(now_datetime(), days=-4))
		other = create_job(creation=add_to_date(now_datetime(), days=-6))

		delete_old_cleanup_unused_files_jobs()

		self.assertFalse(job_exists(old))
		self.assertTrue(job_exists(recent))
		self.assertTrue(job_exists(other))

	def test_deletes_finished_database_schema_jobs_older_than_two_weeks(self):
		old = {"creation": add_to_date(now_datetime(), days=-15)}
		recent = {"creation": add_to_date(now_datetime(), days=-13)}
		job_type = "Fetch Database Table Schema"
		finished = [
			create_job(job_type, status=status, **old)
			for status in ("Success", "Failure", "Delivery Failure")
		]
		running = create_job(job_type, status="Running", **old)
		recent_job = create_job(job_type, status="Success", **recent)
		other = create_job(status="Success", **old)

		delete_old_database_schema_jobs()

		for job in finished:
			self.assertFalse(job_exists(job))
		for job in (running, recent_job, other):
			self.assertTrue(job_exists(job))

	def test_deletes_only_old_successful_binlog_purge_jobs(self):
		job_type = "Purge Binlogs By Size Limit"
		old = {"creation": add_to_date(now_datetime(), days=-15)}
		successful = create_job(job_type, status="Success", **old)
		failed = create_job(job_type, status="Failure", **old)
		recent = create_job(job_type, status="Success", creation=add_to_date(now_datetime(), days=-13))

		delete_old_binlog_purge_jobs()

		self.assertFalse(job_exists(successful))
		self.assertTrue(job_exists(failed))
		self.assertTrue(job_exists(recent))

	@patch.object(agent_job_cleanup, "DATABASE_SCHEMA_LIMIT", 3)
	@patch.object(agent_job_cleanup, "DATABASE_SCHEMA_BATCH", 2)
	def test_one_run_deletes_the_oldest_schema_jobs_up_to_the_limit_in_batches(self):
		# Years ago, so that jobs already on the test site are never older
		jobs = [
			create_job(
				"Fetch Database Table Schema",
				status="Success",
				creation=add_to_date(now_datetime(), years=-20, days=day),
			)
			for day in range(4)
		]

		with patch.object(
			agent_job_cleanup, "delete_agent_jobs", wraps=agent_job_cleanup.delete_agent_jobs
		) as delete:
			delete_old_database_schema_jobs()

		self.assertEqual([len(call.args[0]) for call in delete.call_args_list], [2, 1])
		self.assertEqual([job_exists(job) for job in jobs], [False, False, False, True])

	def test_deletes_bench_jobs_of_benches_archived_long_ago(self):
		old_bench = create_test_bench()
		recent_bench = create_test_bench()
		site = create_test_site(bench=old_bench.name)
		archive("Bench", old_bench.name, months_ago=4)
		archive("Bench", recent_bench.name, months_ago=2)
		bench_job = create_job(bench=old_bench.name)
		site_job = create_job(bench=old_bench.name, site=site.name)
		recent_job = create_job(bench=recent_bench.name)

		delete_agent_jobs_for_archived_benches()

		self.assertFalse(job_exists(bench_job))
		self.assertTrue(job_exists(site_job))
		self.assertTrue(job_exists(recent_job))

	def test_deletes_site_updates_of_sites_archived_long_ago(self):
		old_site = create_test_site()
		recent_site = create_test_site()
		archive("Site", old_site.name, months_ago=4)
		archive("Site", recent_site.name, months_ago=2)
		update_job, recover_job = create_job(), create_job()
		old_update = self.create_site_update(old_site.name, update_job, recover_job)
		update_without_job = self.create_site_update(old_site.name)
		recent_update = self.create_site_update(recent_site.name, create_job())

		delete_site_updates_for_archived_sites()

		self.assertFalse(frappe.db.exists("Site Update", old_update))
		self.assertFalse(frappe.db.exists("Site Update", update_without_job))
		self.assertFalse(job_exists(update_job))
		self.assertFalse(job_exists(recover_job))
		self.assertTrue(frappe.db.exists("Site Update", recent_update))

	def create_site_update(self, site: str, update_job: str | None = None, recover_job: str | None = None):
		# db_insert skips validation, which would start a real update
		update = frappe.new_doc("Site Update")
		update.update(
			{
				"name": frappe.generate_hash(length=10),
				"site": site,
				"update_job": update_job,
				"recover_job": recover_job,
			}
		)
		update.db_insert()
		return update.name
