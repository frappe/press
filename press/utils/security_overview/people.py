# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import frappe
from frappe import _

from .step import Step, count


class People:
	def __init__(self, team: str):
		self.team = team
		self.data: dict = {
			"enforce_2fa": bool(frappe.db.get_value("Team", team, "enforce_2fa")),
			"members": self.get_members(),
			"invitations": self.get_invitations(),
		}

	def get_members(self) -> list[frappe._dict]:
		User = frappe.qb.DocType("User")
		TwoFactor = frappe.qb.DocType("User 2FA")
		owner = frappe.db.get_value("Team", self.team, "user")
		admins = self.get_admins()
		members = (
			frappe.qb.from_(User)
			.left_join(TwoFactor)
			.on(TwoFactor.user == User.name)
			.select(User.name, User.full_name, TwoFactor.enabled.as_("has_2fa"))
			.where(User.name.isin(get_team_users(self.team)))
			.orderby(User.full_name)
			.run(as_dict=True)
		)
		for member in members:
			is_admin = member.name in admins
			member.role = "Owner" if member.name == owner else "Admin" if is_admin else "Member"
		return members

	def get_admins(self) -> list[str]:
		Role = frappe.qb.DocType("Press Role")
		RoleUser = frappe.qb.DocType("Press Role User")
		return (
			frappe.qb.from_(RoleUser)
			.join(Role)
			.on(Role.name == RoleUser.parent)
			.select(RoleUser.user)
			.where((Role.team == self.team) & (Role.admin_access == 1))
			.run(pluck=True)
		)

	def get_invitations(self) -> list[dict]:
		from press.press.doctype.team.team_members import get_invitations

		return [{"email": row.email, "expires_on": row.date} for row in get_invitations(self.team)]

	def steps(self) -> list[Step]:
		# Press already refuses members without 2FA when the team enforces it
		if self.data["enforce_2fa"] or len(self.data["members"]) < 2:
			return []
		without_2fa = [
			member
			for member in self.data["members"]
			if not member.has_2fa and member.name != frappe.session.user
		]
		text = _('Turn on "Enforce 2FA" in the team settings, so that every member must use it.')
		if not without_2fa:
			title = _("Two-factor login is not required for your team")
			return [Step(priority="Low", title=title, text=text, target="/settings/team")]
		title = count(without_2fa, "team member does", "team members do") + " not use two-factor login"
		return [Step(priority="High", title=title, text=text, target="/settings/team")]


def get_own_steps(team: str) -> list[Step]:
	"""Every member gets this step, also one who can't see the other members."""
	user = frappe.session.user
	if user not in get_team_users(team) or frappe.db.exists("User 2FA", {"user": user, "enabled": 1}):
		return []
	return [
		Step(
			priority="High",
			title=_("You don't use two-factor login"),
			text=_("With it, a stolen password is not enough to open your account."),
			target="/settings/profile",
		)
	]


def get_team_users(team: str) -> list[str]:
	members = frappe.get_all("Team Member", {"parenttype": "Team", "parent": team}, pluck="user")
	return list({*members, frappe.db.get_value("Team", team, "user")})
