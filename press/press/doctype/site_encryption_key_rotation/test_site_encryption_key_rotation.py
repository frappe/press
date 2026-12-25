# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from __future__ import annotations

import base64
import json
from io import BytesIO
from unittest.mock import Mock, patch

import frappe
from cryptography.fernet import Fernet
from frappe.tests.utils import FrappeTestCase
from openpyxl import load_workbook

from press.agent import Agent
from press.exceptions import SiteUpdateInProgress
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.agent_job.test_agent_job import create_test_agent_job
from press.press.doctype.site.saved_secrets import SavedSecrets
from press.press.doctype.site.saved_secrets_checklist import make_checklist
from press.press.doctype.site.site import Site
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.site_encryption_key_rotation.site_encryption_key_rotation import (
	delete_old_checklists,
	has_running_rotation,
	process_rotate_encryption_key_job_update,
)


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestSiteEncryptionKeyRotation(FrappeTestCase):
	def setUp(self):
		self.site = create_test_site("rotateencryptionkey")
		self.old_key, self.new_key = (Fernet.generate_key().decode() for _ in range(2))
		self.site.set_encryption_keys({"encryption_key": self.old_key})
		self.finish_jobs()
		self.server_config = {"encryption_key": self.old_key, "backup_encryption_key": self.old_key}
		fetch_info = patch.object(Site, "fetch_info", new=lambda *_, **__: {"config": self.server_config})
		fetch_info.start()
		self.addCleanup(fetch_info.stop)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def finish_jobs(self):
		frappe.db.set_value("Agent Job", {"site": self.site.name}, "status", "Success")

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
		self.assertRaisesRegex(SiteUpdateInProgress, "is being changed", self.site.backup)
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
		self.finish_jobs()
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

	def test_rotation_is_allowed_while_the_table_schema_is_fetched(self):
		job = create_test_agent_job("Fetch Database Table Schema", server=self.site.server, status="Running")
		job.db_set("site", self.site.name)

		self.assertEqual(self.start_rotation().status, "Running")

	def test_second_rotation_is_refused_while_one_is_running(self):
		self.start_rotation()
		with self.assertRaisesRegex(frappe.ValidationError, "while the site is pending"):
			frappe.get_doc("Site", self.site.name).rotate_encryption_key()

	def test_rotation_is_refused_without_a_key_or_on_another_database(self):
		self.server_config = {"db_type": "postgres", "encryption_key": self.old_key}
		with self.assertRaisesRegex(frappe.ValidationError, "only be changed on sites that use MariaDB"):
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
			(config_job.name, "was changed after this job"),
			(rotation.agent_job, "Change the key again"),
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

	def test_login_secrets_are_reset_only_when_asked(self):
		with patch.object(Agent, "run_sql_query_in_database") as run_query:
			self.start_rotation()
		run_query.assert_not_called()

	def test_reset_needs_the_list_of_what_it_removes(self):
		with (
			patch.object(Agent, "run_sql_query_in_database") as run_query,
			self.assertRaisesRegex(frappe.ValidationError, "didn't change anything"),
		):
			self.site.rotate_encryption_key(reset_login_secrets=True)
		run_query.assert_not_called()
		self.assertFalse(has_running_rotation(self.site.name))

	def test_reset_is_refused_when_the_list_of_what_it_removes_is_lost(self):
		self.read_secrets([["User", "asha@example.com", "api_secret"]], doctypes=[("User", 0)])
		frappe.cache.delete_value(SavedSecrets(self.site).checklist_cache_key)
		with (
			patch.object(Agent, "run_sql_query_in_database") as run_query,
			self.assertRaisesRegex(frappe.ValidationError, "didn't change anything"),
		):
			self.site.rotate_encryption_key(reset_login_secrets=True)
		run_query.assert_not_called()

	def test_reset_deletes_only_api_secrets_and_two_factor_secrets(self):
		self.read_secrets([])
		with patch.object(
			Agent, "run_sql_query_in_database", return_value={"success": True, "data": [{}, {}]}
		) as run_query:
			job = self.site.rotate_encryption_key(reset_login_secrets=True)["job"]

		_site, query, commit = run_query.call_args.args
		self.assertTrue(commit)
		api_secrets, two_factor = query.split(";\n")
		self.assertIn("doctype = 'User' AND fieldname = 'api_secret'", api_secrets)
		self.assertIn("'_otpsecret'", two_factor)
		self.assertIn("'_otplogin'", two_factor)
		self.assertEqual(frappe.db.get_value("Agent Job", job, "job_type"), "Rotate Encryption Key")

	def test_key_is_not_changed_when_the_reset_fails(self):
		self.read_secrets([])
		for response in (None, {"success": False, "data": "Lock wait timeout"}):
			frappe.db.savepoint("before_change")
			with (
				self.subTest(response=response),
				patch.object(Agent, "run_sql_query_in_database", return_value=response),
				self.assertRaisesRegex(frappe.ValidationError, "didn't change your encryption key"),
			):
				self.site.rotate_encryption_key(reset_login_secrets=True)
			frappe.db.rollback(save_point="before_change")
			self.site.reload()
			self.assertEqual(self.site.status, "Active")

	def test_nothing_is_reset_when_press_cannot_save_the_change(self):
		self.read_secrets([])
		with (
			patch.object(Agent, "run_sql_query_in_database") as run_query,
			patch.object(Site, "save", side_effect=frappe.TimestampMismatchError),
			self.assertRaises(frappe.TimestampMismatchError),
		):
			self.site.rotate_encryption_key(reset_login_secrets=True)
		run_query.assert_not_called()

	def test_failed_rotation_clears_the_cache_so_a_reset_takes_effect(self):
		clear_cache = {"site": self.site.name, "job_type": "Clear Cache"}
		# A job without an ID never reached the server
		for status, job_id in (("Failure", 1), ("Failure", 0), ("Delivery Failure", 0)):
			with self.subTest(status=status, job_id=job_id):
				rotation = self.start_rotation()
				self.update_job(rotation, status, job_id)
				self.assertEqual(frappe.db.count("Agent Job", clear_cache), 1)
				frappe.db.delete("Agent Job", clear_cache)
				self.finish_jobs()

	def clear_saved_secrets(self):
		saved_secrets = SavedSecrets(self.site)
		frappe.cache.delete_value([saved_secrets.cache_key, saved_secrets.checklist_cache_key])

	def read_secrets(self, secrets, users=(), doctypes=(), lookups=None):
		"""Read made-up secrets. `lookups` has the rows for queries that contain its keys."""
		self.addCleanup(self.clear_saved_secrets)
		answers = {
			**(lookups or {}),
			"SELECT doctype, name, fieldname FROM `__Auth`": secrets,
			"FROM `tabDefaultValue`": [[user] for user in users],
			"FROM `tabDocType`": [[doctype, istable] for doctype, istable in doctypes],
			"information_schema": [[f"tab{doctype}"] for doctype, _istable in doctypes],
		}

		def run_query(_agent, _site, query, commit, max_rows, **_):
			self.assertFalse(commit)
			self.assertNotIn("password", query)
			rows = next((rows for text, rows in answers.items() if text in query), [])
			start = int(query.rsplit("LIMIT ", 1)[1].split(",")[0])
			batch = rows[start : start + max_rows]
			result = {"output": {"data": batch}, "truncated": len(rows) > start + max_rows}
			return {"success": True, "data": [result]}

		with patch.object(Agent, "run_sql_query_in_database", new=run_query):
			self.site._read_saved_secrets()

	def checklist_rows(self, job: str | None = None) -> list[tuple]:
		content = base64.b64decode(self.site.download_saved_secrets(job)["content"])
		return list(load_workbook(BytesIO(content)).active.iter_rows(min_row=2, values_only=True))

	def test_saved_secrets_are_read_in_one_background_job(self):
		self.addCleanup(self.clear_saved_secrets)
		with patch("frappe.enqueue_doc") as enqueue:
			self.site.read_saved_secrets()
			self.site.read_saved_secrets()
		enqueue.assert_called_once()
		self.assertEqual(self.site.get_saved_secrets()["status"], "Pending")

		names = [["Email Account", f"Store {n}", "password"] for n in range(6)]
		with patch("press.press.doctype.site.saved_secrets.BATCH_SIZE", 4):
			self.read_secrets(names, ["asha@example.com"], [("Email Account", 0)])
		result = self.site.get_saved_secrets()
		self.assertEqual(result["status"], "Success")
		self.assertEqual([group["count"] for group in result["groups"]], [6, 1])
		self.assertEqual(len(result["groups"][0]["documents"]), 5)
		self.assertEqual(len(self.checklist_rows()), 7)

	def test_secrets_point_to_the_document_to_change(self):
		self.read_secrets(
			[
				["Courier Account", "row1", "pin"],
				["Email Account", "Deleted", "password"],
				["Email Account", "Support", "password"],
				["Removed Doctype", "Old", "token"],
			],
			doctypes=[("Courier Account", 1), ("Email Account", 0)],
			lookups={
				"FROM `tabCourier Account` child": [["row1", "Shipping Settings", "Shipping Settings", 2]],
				"LEFT JOIN `tabEmail Account`": [["Deleted"]],
			},
		)
		url = f"https://{self.site.name}/app"
		self.assertEqual(
			[(row[3], row[5]) for row in self.checklist_rows()],
			[
				("Shipping Settings, row 2", f"{url}/shipping-settings"),
				("Deleted", None),
				("Support", f"{url}/email-account/Support"),
				("Old", None),
			],
		)

	def test_failed_read_is_reported(self):
		self.addCleanup(self.clear_saved_secrets)
		with (
			patch.object(Agent, "run_sql_query_in_database", return_value=None),
			patch("press.press.doctype.site.saved_secrets.log_error") as log_error,
		):
			self.site._read_saved_secrets()
		log_error.assert_called_once()
		self.assertEqual(self.site.get_saved_secrets()["status"], "Failure")

	def test_checklist_of_a_change_is_kept(self):
		self.read_secrets([["User", "asha@example.com", "api_secret"]], doctypes=[("User", 0)])
		rotation = self.start_rotation()
		file = frappe.get_last_doc("File", {"attached_to_name": rotation.name})
		self.assertTrue(file.is_private)
		self.assertEqual(file.owner, "Administrator")

		self.read_secrets([["Email Account", "=1+1", "password"]], doctypes=[("Email Account", 0)])
		last_change = self.site.get_saved_secrets()["last_change"]
		self.assertEqual(last_change["job"], rotation.agent_job)
		self.assertEqual(self.checklist_rows(last_change["job"])[0][3], "asha@example.com")
		self.assertEqual(self.checklist_rows()[0][3], "=1+1")

		file.db_set("creation", frappe.utils.add_days(None, -31))
		delete_old_checklists()
		self.assertIsNone(self.site.get_saved_secrets()["last_change"])

	def test_checklist_survives_a_new_read_that_is_not_finished(self):
		self.read_secrets([["User", "asha@example.com", "api_secret"]], doctypes=[("User", 0)])
		with patch("frappe.enqueue_doc"):
			self.site.read_saved_secrets()
		self.assertEqual(self.site.get_saved_secrets()["status"], "Pending")

		change = self.site.rotate_encryption_key()
		self.assertTrue(change["checklist_saved"])
		self.assertEqual(self.checklist_rows(change["job"])[0][3], "asha@example.com")

	def test_checklist_survives_a_cache_clear_before_and_during_the_change(self):
		self.read_secrets([["User", "asha@example.com", "api_secret"]], doctypes=[("User", 0)])
		frappe.clear_cache()
		self.assertEqual(self.site.get_saved_secrets()["status"], "Success")

		send_job = Agent.rotate_encryption_key

		def lose_the_list(*args):
			self.clear_saved_secrets()
			return send_job(*args)

		with patch.object(Agent, "rotate_encryption_key", new=lose_the_list):
			change = self.site.rotate_encryption_key()
		self.assertTrue(change["checklist_saved"])
		self.assertEqual(self.checklist_rows(change["job"])[0][3], "asha@example.com")

	def test_change_follows_its_site_when_the_site_is_renamed(self):
		rotation = self.start_rotation()
		self.update_job(rotation, "Success")
		self.finish_jobs()
		new_name = f"{self.site.name}.archived"
		frappe.rename_doc("Site", self.site.name, new_name)
		rotation.reload()
		self.assertEqual(rotation.site, new_name)

	def test_renaming_a_site_does_not_lock_the_changes_of_other_sites(self):
		# Frappe updates every Link field on a rename, which locks a table with few rows
		self.assertNotEqual(
			frappe.get_meta("Site Encryption Key Rotation").get_field("site").fieldtype, "Link"
		)

	def test_list_read_after_a_change_is_not_given_as_its_checklist(self):
		self.clear_saved_secrets()
		change = self.site.rotate_encryption_key()
		self.assertFalse(change["checklist_saved"])

		self.read_secrets([["Email Account", "Support", "password"]], doctypes=[("Email Account", 0)])
		self.assertEqual(self.checklist_rows()[0][3], "Support")
		with self.assertRaisesRegex(frappe.ValidationError, "no longer available"):
			self.site.download_saved_secrets(change["job"])

	def test_last_change_says_whether_the_key_was_changed(self):
		for status in ("Success", "Failure"):
			with self.subTest(status=status):
				self.read_secrets([["User", "asha@example.com", "api_secret"]], doctypes=[("User", 0)])
				rotation = self.start_rotation()
				self.assertEqual(self.site.get_saved_secrets()["last_change"]["status"], "Running")

				self.update_job(rotation, status)
				last_change = self.site.get_saved_secrets()["last_change"]
				self.assertEqual((last_change["job"], last_change["status"]), (rotation.agent_job, status))
				self.finish_jobs()

	def test_formula_like_names_stay_text(self):
		document = {"name": "=1+1", "link": "https://site.example.com/app/email-account"}
		groups = [{"doctype": "Email Account", "field": "pin", "documents": [document], "steps": "Change it"}]
		sheet = load_workbook(BytesIO(make_checklist(groups))).active
		self.assertEqual(sheet["D2"].data_type, "s")

	def test_users_outside_the_sites_team_cannot_list_secrets(self):
		user = frappe.get_doc(
			{"doctype": "User", "email": frappe.mock("email"), "first_name": "Outsider"}
		).insert()
		for method in (
			self.site.read_saved_secrets,
			self.site.get_saved_secrets,
			self.site.download_saved_secrets,
		):
			with self.set_user(user.name), self.assertRaisesRegex(frappe.PermissionError, "Only team admins"):
				method()
