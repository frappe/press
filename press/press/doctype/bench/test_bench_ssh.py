# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json
import shlex
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils.file_lock import LockTimeoutError
from frappe.utils.synchronization import filelock

from press.press.doctype.agent_job.agent_job import AgentJob, add_certificate_files, process_job_updates
from press.press.doctype.bench.bench import Bench
from press.press.doctype.bench.test_bench import create_test_bench
from press.press.doctype.ssh_certificate_authority.test_ssh_certificate_authority import (
	create_test_host_public_key,
	create_test_ssh_certificate_authority,
	fingerprint_of,
	read_certificate,
)


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestBenchSSH(FrappeTestCase):
	def setUp(self):
		self.certificate_authority = create_test_ssh_certificate_authority(self)
		frappe.db.set_single_value(
			"Press Settings", "ssh_certificate_authority", self.certificate_authority.name
		)
		self.bench = create_test_bench()
		self.proxy = frappe.db.get_value("Server", self.bench.server, "proxy_server")
		frappe.db.set_value(
			"Proxy Server", self.proxy, "ssh_certificate_authority", self.certificate_authority.name
		)
		self.host_public_key = create_test_host_public_key(self)

	def tearDown(self):
		frappe.db.rollback()

	def reconfigure(self, returncode: int = 0, output: str | None = None) -> list[str]:
		"""Reconfigure SSH and return the commands that the bench got."""
		answer = {"returncode": returncode, "output": output or self.host_public_key}
		with patch.object(Bench, "docker_execute", return_value=answer) as docker_execute:
			self.bench.reconfigure_ssh()
		return [call.args[0] for call in docker_execute.call_args_list]

	def proxy_jobs(self, job_type: str) -> list[str]:
		return frappe.get_all("Agent Job", {"bench": self.bench.name, "job_type": job_type}, pluck="name")

	def finish_removal(self, status: str):
		(removal,) = self.proxy_jobs("Remove User from Proxy")
		frappe.db.set_value("Agent Job", removal, "status", status)
		process_job_updates(removal)

	def test_bench_gets_a_host_certificate_for_its_own_new_key_and_the_principal_of_its_group(self):
		_, configure = self.reconfigure()

		script = shlex.split(shlex.split(configure)[2].replace("&&", "\n"))
		certificate = next(word for word in script if word.startswith("ssh-") and "cert" in word)
		details, fingerprint = read_certificate(self, certificate)
		self.assertIn("host certificate", details)
		self.assertEqual(fingerprint, fingerprint_of(self.host_public_key))
		self.assertIn(f"restrict,pty {self.bench.group}", script)
		self.assertIn(self.certificate_authority.public_key.strip(), script)

	def test_proxy_gets_new_keys_signed_for_the_group_and_no_job_or_bench_command_holds_the_private_key(self):
		commands = self.reconfigure()

		keys = frappe.get_doc("Deploy Candidate", self.bench.candidate).get_certificate()
		details, fingerprint = read_certificate(self, keys["id_rsa-cert.pub"])
		self.assertIn("user certificate", details)
		self.assertIn(self.bench.group, details)
		self.assertEqual(fingerprint, fingerprint_of(keys["id_rsa.pub"]))
		self.assertIn("PRIVATE KEY", keys["id_rsa"])
		self.assertNotIn("PRIVATE KEY", "".join(commands))

		(job,) = self.proxy_jobs("Add User to Proxy")
		request_data = frappe.db.get_value("Agent Job", job, "request_data")
		self.assertNotIn("PRIVATE KEY", request_data)
		request = json.loads(request_data)
		add_certificate_files(request)
		self.assertEqual(request["certificate"], keys)

	def test_bench_is_not_changed_when_its_proxy_trusts_another_certificate_authority(self):
		other = create_test_ssh_certificate_authority(self)
		frappe.db.set_value("Proxy Server", self.proxy, "ssh_certificate_authority", other.name)

		with (
			patch.object(Bench, "docker_execute") as docker_execute,
			self.assertRaisesRegex(frappe.ValidationError, "does not trust the SSH Certificate Authority"),
		):
			self.bench.reconfigure_ssh()

		docker_execute.assert_not_called()

	def test_bench_is_not_changed_while_another_call_reconfigures_it(self):
		with (
			filelock(f"{self.bench.name}-reconfigure-ssh"),
			patch.object(Bench, "docker_execute") as docker_execute,
			self.assertRaises(LockTimeoutError),
		):
			self.bench.reconfigure_ssh()

		docker_execute.assert_not_called()

	def test_existing_proxy_user_is_removed_first_and_added_again_after_the_removal(self):
		self.bench.db_set("is_ssh_proxy_setup", True)

		self.reconfigure()
		self.assertEqual(self.proxy_jobs("Add User to Proxy"), [])

		self.finish_removal("Success")
		self.assertEqual(len(self.proxy_jobs("Add User to Proxy")), 1)

	def test_user_is_added_again_when_the_removal_fails_because_the_proxy_does_not_have_it(self):
		self.bench.db_set("is_ssh_proxy_setup", True)

		self.reconfigure()
		self.finish_removal("Failure")

		self.assertEqual(len(self.proxy_jobs("Add User to Proxy")), 1)

	def test_plain_removal_does_not_add_the_user_again(self):
		self.bench.remove_ssh_user()

		self.finish_removal("Success")

		self.assertEqual(self.proxy_jobs("Add User to Proxy"), [])

	def test_activity_log_names_the_new_keys_by_fingerprint_and_holds_no_key_or_certificate(self):
		self.reconfigure()

		(log,) = frappe.get_all(
			"Activity Log",
			{"reference_doctype": "Bench", "reference_name": self.bench.name},
			["user", "subject", "content"],
		)
		keys = frappe.get_doc("Deploy Candidate", self.bench.candidate).get_certificate()
		self.assertEqual(log.user, frappe.session.user)
		self.assertIn("rotated", log.subject)
		self.assertIn(fingerprint_of(self.host_public_key), log.content)
		self.assertIn(fingerprint_of(keys["id_rsa.pub"]), log.content)
		for key in [self.host_public_key, keys["id_rsa.pub"], keys["id_rsa-cert.pub"]]:
			self.assertNotIn(key.split()[1], log.content)

	def test_failure_in_the_bench_changes_no_proxy_key_and_shows_the_output_as_text(self):
		with self.assertRaisesRegex(
			frappe.ValidationError, "Generate the host key failed on .*: &lt;b&gt;No space&lt;/b&gt;"
		):
			self.reconfigure(returncode=1, output="<b>No space</b>")

		self.assertFalse(frappe.db.get_value("Deploy Candidate", self.bench.candidate, "user_certificate"))
		self.assertEqual(self.proxy_jobs("Add User to Proxy"), [])

	def test_bench_that_is_not_active_is_refused(self):
		self.bench.status = "Broken"

		with self.assertRaisesRegex(frappe.ValidationError, "is Broken. SSH needs an active bench"):
			self.reconfigure()
