# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

import frappe
from frappe.model.document import Document
from frappe.utils import format_date, get_url, getdate

CLOSED_LEAD_STATUSES = ("Won", "Lost", "Junk", "Closed")


class LeadReminder(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		contact: DF.Data | None
		date: DF.Date
		note: DF.SmallText | None
		parent: DF.Data
		parentfield: DF.Data
		parenttype: DF.Data
		sent: DF.Check
		user: DF.Link | None
	# end: auto-generated types

	@property
	def is_due(self) -> bool:
		return getdate(self.date) <= getdate()

	def set_date(self, date: str | None):
		"""Move the reminder. A new date sends it again."""
		if not date:
			frappe.throw("Choose a date for the reminder.")
		if self.date and getdate(date) == getdate(self.date):
			return
		if getdate(date) < getdate():
			frappe.throw("Reminder date cannot be in the past.")

		self.date = getdate(date)
		self.sent = 0

	def set_user(self, user: str | None, team: str):
		"""Who gets the email: a member of the lead's team, or whoever sets the reminder."""
		user = user or frappe.session.user
		if user != frappe.session.user and not is_team_member(user, team):
			frappe.throw("Reminder emails can only go to members of the lead's team.")
		self.user = user


def send_due_reminders():
	"""Mail every reminder that is due. A failed one stays unsent, so the next run retries it."""
	for reminder in get_due_reminders():
		try:
			send_reminder(reminder)
		except Exception:
			frappe.log_error(
				"Failed to send lead reminder",
				reference_doctype="Partner Lead",
				reference_name=reminder.lead,
			)


def get_due_reminders() -> list[dict]:
	Reminder = frappe.qb.DocType("Lead Reminder")
	Lead = frappe.qb.DocType("Partner Lead")
	Team = frappe.qb.DocType("Team")

	return (
		frappe.qb.from_(Reminder)
		.join(Lead)
		.on((Lead.name == Reminder.parent) & (Reminder.parenttype == "Partner Lead"))
		.join(Team)
		.on(Team.name == Lead.partner_team)
		.select(
			Reminder.name,
			Reminder.user,
			Reminder.contact,
			Reminder.note,
			Lead.name.as_("lead"),
			Lead.organization_name,
			Lead.lead_name,
			Lead.partner_team,
			Team.user.as_("team_user"),
		)
		.where(Reminder.date <= getdate())
		.where(Reminder.sent == 0)
		.where(Lead.status.notin(CLOSED_LEAD_STATUSES))
		.where(Team.enabled == 1)
	).run(as_dict=True)


def send_reminder(reminder: dict):
	"""Mail the reminder. With no one left to mail, it is marked sent so it stops retrying."""
	if recipient := get_recipient(reminder):
		mail_reminder(reminder, recipient)
	frappe.db.set_value("Lead Reminder", reminder.name, "sent", 1)


def mail_reminder(reminder: dict, recipient: str):
	organization = reminder.organization_name or reminder.lead_name or reminder.lead
	frappe.sendmail(
		recipients=[recipient],
		subject=f"Reminder: Follow up with {reminder.contact or organization}",
		template="lead_reminder",
		args={
			"organization": organization,
			"contact": reminder.contact,
			"note": reminder.note,
			"last_followup": get_last_followup(reminder.lead),
			"link": get_url(f"/dashboard/partner-lead/{reminder.lead}/deal-info?reminder={reminder.name}"),
		},
	)


def get_last_followup(lead: str) -> dict | None:
	followups = frappe.get_all(
		"Lead Followup",
		{"parent": lead, "parenttype": "Partner Lead", "date": ("is", "set")},
		["date", "spoke_to", "discussion"],
		order_by="date desc, idx desc",
		limit=1,
	)
	if not followups:
		return None
	return {**followups[0], "date": format_date(followups[0].date)}


def get_recipient(reminder: dict) -> str | None:
	"""The chosen person, else the team's owner, else no one."""
	for user in (reminder.user, reminder.team_user):
		if user and can_open_lead(user, reminder.partner_team):
			return user
	return None


def can_open_lead(user: str, team: str) -> bool:
	details = frappe.db.get_value("User", user, ["enabled", "user_type"], as_dict=True)
	if not details or not details.enabled:
		return False
	if details.user_type == "System User":
		return True
	return is_team_member(user, team)


def is_team_member(user: str, team: str) -> bool:
	"""The owner is not always in the members table, so check both."""
	if frappe.db.get_value("Team", team, "user") == user:
		return True
	return bool(frappe.db.exists("Team Member", {"parent": team, "parenttype": "Team", "user": user}))
