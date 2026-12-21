# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""The email of a deleted user in Data fields and change history, which the user erasure does not cover.

`TeamRedaction` redacts these records in the teams that the user owns. In the other teams of the user,
only the user's part goes.
"""

from __future__ import annotations

import frappe

from press.account_deletion.team_redaction import redact_account_requests
from press.account_deletion.versions import redact_versions, with_json_escapes
from press.utils.deleted_user import DELETED_USER


class UserRecordRedaction:
	def __init__(self, email: str, teams: list[str]):
		self.email = email
		self.teams = sorted(set(teams))

	def redact(self):
		self.redact_signups()
		self.remove_from_invitations()
		self.redact_payment_disputes()
		self.redact_team_history()

	def redact_signups(self):
		# A legacy team carries the owner's email as its name
		signups = find("Account Request", "email", self.email) + find("Account Request", "team", self.email)
		redact_account_requests(sorted(set(signups)))

	def remove_from_invitations(self):
		"""The invitee keeps the invitation. Its key goes, so no one accepts an invitation without a sender."""
		for name in find("Account Request", "invited_by", self.email):
			values = {"invited_by": None, "request_key": None}
			frappe.db.set_value("Account Request", name, values, update_modified=False)

	def redact_payment_disputes(self):
		for name in find("Payment Dispute", "email", self.email):
			frappe.db.set_value("Payment Dispute", name, "email", DELETED_USER, update_modified=False)

	def redact_team_history(self):
		"""The history of a team keeps the emails of its owner and members."""
		if self.teams:
			secrets = [(value, DELETED_USER) for value in dict.fromkeys([self.email, self.email.lower()])]
			redact_versions("Team", self.teams, with_json_escapes(secrets), containing=self.email)


@frappe.read_only()
def find(doctype: str, fieldname: str, email: str) -> list[str]:
	"""Read the names first. An update that scans a table without an index locks every row it reads."""
	return frappe.get_all(doctype, {fieldname: email}, pluck="name")
