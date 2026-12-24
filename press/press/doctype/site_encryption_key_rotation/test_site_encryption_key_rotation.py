# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from __future__ import annotations

import json
from unittest.mock import Mock, patch

import frappe
from cryptography.fernet import Fernet
from frappe.tests.utils import FrappeTestCase

from press.exceptions import SiteUpdateInProgress
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.agent_job.test_agent_job import create_test_agent_job
from press.press.doctype.site.site import Site
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.site_encryption_key_rotation.site_encryption_key_rotation import (
	has_running_rotation,
	process_rotate_encryption_key_job_update,
)


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestSiteEncryptionKeyRotation(FrappeTestCase):
	def setUp(self):
		self.site = create_test_site("rotateencryptionkey")
		self.old_key, self.new_key = (Fernet.generate_key().decode() for _ in range(2))
		self.site.set_encryption_keys({"encryption_key": self.old_key})
		frappe.db.set_value("Agent Job", {"site": self.site.name}, "status", "Success")
		self.server_config = {"encryption_key": self.old_key, "backup_encryption_key": self.old_key}
		fetch_info = patch.object(Site, "fetch_info", new=lambda *_, **__: {"config": self.server_config})
		fetch_info.start()
		self.addCleanup(fetch_info.stop)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def start_rotation(self):
		self.site.rotate_encryption_key()
		return frappe.get_last_doc("Site Encryption Key Rotation", {"site": self.site.name})

	def update_job(self, rotation, status: str, job_id: int = 1):
		job = frappe.get_doc("Agent Job", rotation.agent_job)
		job.db_set({"status": status, "job_id": job_id})
		process_rotate_encryption_key_job_update(job)
		self.site.reload()
		rotation.reload()

	def saved_key(self) -> str:
		return json.loads(self.site.config)["encryption_key"]

	def create_config_job(self, status: str):
		job = create_test_agent_job("Update Site Configuration", server=self.site.server, status=status)
		request = json.dumps({"config": {"encryption_key": self.old_key}, "remove": []})
		job.db_set({"site": self.site.name, "request_data": request})
		return job

	def test_rotation_saves_the_old_keys_and_sends_no_key_to_the_agent(self):
		rotation = self.start_rotation()

		self.assertEqual(rotation.get_password("old_encryption_key"), self.old_key)
		self.assertEqual(rotation.get_password("old_backup_encryption_key"), self.old_key)
		self.assertEqual(self.site.status, "Pending")
		job = frappe.get_doc("Agent Job", rotation.agent_job)
		self.assertEqual(
			job.request_path, f"benches/{self.site.bench}/sites/{self.site.name}/encryption-key/rotate"
		)
		self.assertEqual(json.loads(job.request_data), {})

	def test_finished_rotation_saves_the_new_key_and_releases_the_site(self):
		rotation = self.start_rotation()
		self.update_job(rotation, "Running")
		self.assertEqual(self.site.status, "Updating")

		self.server_config["encryption_key"] = self.new_key
		self.update_job(rotation, "Success")

		self.assertEqual(self.saved_key(), self.new_key)
		self.assertEqual(self.site.status, "Active")
		self.assertEqual(rotation.status, "Success")

	def test_failed_rotation_saves_the_key_that_is_on_the_server(self):
		rotation = self.start_rotation()
		self.server_config["encryption_key"] = self.new_key
		self.update_job(rotation, "Failure")

		self.assertEqual(self.saved_key(), self.new_key)
		self.assertEqual(self.site.status, "Active")
		self.assertEqual(rotation.status, "Failure")

	def test_site_that_the_agent_left_in_maintenance_mode_is_broken(self):
		rotation = self.start_rotation()
		self.server_config["maintenance_mode"] = 1
		self.update_job(rotation, "Failure")

		self.assertEqual(self.site.status, "Broken")

	def test_deactivated_site_stays_inactive_after_a_rotation(self):
		self.site.db_set("status", "Inactive")
		self.server_config["maintenance_mode"] = 1
		rotation = self.start_rotation()
		self.update_job(rotation, "Success")

		self.assertEqual(self.site.status, "Inactive")

	def test_backup_is_refused_until_the_rotation_is_finished(self):
		rotation = self.start_rotation()
		self.assertRaisesRegex(SiteUpdateInProgress, "is being rotated", self.site.backup)
		self.assertRaises(SiteUpdateInProgress, self.site.backup, force=True)

		self.update_job(rotation, "Success")
		self.assertTrue(self.site.backup().name)

	def test_undelivered_rotation_releases_the_site_without_reading_its_config(self):
		rotation = self.start_rotation()
		with patch.object(Site, "fetch_info", side_effect=AssertionError("Must not be called")):
			self.update_job(rotation, "Delivery Failure", job_id=0)

		self.assertEqual(self.saved_key(), self.old_key)
		self.assertEqual(self.site.status, "Active")

	def test_config_updates_leave_out_the_key_until_the_rotation_is_finished(self):
		rotation = self.start_rotation()
		sent = json.loads(self.site.update_site_config({"key1": "value1"}).request_data)["config"]
		self.assertEqual(sent["key1"], "value1")
		self.assertNotIn("encryption_key", sent)

		self.server_config["encryption_key"] = self.new_key
		self.update_job(rotation, "Success")
		frappe.db.set_value("Agent Job", {"site": self.site.name}, "status", "Success")
		sent = json.loads(self.site.update_site_config({"key1": "value2"}).request_data)["config"]
		self.assertEqual(sent["encryption_key"], self.new_key)

	def test_site_suspended_during_a_rotation_stays_suspended(self):
		rotation = self.start_rotation()
		self.site.db_set("status", "Suspended")
		self.update_job(rotation, "Success")

		self.assertEqual(self.site.status, "Suspended")
		filters = {"site": self.site.name, "job_type": "Update Site Configuration"}
		sent = json.loads(frappe.get_last_doc("Agent Job", filters).request_data)["config"]
		self.assertEqual(sent["maintenance_mode"], 1)

	def test_rotation_is_refused_while_another_job_runs_on_the_site(self):
		self.create_config_job("Pending")
		with self.assertRaisesRegex(frappe.ValidationError, "Update Site Configuration</b> is still running"):
			self.site.rotate_encryption_key()
		self.assertFalse(has_running_rotation(self.site.name))

	def test_second_rotation_is_refused_while_one_is_running(self):
		self.start_rotation()
		with self.assertRaisesRegex(frappe.ValidationError, "while the site is pending"):
			frappe.get_doc("Site", self.site.name).rotate_encryption_key()

	def test_rotation_is_refused_without_a_key_or_on_another_database(self):
		self.server_config = {"db_type": "postgres", "encryption_key": self.old_key}
		with self.assertRaisesRegex(frappe.ValidationError, "only be rotated on sites that use MariaDB"):
			self.site.rotate_encryption_key()
		self.server_config = {}
		with self.assertRaisesRegex(frappe.ValidationError, "no encryption key yet"):
			self.site.rotate_encryption_key()

	def test_jobs_that_would_bring_the_old_key_back_cannot_be_retried(self):
		config_job = self.create_config_job("Failure")
		config_job.db_set("creation", frappe.utils.add_to_date(None, minutes=-5))
		rotation = self.start_rotation()
		self.update_job(rotation, "Success")

		for name, message in (
			(config_job.name, "was rotated after this job"),
			(rotation.agent_job, "Start a new rotation"),
		):
			job = frappe.get_doc("Agent Job", name)
			for retry in (job.retry, job.retry_in_place):
				with self.subTest(job=job.job_type, retry=retry.__name__):
					self.assertRaisesRegex(frappe.ValidationError, message, retry)

	def test_users_outside_the_sites_team_cannot_rotate(self):
		user = frappe.get_doc(
			{"doctype": "User", "email": frappe.mock("email"), "first_name": "Outsider"}
		).insert()
		with self.set_user(user.name), self.assertRaisesRegex(frappe.PermissionError, "Only team admins"):
			self.site.rotate_encryption_key()
