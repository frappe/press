# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import base64
from typing import TYPE_CHECKING

import frappe

from press.agent import Agent, AgentRequestSkippedException
from press.press.doctype.site.saved_secret_documents import SecretDocuments
from press.press.doctype.site.saved_secrets_checklist import make_checklist
from press.utils import log_error

if TYPE_CHECKING:
	from press.press.doctype.site.site import Site

ROTATION = "Site Encryption Key Rotation"
BATCH_SIZE = 10_000
PREVIEW_SIZE = 5
JOB_TIMEOUT_SECONDS = 300
RESULT_SECONDS = 3600
# Under the Agent's 30s gunicorn timeout
MAX_STATEMENT_TIME_SECONDS = 20

SECRET_NAMES_QUERY = """
SELECT doctype, name, fieldname FROM `__Auth` WHERE encrypted = 1 ORDER BY doctype, fieldname, name
"""
TWO_FACTOR_USERS_QUERY = """
SELECT LEFT(defkey, CHAR_LENGTH(defkey) - 10) FROM `tabDefaultValue`
WHERE RIGHT(defkey, 10) = '_otpsecret' ORDER BY defkey
"""
# Without _otplogin, Frappe emails the user the steps to set up their authenticator app again
RESET_LOGIN_SECRETS_QUERY = """
DELETE FROM `__Auth` WHERE encrypted = 1 AND doctype = 'User' AND fieldname = 'api_secret';
DELETE FROM `tabDefaultValue` WHERE RIGHT(defkey, 10) = '_otpsecret' OR RIGHT(defkey, 9) = '_otplogin'
"""
# Login passwords are hashed, not encrypted. A reset link that was already sent could set a new one.
RESET_USER_PASSWORDS_QUERY = """
DELETE FROM `__Auth` WHERE doctype = 'User' AND fieldname = 'password';
UPDATE `tabUser` SET reset_password_key = NULL WHERE reset_password_key IS NOT NULL;
DELETE FROM `tabSessions`
"""


TWO_FACTOR_LOGIN = "two-factor login"
DEFAULT_STEPS = (
	"Change this password with the service or app that uses it, then save the new one on your site. "
	"If you don't know what it's for, ask whoever set up your site or the app."
)
STEPS = {
	(
		"User",
		"api_secret",
	): "Other apps connect to your site with it. Open the user, click Generate Keys under "
	"API Access, and give the new secret to the app.",
	(
		"User",
		TWO_FACTOR_LOGIN,
	): "If you reset it, they get an email with the steps the next time they log in. "
	"If not, open the user and click Password > Reset OTP Secret.",
}


