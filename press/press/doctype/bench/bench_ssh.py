# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import shlex
from base64 import b64decode, b64encode
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

import frappe
from frappe.utils import cstr, escape_html

from press.press.doctype.deploy_candidate.deploy_candidate import DeployCandidate
from press.press.doctype.ssh_certificate_authority.ssh_certificate_authority import (
	SSHCertificateAuthority,
)

if TYPE_CHECKING:
	from press.press.doctype.bench.bench import Bench

SSH_DIRECTORY = "/home/frappe/frappe-bench/config/ssh"
HOST_KEY = "ssh_host_rsa_key"


class BenchSSH:
	"""SSH access of a running bench: sshd in its container and its user on the proxy."""

	def __init__(self, bench: Bench):
		self.bench = bench
		self.candidate = DeployCandidate("Deploy Candidate", bench.candidate)

	def reconfigure(self):
		if self.bench.status != "Active":
			frappe.throw(f"Bench {self.bench.name} is {self.bench.status}. SSH needs an active bench.")

		certificate_authority = self._get_certificate_authority()
		host_public_key = self._generate_host_key()
		self._configure_sshd(certificate_authority, host_public_key)
		self.candidate.renew_certificate(certificate_authority)
		self._replace_proxy_user()
		self._log_activity(certificate_authority, host_public_key)

	def _get_certificate_authority(self) -> SSHCertificateAuthority:
		name = frappe.db.get_single_value("Press Settings", "ssh_certificate_authority")
		if not name:
			frappe.throw("Press Settings has no SSH Certificate Authority. Set one, then try again.")

		proxy = frappe.db.get_value("Server", self.bench.server, "proxy_server")
		if frappe.db.get_value("Proxy Server", proxy, "ssh_certificate_authority") != name:
			frappe.throw(
				f"Proxy {proxy} does not trust the SSH Certificate Authority {name}. "
				"Change the authority of the proxy first, then try again."
			)
		return SSHCertificateAuthority("SSH Certificate Authority", name)

	def _generate_host_key(self) -> str:
		"""Make the key in the container, so that the private key never leaves it."""
		return self._run_in_bench(
			"Generate the host key",
			f"mkdir -p {SSH_DIRECTORY}",
			f"cd {SSH_DIRECTORY}",
			f"rm -f {HOST_KEY}.new {HOST_KEY}.new.pub",
			f"ssh-keygen -q -t rsa -b 4096 -N '' -C {shlex.quote(self.bench.name)} -f {HOST_KEY}.new",
			f"cat {HOST_KEY}.new.pub",
		)

	def _configure_sshd(self, certificate_authority: SSHCertificateAuthority, host_public_key: str):
		"""Replace the files only after all new files are complete."""
		files = {
			"ca.pub": cstr(certificate_authority.public_key),
			"principals": f"restrict,pty {self.bench.group}",
			"sshd_config": Path(
				frappe.get_app_path("press", "docker", "config", "ssh", "sshd_config")
			).read_text(),
			f"{HOST_KEY}-cert.pub": certificate_authority.sign_host_key(host_public_key),
		}
		self._run_in_bench(
			"Configure sshd",
			f"cd {SSH_DIRECTORY}",
			*(
				f"printf '%s\\n' {shlex.quote(content.strip())} > {name}.new"
				for name, content in files.items()
			),
			f"ssh-keygen -L -f {HOST_KEY}-cert.pub.new > /dev/null",
			f"mv {HOST_KEY}.new.pub {HOST_KEY}.pub",
			*(f"mv {name}.new {name}" for name in [HOST_KEY, *files]),
			f"/usr/sbin/sshd -t -f {SSH_DIRECTORY}/sshd_config",
			"supervisorctl restart sshd",
		)

	def _replace_proxy_user(self):
		if self.bench.is_ssh_proxy_setup:
			self.bench.remove_ssh_user(add_again=True)
		else:
			self.bench.add_ssh_user()

	def _log_activity(self, certificate_authority: SSHCertificateAuthority, host_public_key: str):
		"""Record who changed the keys. Name the keys by fingerprint only."""
		frappe.get_doc(
			{
				"doctype": "Activity Log",
				"subject": f"SSH keys and certificates of {self.bench.name} rotated",
				"content": (
					f"Host key: {get_fingerprint(host_public_key)}<br>"
					f"Proxy key: {get_fingerprint(cstr(self.candidate.user_public_key))}<br>"
					f"Certificate authority: {certificate_authority.name}"
				),
				"user": frappe.session.user,
				"status": "Success",
				"reference_doctype": "Bench",
				"reference_name": self.bench.name,
			}
		).insert(ignore_permissions=True)

	def _run_in_bench(self, step: str, *commands: str) -> str:
		script = " && ".join(commands)
		answer = self.bench.docker_execute(f"bash -c {shlex.quote(script)}", create_log=False)
		if not answer or answer["returncode"] != 0:
			output = answer["output"] if answer else "no answer from the agent"
			frappe.throw(f"{step} failed on {self.bench.name}: {escape_html(output)}")
		return answer["output"]


def get_fingerprint(public_key: str) -> str:
	"""Return the fingerprint in the form that `ssh-keygen -l` shows."""
	digest = sha256(b64decode(public_key.split()[1])).digest()
	return f"SHA256:{b64encode(digest).decode().rstrip('=')}"
