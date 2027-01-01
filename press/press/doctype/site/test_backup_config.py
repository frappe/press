# Copyright (c) 2027, Frappe and contributors
# See license.txt

import json
import subprocess
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.api.site import restore
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.remote_file.remote_file import RemoteFile
from press.press.doctype.remote_file.test_remote_file import create_test_remote_file
from press.press.doctype.site.site import Site
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.team.test_team import create_test_press_admin_team

BACKED_UP_CONFIG = {"encryption_key": "key of the backup", "db_name": "backup_db"}


def encrypt(config: dict, key: str) -> bytes:
	return subprocess.run(
		["gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase", key, "--symmetric"],
		input=json.dumps(config).encode(),
		capture_output=True,
		check=True,
	).stdout


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
@patch.object(RemoteFile, "exists", new=lambda _: True)
@patch.object(RemoteFile, "download_link", new="http://test.com")
@patch.object(Site, "check_space_on_server_for_restore", new=Mock())
class TestBackupConfig(FrappeTestCase):
	def setUp(self):
		self.site = create_test_site("restoretarget")

	def tearDown(self):
		frappe.db.rollback()

	def config_sent_to_agent(
		self, content: bytes | None, key: str | None = None, backup_of: str | None = None
	) -> dict:
		files = {"database": create_test_remote_file(self.site.name).name}
		if content is not None:
			files["config"] = create_test_remote_file(backup_of).name
		for file in files.values():
			frappe.db.set_value("Remote File", file, "team", self.site.team)
		with patch.object(RemoteFile, "read", new=lambda _: content):
			job = restore(self.site.name, files, backup_encryption_key=key)
		request = json.loads(frappe.db.get_value("Agent Job", job, "request_data"))
		return request["sanitized_config_content"]

	def set_key(self, site: Site, key: str):
		site._update_configuration({"backup_encryption_key": key})

	def test_restore_reads_encrypted_config_with_the_key_the_user_gives(self):
		config = self.config_sent_to_agent(encrypt(BACKED_UP_CONFIG, "given key"), key="given key")
		self.assertEqual(config["encryption_key"], "key of the backup")
		self.assertEqual(config["backup_encryption_key"], "given key")
		self.assertNotIn("db_name", config)

	def test_restore_uses_the_key_the_user_gives_when_there_is_no_config_file(self):
		config = self.config_sent_to_agent(None, key="given key")
		self.assertEqual(config, {"backup_encryption_key": "given key", "maintenance_mode": 0})

	def test_restore_still_reads_a_config_that_is_not_encrypted(self):
		content = json.dumps({**BACKED_UP_CONFIG, "backup_encryption_key": "key in file"}).encode()
		config = self.config_sent_to_agent(content)
		self.assertEqual(config["backup_encryption_key"], "key in file")

	def test_restore_finds_the_key_of_the_site_itself(self):
		self.set_key(self.site, "own key")
		config = self.config_sent_to_agent(encrypt(BACKED_UP_CONFIG, "own key"))
		self.assertEqual(config["backup_encryption_key"], "own key")

	def test_restore_finds_the_key_of_another_site_of_the_team(self):
		source = create_test_site("backupsource", team=self.site.team)
		self.set_key(source, "source key")
		config = self.config_sent_to_agent(encrypt(BACKED_UP_CONFIG, "source key"), backup_of=source.name)
		self.assertEqual(config["backup_encryption_key"], "source key")

	def test_restore_does_not_use_the_key_of_a_site_of_another_team(self):
		source = create_test_site("otherteam", team=create_test_press_admin_team().name)
		self.set_key(source, "source key")
		with self.assertRaisesRegex(frappe.ValidationError, "enter the backup encryption key"):
			self.config_sent_to_agent(encrypt(BACKED_UP_CONFIG, "source key"), backup_of=source.name)

	def test_restore_finds_the_key_that_was_in_use_before_a_rotation(self):
		self.set_key(self.site, "new key")
		rotation = frappe.new_doc(
			"Site Encryption Key Rotation",
			site=self.site.name,
			status="Success",
			old_backup_encryption_key="old key",
		)
		with patch.object(type(rotation), "before_insert"), patch.object(type(rotation), "after_insert"):
			rotation.insert()
		config = self.config_sent_to_agent(encrypt(BACKED_UP_CONFIG, "old key"))
		self.assertEqual(config["backup_encryption_key"], "old key")

	def test_restore_asks_for_the_key_when_the_given_one_is_wrong(self):
		with self.assertRaisesRegex(frappe.ValidationError, "enter the backup encryption key"):
			self.config_sent_to_agent(encrypt(BACKED_UP_CONFIG, "right key"), key="wrong key")
		self.assertFalse(frappe.db.exists("Agent Job", {"site": self.site.name, "job_type": "Restore Site"}))
