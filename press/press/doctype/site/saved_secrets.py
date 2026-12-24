# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

from typing import TYPE_CHECKING

import frappe

from press.agent import Agent, AgentRequestSkippedException

if TYPE_CHECKING:
	from press.press.doctype.site.site import Site

MAX_SECRETS = 1000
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


class SavedSecrets:
	"""The passwords and secrets that a site keeps encrypted in its database. Never reads their values."""

	def __init__(self, site: Site):
		self.site = site

	def get_names(self) -> dict:
		results = self._run(f"{SECRET_NAMES_QUERY.strip()};\n{TWO_FACTOR_USERS_QUERY.strip()}") or []
		if not results:
			frappe.throw("We couldn't read the list from your site. Please try again in a few minutes.")
		secrets, two_factor_users = results
		return {
			"secrets": [
				{"doctype": doctype, "name": name, "fieldname": fieldname}
				for doctype, name, fieldname in secrets["output"]["data"]
			],
			"two_factor_users": [user for (user,) in two_factor_users["output"]["data"]],
			"has_more": secrets["truncated"] or two_factor_users["truncated"],
		}

	def reset_login_secrets(self):
		"""Stop every API secret and authenticator app from working, so stolen ones do too."""
		if not self._run(RESET_LOGIN_SECRETS_QUERY.strip(), commit=True):
			frappe.throw(
				"We couldn't reset the API secrets and two-factor login, so we didn't change your encryption key. "
				"Please try again in a few minutes."
			)

	def _run(self, query: str, commit: bool = False) -> list[dict] | None:
		try:
			response = Agent(self.site.server).run_sql_query_in_database(
				self.site,
				query,
				commit,
				max_rows=MAX_SECRETS,
				max_statement_time=MAX_STATEMENT_TIME_SECONDS,
			)
		except AgentRequestSkippedException:
			return None
		return response["data"] if response and response.get("success") else None
