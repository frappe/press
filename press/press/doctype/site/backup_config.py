# Copyright (c) 2027, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import json
import subprocess
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING

import frappe

from press.press.doctype.remote_file.remote_file import RemoteFile

if TYPE_CHECKING:
	from collections.abc import Iterator

	from press.press.doctype.site.site import Site

MAXIMUM_CONFIG_SIZE = 10 * 1024 * 1024


class BackupConfig:
	"""The site config of the backup that a site is restored from. An encrypted backup can have an encrypted one."""

	def __init__(self, site: Site, backup_encryption_key: str | None = None):
		self.site = site
		self.given_key = backup_encryption_key

	def read(self) -> dict:
		config = self._read_file() if self.site.remote_config_file else {}
		if self.given_key:
			config["backup_encryption_key"] = self.given_key
		return config

	def _read_file(self) -> dict:
		file = RemoteFile("Remote File", self.site.remote_config_file)
		try:
			return file.get_content()
		except ValueError:
			return self._decrypt(file)

	def _decrypt(self, file: RemoteFile) -> dict:
		content = file.read()
		for key in self._get_keys(file):
			if config := decrypt(content, key):
				return {**json.loads(config), "backup_encryption_key": key}
		return frappe.throw(
			"Could not read the site config of this backup. If the backup is encrypted, enter the backup encryption key of the site it was taken from."
		)

	def _get_keys(self, file: RemoteFile) -> Iterator[str]:
		if self.given_key:
			yield self.given_key
			return
		yield from get_backup_encryption_keys(self.site.name)
		if file.site and frappe.db.get_value("Site", file.site, "team") == self.site.team:
			yield from get_backup_encryption_keys(file.site)


def get_backup_encryption_keys(site: str) -> Iterator[str]:
	"""The key in use first, then the ones that older backups can have."""
	config = json.loads(frappe.db.get_value("Site", site, "config") or "{}")
	if key := config.get("backup_encryption_key"):
		yield key
	rotations = frappe.get_all("Site Encryption Key Rotation", {"site": site}, pluck="name")
	for rotation in rotations:
		doc = frappe.get_doc("Site Encryption Key Rotation", rotation)
		if key := doc.get_password("old_backup_encryption_key", raise_exception=False):
			yield key


def decrypt(content: bytes, key: str) -> bytes | None:
	with NamedTemporaryFile() as file:
		file.write(content)
		file.flush()
		result = subprocess.run(
			[
				*("gpg", "--batch", "--no-symkey-cache", "--pinentry-mode", "loopback"),
				*("--max-output", str(MAXIMUM_CONFIG_SIZE), "--passphrase-fd", "0", "--decrypt", file.name),
			],
			input=key.encode(),
			capture_output=True,
		)
	return result.stdout if result.returncode == 0 else None
