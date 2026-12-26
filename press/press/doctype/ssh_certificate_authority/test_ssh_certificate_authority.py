# Copyright (c) 2022, Frappe and Contributors
# See license.txt

import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta

import frappe
from frappe.tests.utils import FrappeTestCase


def create_test_ssh_certificate_authority(test_case: FrappeTestCase):
	directory = tempfile.mkdtemp()
	test_case.addCleanup(shutil.rmtree, directory, ignore_errors=True)
	return frappe.get_doc(
		{"doctype": "SSH Certificate Authority", "name": frappe.mock("name"), "directory": directory}
	).insert()


def create_test_host_public_key(test_case: FrappeTestCase) -> str:
	directory = tempfile.mkdtemp()
	test_case.addCleanup(shutil.rmtree, directory, ignore_errors=True)
	key_path = os.path.join(directory, "ssh_host_ed25519_key")
	subprocess.check_output(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key_path])
	with open(f"{key_path}.pub") as f:
		return f.read()


def read_certificate(test_case: FrappeTestCase, certificate: str) -> tuple[str, str]:
	"""Return (`ssh-keygen -L` output, key fingerprint) of a certificate."""
	directory = tempfile.mkdtemp()
	test_case.addCleanup(shutil.rmtree, directory, ignore_errors=True)
	path = os.path.join(directory, "key-cert.pub")
	with open(path, "w") as f:
		f.write(certificate)
	details = subprocess.check_output(["ssh-keygen", "-L", "-f", path]).decode()
	fingerprint = subprocess.check_output(["ssh-keygen", "-l", "-f", path]).decode().split()[1]
	return details, fingerprint


def fingerprint_of(public_key: str) -> str:
	return (
		subprocess.check_output(["ssh-keygen", "-l", "-f", "-"], input=public_key.encode())
		.decode()
		.split()[1]
	)


class TestSSHCertificateAuthority(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_sign_host_key_returns_a_host_certificate_for_the_same_key_valid_for_52_weeks(self):
		ca = create_test_ssh_certificate_authority(self)
		public_key = create_test_host_public_key(self)

		details, fingerprint = read_certificate(self, ca.sign_host_key(public_key))

		self.assertIn("host certificate", details)
		self.assertEqual(fingerprint, fingerprint_of(public_key))
		valid_to = datetime.fromisoformat(details.split("Valid: from ")[1].split(" to ")[1].split()[0])
		self.assertGreater(valid_to, datetime.now() + timedelta(weeks=51))

	def test_sign_host_key_returns_a_host_certificate_when_press_settings_has_no_domain(self):
		# An empty identity used to swallow the -h flag and give a user certificate
		frappe.db.set_single_value("Press Settings", "domain", "")
		ca = create_test_ssh_certificate_authority(self)

		details, _ = read_certificate(self, ca.sign_host_key(create_test_host_public_key(self)))

		self.assertIn("host certificate", details)

	def test_ssh_proxy_image_trusts_benches_of_every_certificate_authority(self):
		old_ca = create_test_ssh_certificate_authority(self)
		new_ca = create_test_ssh_certificate_authority(self)

		new_ca._prepare_build_directory()
		new_ca._prepare_build_context()

		with open(os.path.join(new_ca.build_directory, "known_hosts")) as f:
			known_hosts = f.read().splitlines()
		self.assertIn(f"@cert-authority * {old_ca.public_key.strip()}", known_hosts)
		self.assertIn(f"@cert-authority * {new_ca.public_key.strip()}", known_hosts)