class SavedSecrets:
	"""The passwords and secrets that a site keeps in its database. Never reads their values."""

	def __init__(self, site: Site):
		self.site = site

	def start_reading(self):
		if self._get_result().get("status") == "Pending":
			return
		# Expires soon after the job's timeout, so a job that died doesn't block the next one
		self._set_result({"status": "Pending"}, JOB_TIMEOUT_SECONDS + 60)
		frappe.enqueue_doc(
			"Site", self.site.name, "_read_saved_secrets", queue="short", timeout=JOB_TIMEOUT_SECONDS
		)

	def read(self):
		"""Runs in a background job. The dashboard polls for the result."""
		try:
			groups = self.get_groups()
			self._set_checklist(make_checklist(groups) if groups else None)
			preview = [
				{**group, "count": len(group["documents"]), "documents": group["documents"][:PREVIEW_SIZE]}
				for group in groups
			]
			self._set_result({"status": "Success", "groups": preview})
		except Exception:
			self._set_result({"status": "Failure"})
			log_error("Failed to read the saved secrets of a site", doc=self.site)

	def get_preview(self) -> dict:
		result = self._get_result()
		return {
			"status": result.get("status"),
			"groups": result.get("groups", []),
			"last_change": self.get_last_change(),
		}

	def get_last_change(self) -> dict | None:
		"""The latest key change that still has its checklist."""
		file = frappe.get_all(
			"File",
			{"attached_to_doctype": ROTATION, "attached_to_name": ("in", self._rotations())},
			["attached_to_name", "creation"],
			order_by="creation desc",
			limit=1,
		)
		if not file:
			return None
		# The file is saved before the job runs, so the change can still be running or have failed
		job, status = frappe.db.get_value(ROTATION, file[0].attached_to_name, ["agent_job", "status"])
		return {"job": job, "status": status, "changed_on": file[0].creation}

	def get_checklist(self, job: str | None = None) -> dict:
		"""The file kept from the key change that `job` made, or the one just made if there is no job."""
		content = self._get_saved_checklist(job) if job else self.get_cached_checklist()
		if not content:
			frappe.throw("This list is no longer available. Please close this window and open it again.")
		return {"file_name": self.file_name, "content": base64.b64encode(content or b"").decode()}

	def save_checklist(self, rotation: str, content: bytes | None) -> bool:
		"""Keep the names from before a reset, which removes some of them. False if there is no list."""
		if not content:
			return False
		file = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": self.file_name,
				"attached_to_doctype": ROTATION,
				"attached_to_name": rotation,
				"is_private": 1,
				"content": content,
			}
		).insert(ignore_permissions=True)
		# The owner of a file can always open it, even after leaving the team
		file.db_set("owner", "Administrator")
		return True

	def get_groups(self) -> list[dict]:
		names: dict[tuple[str, str], list[str]] = {}
		for doctype, name, fieldname in self._read_all(SECRET_NAMES_QUERY):
			names.setdefault((doctype, fieldname), []).append(name)
		for (user,) in self._read_all(TWO_FACTOR_USERS_QUERY):
			names.setdefault(("User", TWO_FACTOR_LOGIN), []).append(user)
		if not names:
			return []
		documents = SecretDocuments(self.site.name, self._read_all)
		return [
			{
				"doctype": key[0],
				"field": key[1],
				"steps": STEPS.get(key, DEFAULT_STEPS),
				"documents": documents.locate(key[0], names[key]),
			}
			for key in sorted(names)
		]

	def _read_all(self, query: str) -> list:
		"""All rows of an ordered query, read in batches."""
		rows: list = []
		start, truncated = 0, True
		while truncated:
			# One row more than the batch, so the Agent can tell that there are more
			results = self._run(f"{query.strip()} LIMIT {start}, {BATCH_SIZE + 1}") or []
			if not results:
				frappe.throw("Could not read the names from the site's database. Please try again.")
			rows += results[0]["output"]["data"]
			truncated = results[0]["truncated"]
			start += BATCH_SIZE
		return rows

	def _get_saved_checklist(self, job: str) -> bytes | None:
		rotation = frappe.db.get_value(ROTATION, {"site": self.site.name, "agent_job": job})
		file = rotation and frappe.db.get_value(
			"File", {"attached_to_doctype": ROTATION, "attached_to_name": rotation}
		)
		return frappe.get_doc("File", file).get_content() if file else None

	def _rotations(self) -> list[str]:
		return frappe.get_all(ROTATION, {"site": self.site.name}, pluck="name") or [""]

	@property
	def file_name(self) -> str:
		return f"{self.site.name}-passwords-to-change.xlsx"

	@property
	def cache_key(self) -> str:
		# With the team, so a new owner never sees the names that the last one read
		return f"saved_secrets:{self.site.name}:{self.site.team}"

	@property
	def checklist_cache_key(self) -> str:
		# Apart from the result, so a new read that is running or failed doesn't lose the last list
		return f"{self.cache_key}:checklist"

	def _get_result(self) -> dict:
		return frappe.cache.get_value(self.cache_key, expires=True) or {}

	def _set_result(self, result: dict, expires_in: int = RESULT_SECONDS):
		frappe.cache.set_value(self.cache_key, result, expires_in_sec=expires_in)

	def get_cached_checklist(self) -> bytes | None:
		return frappe.cache.get_value(self.checklist_cache_key, expires=True)

	def _set_checklist(self, content: bytes | None):
		frappe.cache.set_value(self.checklist_cache_key, content, expires_in_sec=RESULT_SECONDS)

	def check_list_is_ready(self, checklist: bytes | None):
		"""After a reset, this list is the only place that still has the names it removed."""
		result = self._get_result()
		nothing_saved = result.get("status") == "Success" and not result.get("groups")
		if not checklist and not nothing_saved:
			frappe.throw(
				"We couldn't save the list of what this reset removes, so we didn't change anything. "
				"Please try again, or untick the box to change only the key."
			)

	def reset_login_secrets(self):
		"""Stop every API secret and authenticator app from working, so stolen ones do too."""
		if not self._run(RESET_LOGIN_SECRETS_QUERY.strip(), commit=True):
			frappe.throw(
				"We couldn't reset the API secrets and two-factor login, so we didn't change your encryption key. "
				"Please try again in a few minutes."
			)

	def reset_user_passwords(self):
		"""Users set a new password with the Forgot Password link of the site."""
		if not self._run(RESET_USER_PASSWORDS_QUERY.strip(), commit=True):
			frappe.throw(
				"We couldn't reset the passwords, so nothing has changed. Please try again in a few minutes."
			)

	def _run(self, query: str, commit: bool = False) -> list[dict] | None:
		try:
			response = Agent(self.site.server).run_sql_query_in_database(
				self.site,
				query,
				commit,
				max_rows=BATCH_SIZE,
				max_statement_time=MAX_STATEMENT_TIME_SECONDS,
			)
		except AgentRequestSkippedException:
			return None
		return response["data"] if response and response.get("success") else None
