# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from __future__ import annotations

import json
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, now_datetime

from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.remote_file.remote_file import poll_file_statuses_from_bucket
from press.press.doctype.remote_file.test_remote_file import create_test_remote_file
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.site_backup_download_request.dashboard import create_request, get_requests
from press.press.doctype.site_backup_download_request.site_backup_download_request import (
	ARCHIVE_LIFETIME_DAYS,
	expire_requests,
	get_manifests,
)
from press.press.doctype.team.test_team import create_test_team

BUCKET = "backups.test"
AUTH = {"ACCESS_KEY": "a", "SECRET_KEY": "s", "REGION": "ap-south-1", "PROVIDER": "AWS S3"}
MODULE = "press.press.doctype.site_backup_download_request.site_backup_download_request"


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
@patch("press.press.doctype.backup_bucket.backup_bucket.get_bucket_auth", new=Mock(return_value=AUTH))
class TestSiteBackupDownloadRequest(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.site = create_test_site()
		frappe.db.set_value("Server", self.site.server, "enable_backup_download_requests", 1)

	def tearDown(self):
		frappe.db.rollback()
		super().tearDown()

	def remote_file(self, name: str) -> str:
		path = f"{self.site.name}/2026-12-14/20261214_020000-site-{name}"
		return create_test_remote_file(self.site.name, file_path=path, bucket=BUCKET).name

	def replicate_bucket(self):
		frappe.get_doc(
			{
				"doctype": "Backup Bucket",
				"bucket_name": BUCKET,
				"provider": "AWS S3",
				"region": "me-south-1",
				"replication_enabled": 1,
				"replication_bucket": "replica.backups.test",
				"replication_region": "ap-south-1",
			}
		).insert(ignore_permissions=True)

	def create_backup(self, manifests: bool = True) -> str:
		suffix = ".manifest.jsonl.gz" if manifests else ".tar"
		backup = frappe.get_doc(
			{
				"doctype": "Site Backup",
				"site": self.site.name,
				"status": "Success",
				"offsite": 1,
				"with_files": 1,
				"remote_database_file": self.remote_file("database.sql.gz"),
				"remote_config_file": self.remote_file("site_config_backup.json"),
				"remote_public_file": self.remote_file(f"files{suffix}"),
				"remote_private_file": self.remote_file(f"private-files{suffix}"),
			}
		)
		backup.flags.skip_backup_after_insert = True
		return backup.insert(ignore_permissions=True).name

	def finish_job(self, request_name: str, status: str = "Success", data: dict | None = None):
		request = frappe.get_doc("Site Backup Download Request", request_name)
		job = frappe.get_doc("Agent Job", request.agent_job)
		result = data or {"public": {"size": 4096}, "private": {"size": 8192}}
		job.db_set({"status": status, "data": json.dumps(result)})
		request.process_job_update(job)
		return frappe.get_doc("Site Backup Download Request", request_name)

	def ready_request(self):
		with patch("frappe.sendmail"):
			return self.finish_job(create_request(self.site.name, self.create_backup()))

	def test_manifests_are_read_from_the_backup_file_fields(self):
		self.assertEqual(set(get_manifests(self.create_backup())), {"public", "private"})
		self.assertEqual(get_manifests(self.create_backup(manifests=False)), {})

	def test_request_builds_both_archives_on_the_site_server(self):
		request = frappe.get_doc(
			"Site Backup Download Request", create_request(self.site.name, self.create_backup())
		)

		self.assertEqual(request.status, "Preparing")
		# Named like the backup's own files, so the download looks like any other backup
		prefix = f"downloads/{self.site.name}/{request.name}"
		self.assertEqual(request.public_file_path, f"{prefix}/20261214_020000-site-files.tar")
		self.assertEqual(request.private_file_path, f"{prefix}/20261214_020000-site-private-files.tar")
		job = frappe.get_doc("Agent Job", request.agent_job)
		self.assertEqual((job.job_type, job.server), ("Prepare Backup Download", self.site.server))
		archives = {a["name"]: a for a in json.loads(job.request_data)["archives"]}
		self.assertTrue(archives["public"]["manifest"]["key"].endswith("-files.manifest.jsonl.gz"))
		self.assertEqual(
			archives["private"]["destination"], {"bucket": BUCKET, "key": request.private_file_path}
		)

	def test_replicated_bucket_is_read_and_written_at_the_replica(self):
		self.replicate_bucket()
		name = create_request(self.site.name, self.create_backup())

		request = frappe.get_doc("Site Backup Download Request", name)
		archives = json.loads(frappe.db.get_value("Agent Job", request.agent_job, "request_data"))["archives"]
		self.assertEqual(request.bucket, BUCKET)
		for archive in archives:
			self.assertEqual(archive["manifest"]["bucket"], "replica.backups.test")
			self.assertEqual(archive["destination"]["bucket"], "replica.backups.test")

	def test_open_request_for_the_backup_is_reused(self):
		backup = self.create_backup()

		self.assertEqual(create_request(self.site.name, backup), create_request(self.site.name, backup))

	def test_server_builds_one_request_at_a_time(self):
		first = create_request(self.site.name, self.create_backup())
		second = create_request(self.site.name, self.create_backup())

		self.assertEqual(frappe.db.get_value("Site Backup Download Request", second, "status"), "Pending")
		with patch("frappe.sendmail"):
			self.finish_job(first)
		self.assertEqual(frappe.db.get_value("Site Backup Download Request", second, "status"), "Preparing")

	def test_successful_job_keeps_the_archives_for_three_days(self):
		request = create_request(self.site.name, self.create_backup())
		# Administrator gets no email, so a real user asks
		requester = create_test_team().user
		frappe.db.set_value("Site Backup Download Request", request, "requested_by", requester)

		with patch("frappe.sendmail") as sendmail:
			request = self.finish_job(request)

		self.assertEqual(request.status, "Ready")
		self.assertEqual((request.public_file_size, request.private_file_size), ("4096", "8192"))
		self.assertEqual(request.expires_on, add_to_date(request.ready_on, days=ARCHIVE_LIFETIME_DAYS))
		sendmail.assert_called_once()

	def test_failed_job_marks_the_request_failed(self):
		request = self.finish_job(create_request(self.site.name, self.create_backup()), status="Failure")

		self.assertEqual(request.status, "Failed")
		self.assertTrue(request.error)

	def test_backup_with_tar_files_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			create_request(self.site.name, self.create_backup(manifests=False))

	def test_server_without_the_flag_is_refused(self):
		frappe.db.set_value("Server", self.site.server, "enable_backup_download_requests", 0)

		with self.assertRaisesRegex(frappe.ValidationError, "can't be prepared"):
			create_request(self.site.name, self.create_backup())

	def test_backup_of_another_site_is_refused(self):
		backup = self.create_backup()

		with self.assertRaises(frappe.ValidationError):
			create_request(create_test_site().name, backup)

	def test_expired_request_is_marked_and_its_archives_deleted(self):
		request = self.ready_request()
		request.db_set("expires_on", add_to_date(now_datetime(), minutes=-1))

		# expire_requests commits, which would keep this test's site for later tests
		with patch("frappe.enqueue_doc") as enqueue_doc, patch.object(frappe.db, "commit"):
			expire_requests()

		self.assertEqual(frappe.db.get_value(request.doctype, request.name, "status"), "Expired")
		self.assertEqual(enqueue_doc.call_args.args[2], "delete_archives")

	def test_delete_archives_removes_both_objects(self):
		request = self.ready_request()

		with patch(f"{MODULE}.get_read_client") as get_read_client:
			request.delete_archives()

		delete = get_read_client.return_value.delete_objects.call_args.kwargs
		keys = {o["Key"] for o in delete["Delete"]["Objects"]}
		self.assertEqual(keys, {request.public_file_path, request.private_file_path})

	def test_download_link_is_refused_once_expired(self):
		request = self.ready_request()
		request.db_set("expires_on", add_to_date(now_datetime(), minutes=-1))

		with self.assertRaises(frappe.ValidationError):
			request.get_download_link("public")

	def test_tab_shows_the_newest_open_request_and_history_shows_all(self):
		expired = self.ready_request()
		expired.db_set("status", "Expired")
		open_request = create_request(self.site.name, self.create_backup())

		tab = get_requests(self.site.name)
		history = get_requests(self.site.name, history=True)

		self.assertEqual([r.name for r in tab["requests"]], [open_request])
		self.assertEqual({r.name for r in history["requests"]}, {open_request, expired.name})
		self.assertEqual(tab["total"], 2)
		self.assertTrue(tab["requests"][0].has_database and tab["requests"][0].has_public)

	def test_database_is_not_offered_once_its_file_is_gone(self):
		backup = self.create_backup()
		create_request(self.site.name, backup)
		database_file = frappe.db.get_value("Site Backup", backup, "remote_database_file")
		frappe.db.set_value("Remote File", database_file, "status", "Unavailable")

		request = get_requests(self.site.name)["requests"][0]

		self.assertFalse(request.has_database)
		self.assertTrue(request.has_config)


class TestOrphanSweepSkipsDownloads(FrappeTestCase):
	def test_sweep_keeps_prepared_downloads(self):
		keys = ["downloads/site.test/abc-files.tar", "site.test/2026-12-14/orphan.tar"]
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
