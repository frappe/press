# Copyright (c) 2022, Frappe and contributors
# For license information, please see license.txt

import os
import shlex
import shutil
import subprocess
import tempfile

import docker  # type: ignore[import-untyped]
import frappe
from frappe.model.document import Document
from frappe.utils import cint

from press.utils import log_error


class SSHCertificateAuthority(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		directory: DF.Data
		docker_image: DF.Data | None
		docker_image_repository: DF.Data | None
		docker_image_tag: DF.Int
		key_fingerprint: DF.Code | None
		public_key: DF.Code | None
	# end: auto-generated types

	def after_insert(self):
		self.setup_directory()
		self.generate_key_pair()
		self.extract_public_key()
		self.extract_key_fingerprint()
		self.save()

	def setup_directory(self):
		if not os.path.exists(self.directory):
			os.mkdir(self.directory)

	def run(self, command, directory, environment=None):
		try:
			return subprocess.check_output(
				shlex.split(command), cwd=directory, env=environment, stderr=subprocess.STDOUT
			).decode()
		except subprocess.CalledProcessError as e:
			log_error("Command failed", output={e.output.decode()}, doc=self)
			raise

	def generate_key_pair(self):
		if not os.path.exists(self.private_key_file) and not os.path.exists(self.public_key_file):
			domain = frappe.db.get_value("Press Settings", None, "domain")
			self.run(f"ssh-keygen -C ca@{domain} -t rsa -b 4096 -f ca -N ''", directory=self.directory)

		os.chmod(self.public_key_file, 0o400)
		os.chmod(self.private_key_file, 0o400)

	def extract_public_key(self):
		with open(self.public_key_file) as f:
			self.public_key = f.read()

	def extract_key_fingerprint(self):
		self.key_fingerprint = self.run("ssh-keygen -l -f ca.pub", directory=self.directory)

	def on_trash(self):
		if os.path.exists(self.directory):
			shutil.rmtree(self.directory)

	def sign(self, identity, principals, duration, public_key_path, serial_number, host_key=False):
		if principals is None:
			principals = []

		host_flag = "-h " if host_key else ""
		principals_argument = f"-n {','.join(principals)} " if principals else ""
		self.run(
			f"ssh-keygen -s ca -t rsa-sha2-512 -I {shlex.quote(identity or '')} {host_flag}"
			f" {principals_argument} -z {serial_number} -O no-port-forwarding -O"
			" no-user-rc -O no-x11-forwarding -O no-agent-forwarding -O permit-pty -V"
			f" {duration} {public_key_path}",
			directory=self.directory,
		)

	def sign_host_key(self, public_key: str) -> str:
		"""Return a new host certificate for an existing host public key."""
		with tempfile.TemporaryDirectory() as directory:
			key_path = os.path.join(directory, "host_key.pub")
			with open(key_path, "w") as f:
				f.write(public_key)
			domain = frappe.db.get_value("Press Settings", None, "domain")
			# ponytail: serial 0, as in bench host certs. Nothing revokes by serial.
			self.sign(domain, None, "+52w", key_path, 0, host_key=True)
			with open(os.path.join(directory, "host_key-cert.pub")) as f:
				return f.read()

	def create_user_keys(self, identity: str, principals: list[str]) -> dict[str, str]:
		"""Return a new key pair and its certificate, by the file names that ssh expects."""
		with tempfile.TemporaryDirectory() as directory:
			self.run(
				f"ssh-keygen -q -t rsa -b 4096 -N '' -C {shlex.quote(identity)} -f id_rsa",
				directory=directory,
			)
			self.sign(identity, principals, "+52w", os.path.join(directory, "id_rsa.pub"), 0)
			keys = {}
			for name in ("id_rsa", "id_rsa.pub", "id_rsa-cert.pub"):
				with open(os.path.join(directory, name)) as f:
					keys[name] = f.read()
			return keys

	@property
	def private_key_file(self):
		return os.path.join(self.directory, "ca")

	@property
	def public_key_file(self):
		return os.path.join(self.directory, "ca.pub")

	@property
	def build_directory(self):
		return os.path.join(self.directory, "build")

	@frappe.whitelist()
	def build_image(self):
		frappe.enqueue_doc(self.doctype, self.name, "_build_image", timeout=2400)

	def _build_image(self):
		self._prepare_build_directory()
		self._prepare_build_context()
		self._run_docker_build()
		self._push_docker_image()

	def _prepare_build_directory(self):
		if os.path.exists(self.build_directory):
			shutil.rmtree(self.build_directory)
		os.mkdir(self.build_directory)

	def _prepare_build_context(self):
		for target in ["sshd_config", "Dockerfile"]:
			shutil.copy(
				os.path.join(frappe.get_app_path("press", "docker", "ssh_proxy"), target),
				self.build_directory,
			)

		public_key_file = os.path.join(self.build_directory, "ca.pub")
		with open(public_key_file, "w") as f:
			f.write(self.public_key)

		known_hosts_file = os.path.join(self.build_directory, "known_hosts")
		with open(known_hosts_file, "w") as f:
			f.write(f"@cert-authority * {self.public_key}")

		self.run("ssh-keygen -t rsa -b 4096 -N '' -f ssh_host_rsa_key", directory=self.build_directory)

		host_key_path = os.path.join(self.build_directory, "ssh_host_rsa_key.pub")

		domain = frappe.db.get_value("Press Settings", None, "domain")
		self.sign(domain, None, "+52w", host_key_path, cint(self.docker_image_tag) + 1, host_key=True)

	def _run_docker_build(self):
		environment = os.environ
		environment.update({"DOCKER_BUILDKIT": "1", "BUILDKIT_PROGRESS": "plain", "PROGRESS_NO_TRUNC": "1"})

		settings = frappe.db.get_value(
			"Press Settings",
			None,
			["domain", "docker_registry_url", "docker_registry_namespace"],
			as_dict=True,
		)

		if settings.docker_registry_namespace:
			namespace = f"{settings.docker_registry_namespace}/{settings.domain}"
		else:
			namespace = f"{settings.domain}"

		self.docker_image_repository = f"{settings.docker_registry_url}/{namespace}/ssh"

		self.docker_image_tag = cint(self.docker_image_tag) + 1
		self.docker_image = f"{self.docker_image_repository}:{self.docker_image_tag}"
		self.save()
		frappe.db.commit()

		self.run(f"docker build -t {self.docker_image} .", self.build_directory, environment)

	def _push_docker_image(self):
		settings = frappe.db.get_value(
			"Press Settings",
			None,
			["docker_registry_url", "docker_registry_username", "docker_registry_password"],
			as_dict=True,
		)

		client = docker.from_env()
		client.login(
			registry=settings.docker_registry_url,
			username=settings.docker_registry_username,
			password=settings.docker_registry_password,
		)

		for line in client.images.push(
			self.docker_image_repository, self.docker_image_tag, stream=True, decode=True
		):
			print(line)
