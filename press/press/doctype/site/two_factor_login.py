# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

from typing import TYPE_CHECKING

import frappe

from press.agent import Agent, AgentRequestSkippedException

if TYPE_CHECKING:
	from press.press.doctype.site.site import Site

# Under the Agent's 30s gunicorn timeout
MAX_STATEMENT_TIME_SECONDS = 20
EMAIL_SENT_WITHIN_DAYS = 7

STATE_QUERY = f"""
SELECT
	EXISTS(SELECT 1 FROM `tabSingles`
		WHERE doctype = 'System Settings' AND field = 'enable_two_factor_auth' AND value = '1'),
	EXISTS(SELECT 1 FROM `tabEmail Queue`
		WHERE status = 'Sent' AND modified > NOW() - INTERVAL {EMAIL_SENT_WITHIN_DAYS} DAY)
"""
# Every user has the role All, and Frappe marks it on new sites. Old authenticator secrets may be stolen.
TURN_ON_QUERY = """
DELETE FROM `tabSingles`
WHERE doctype = 'System Settings' AND field IN ('enable_two_factor_auth', 'two_factor_method');
INSERT INTO `tabSingles` (doctype, field, value) VALUES
('System Settings', 'enable_two_factor_auth', '1'), ('System Settings', 'two_factor_method', 'OTP App');
UPDATE `tabRole` SET two_factor_auth = IF(name = 'System Manager', 1, {everyone})
WHERE name IN ('All', 'System Manager');
DELETE FROM `tabDefaultValue` WHERE RIGHT(defkey, 10) = '_otpsecret' OR RIGHT(defkey, 9) = '_otplogin'
"""


class TwoFactorLogin:
	"""Frappe's own two-factor login on a site, turned on from the dashboard."""

	def __init__(self, site: Site):
		self.site = site

	def turn_on(self, everyone: bool = False):
		self._check_can_turn_on()
		if not self._run(TURN_ON_QUERY.format(everyone=int(everyone)), commit=True):
			frappe.throw(
				"We couldn't turn on two-factor login, so nothing has changed. Please try again in a few minutes."
			)

	def _check_can_turn_on(self):
		results = self._run(STATE_QUERY)
		if not results:
			frappe.throw("We couldn't read your site's settings. Please try again in a few minutes.")
		((already_on, sends_email),) = results[0]["output"]["data"]
		if already_on:
			frappe.throw(
				"Two-factor login is already on for this site. To change who needs a code, open the role on your site "
				"and change Two Factor Authentication."
			)
		# Frappe emails each user the steps to set up their app, so without email nobody could log in
		if not sends_email:
			frappe.throw(
				f"Your site hasn't sent any email in the last {EMAIL_SENT_WITHIN_DAYS} days. People get the steps to set "
				"up two-factor login by email, so they could be locked out. Send a test email from your site, then try again."
			)

	def _run(self, query: str, commit: bool = False) -> list[dict] | None:
		try:
			response = Agent(self.site.server).run_sql_query_in_database(
				self.site, query.strip(), commit, max_statement_time=MAX_STATEMENT_TIME_SECONDS
			)
		except AgentRequestSkippedException:
			return None
		return response["data"] if response and response.get("success") else None
