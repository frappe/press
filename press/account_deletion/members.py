# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""The members of the teams that a deleted user owned.

A member who is in no other team has no use for their account, so it is deleted with the teams.
Each such member gets an Account Deletion Request of their own, linked to the owner's request.
It runs the same steps and retries, and sends no email, because the member did not ask for it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import frappe
from frappe.utils import now_datetime

from press.utils.deleted_user import DELETED_USER

if TYPE_CHECKING:
	from press.press.doctype.account_deletion_request.account_deletion_request import (
		AccountDeletionRequest,
	)


class TeamMembers:
	def __init__(self, request: AccountDeletionRequest):
		self.request = request
		self.owner = str(request.email)

	def record(self, owned_teams: list[str]):
		"""On each run until the erasure of the teams removes the members, so a member who left is not kept."""
		rows = get_members(owned_teams, self.owner)
		self.request.db_set(
			"members", "\n".join(f"{team} {user}" for team, user in sorted(rows)), commit=True
		)

	def get_recorded(self) -> list[tuple[str, str]]:
		lines = (self.request.members or "").splitlines()
		return [tuple(line.split(" ", 1)) for line in lines if line]  # type: ignore[misc]

	def delete_accounts(self) -> list[str]:
		"""Run after the teams are erased, so a member of only these teams is in no team now."""
		teams_of: dict[str, list[str]] = {}
		for team, user in self.get_recorded():
			teams_of.setdefault(user, []).append(team)
		return [self.create_request(user, teams) for user, teams in teams_of.items() if is_alone(user)]

	def create_request(self, user: str, teams: list[str]) -> str:
		request = frappe.get_doc(
			{
				"doctype": self.request.doctype,
				"email": user,
				"verification": f"A member of the teams of {self.request.name}, and of no other team.",
				"status": "Confirmed",
				"deleted_with": self.request.name,
				# The member's erasure covers the large tables of these teams, which they left
				"teams": "\n".join(sorted(self.get_current_name(team) for team in teams)),
				"verified_by": self.request.verified_by,
				"verified_on": now_datetime(),
			}
		)
		request.flags.starting_deletion = True
		request.insert()
		# Press rejects every request of a disabled user, so the sessions stop at once
		frappe.db.set_value("User", user, "enabled", 0)
		return str(request.name)

	def get_current_name(self, team: str) -> str:
		"""A legacy team carried the owner's email as its name, and has the request's name now."""
		# The database compares names without case
		if team.lower() == self.owner.lower() and not frappe.db.exists("Team", team):
			return str(self.request.name)
		return team


def get_members(teams: list[str], owner: str) -> set[tuple[str, str]]:
	"""Each team with each of its members, without the owner."""
	if not teams:
		return set()
	skipped = (owner, DELETED_USER, *frappe.STANDARD_USERS)
	filters = {"parenttype": "Team", "parent": ("in", teams), "user": ("not in", skipped)}
	return set(frappe.get_all("Team Member", filters, ["parent", "user"], as_list=True))


def is_alone(user: str) -> bool:
	"""The user still has an account, is in no team, owns no team, and has no open request."""
	open_request = {"email": user, "status": ("!=", "Deleted")}
	return bool(
		frappe.db.exists("User", user)
		and not frappe.db.exists("Team Member", {"parenttype": "Team", "user": user})
		and not frappe.db.exists("Team", {"user": user})
		and not frappe.db.exists("Account Deletion Request", open_request)
	)
