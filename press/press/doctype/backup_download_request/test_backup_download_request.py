# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from __future__ import annotations

import json
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, now_datetime

from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.backup_download_request.backup_download_request import (
	ARCHIVE_LIFETIME_DAYS,
	create_request,
	expire_requests,
	get_requests_for_dashboard,
)
from press.press.doctype.remote_file.remote_file import poll_file_statuses_from_bucket
from press.press.doctype.remote_file.test_remote_file import create_test_remote_file
from press.press.doctype.site.test_site import create_test_site

BUCKET = "backups.test"
AUTH = {"ACCESS_KEY": "a", "SECRET_KEY": "s", "REGION": "ap-south-1", "PROVIDER": "AWS S3"}


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
@patch("press.press.doctype.backup_bucket.backup_bucket.get_bucket_auth", new=Mock(return_value=AUTH))
class TestBackupDownloadRequest(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.site = create_test_site()

	def tearDown(self):
		frappe.db.rollback()
		super().tearDown()

	def create_backup(self, with_manifests: bool = True) -> str:
		backup = {"doctype": "Site Backup", "site": self.site.name, "status": "Success", "offsite": 1}
		if with_manifests:
			for folder in ("public", "private"):
				backup[f"remote_{folder}_manifest"] = create_test_remote_file(
					self.site.name, file_path=f"{self.site.name}/manifests/{folder}.jsonl.gz", bucket=BUCKET
				).name
		doc = frappe.get_doc(backup)
		doc.flags.skip_backup_after_insert = True
		return doc.insert(ignore_permissions=True).name

	def finish_job(self, request_name: str, status: str = "Success", data: dict | None = None):
		request = frappe.get_doc("Backup Download Request", request_name)
		job = frappe.get_doc("Agent Job", request.agent_job)
		job.db_set({"status": status, "data": json.dumps(data or {"size": 4096})})
		request.process_job_update(job)
		return frappe.get_doc("Backup Download Request", request_name)

	def test_request_hands_the_manifest_to_the_site_server(self):
		backup = self.create_backup()

		request = frappe.get_doc("Backup Download Request", create_request(self.site.name, backup, "Public"))

		self.assertEqual(request.status, "Preparing")
		self.assertEqual(request.server, self.site.server)
		self.assertTrue(request.file_path.startswith(f"downloads/{self.site.name}/"))
		job = frappe.get_doc("Agent Job", request.agent_job)
		self.assertEqual(job.job_type, "Prepare Backup Download")
		self.assertEqual(job.server, self.site.server)
		data = json.loads(job.request_data)
		self.assertEqual(
			data["manifest"], {"bucket": BUCKET, "key": f"{self.site.name}/manifests/public.jsonl.gz"}
		)
		self.assertEqual(data["destination"], {"bucket": BUCKET, "key": request.file_path})

	def test_open_request_is_reused(self):
		backup = self.create_backup()

		first = create_request(self.site.name, backup, "Public")

		self.assertEqual(create_request(self.site.name, backup, "Public"), first)
		self.assertNotEqual(create_request(self.site.name, backup, "Private"), first)

	def test_server_builds_one_archive_at_a_time(self):
		backup = self.create_backup()
		first = create_request(self.site.name, backup, "Public")
		second = create_request(self.site.name, backup, "Private")

		self.assertEqual(frappe.db.get_value("Backup Download Request", second, "status"), "Pending")

		self.finish_job(first)

		self.assertEqual(frappe.db.get_value("Backup Download Request", second, "status"), "Preparing")

	def test_successful_job_makes_the_archive_ready_for_three_days(self):
		request = create_request(self.site.name, self.create_backup(), "Public")

		with patch("frappe.sendmail") as sendmail:
			request = self.finish_job(request, data={"size": 123456})

		self.assertEqual(request.status, "Ready")
		self.assertEqual(request.file_size, "123456")
		self.assertEqual(request.expires_on, add_to_date(request.ready_on, days=ARCHIVE_LIFETIME_DAYS))
		sendmail.assert_called_once()

	def test_failed_job_marks_the_request_failed(self):
		request = create_request(self.site.name, self.create_backup(), "Public")

		request = self.finish_job(request, status="Failure")

		self.assertEqual(request.status, "Failed")
		self.assertTrue(request.error)

	def test_backup_without_manifest_is_refused(self):
		backup = self.create_backup(with_manifests=False)

		with self.assertRaises(frappe.ValidationError):
			create_request(self.site.name, backup, "Public")

	def test_backup_of_another_site_is_refused(self):
		backup = self.create_backup()
		other_site = create_test_site()

		with self.assertRaises(frappe.ValidationError):
			create_request(other_site.name, backup, "Public")

	def test_expired_archive_is_marked_and_deleted(self):
		with patch("frappe.sendmail"):
			request = self.finish_job(create_request(self.site.name, self.create_backup(), "Public"))
		request.db_set("expires_on", add_to_date(now_datetime(), minutes=-1))

		with patch("frappe.enqueue_doc") as enqueue_doc:
			expire_requests()

		self.assertEqual(frappe.db.get_value("Backup Download Request", request.name, "status"), "Expired")
		enqueue_doc.assert_called_once()
		self.assertEqual(enqueue_doc.call_args.args[2], "delete_archive")

	def test_delete_archive_removes_the_object(self):
		request = frappe.get_doc(
			"Backup Download Request", create_request(self.site.name, self.create_backup(), "Public")
		)

		path = "press.press.doctype.backup_download_request.backup_download_request.get_bucket_client"
		with patch(path) as get_bucket_client:
			request.delete_archive()

		get_bucket_client.return_value.delete_object.assert_called_once_with(
			Bucket=BUCKET, Key=request.file_path
		)

	def test_download_link_is_refused_once_expired(self):
		with patch("frappe.sendmail"):
			request = self.finish_job(create_request(self.site.name, self.create_backup(), "Public"))
		request.db_set("expires_on", add_to_date(now_datetime(), minutes=-1))

		with self.assertRaises(frappe.ValidationError):
			request.get_download_link()

	def test_dashboard_lists_active_requests_with_the_backup_time(self):
		backup = self.create_backup()
		create_request(self.site.name, backup, "Public")

		requests = get_requests_for_dashboard(self.site.name)

		self.assertEqual(len(requests), 1)
		self.assertEqual(requests[0].status, "Preparing")
		self.assertEqual(requests[0].backup_on, frappe.db.get_value("Site Backup", backup, "creation"))


class TestOrphanSweepSkipsDownloads(FrappeTestCase):
	def test_sweep_keeps_prepared_downloads(self):
		keys = ["downloads/site.test/abc-public-files.tar", "site.test/2026-12-14/orphan.tar"]
		bucket = Mock()
		bucket.objects.all.return_value = [Mock(key=key) for key in keys]
		s3 = Mock()
		s3.Bucket.return_value = bucket

		module = "press.press.doctype.remote_file.remote_file"
		with patch(f"{module}.resource", return_value=s3), patch(f"{module}.delete_s3_files") as delete:
			poll_file_statuses_from_bucket(
				{"name": "sweep.test", "region": "ap-south-1", "access_key_id": "a", "secret_access_key": "s"}
			)

		self.assertEqual(delete.call_args.args[0], {"sweep.test": ["site.test/2026-12-14/orphan.tar"]})
