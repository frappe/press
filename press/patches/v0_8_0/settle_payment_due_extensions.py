import frappe
from frappe.query_builder.functions import Coalesce

from press.press.doctype.payment_due_extension.payment_due_extension import (
	FINAL_STATUSES,
	remove_payment_due_extension,
	teams_with_running_extension,
)


def execute():
	"""Give every submitted or cancelled extension a status that matches its dates,
	then set each team's flag from its running extension."""
	extension = frappe.qb.DocType("Payment Due Extension")
	not_ended = (extension.docstatus == 1) & (extension.extension_date >= frappe.utils.today())
	set_status(not_ended & Coalesce(extension.status, "").notin(FINAL_STATUSES), "Active")
	set_status((extension.docstatus == 2) & (Coalesce(extension.status, "") != "Cancelled"), "Cancelled")
	remove_payment_due_extension()
	sync_team_flags()


def set_status(condition, status: str):
	extension = frappe.qb.DocType("Payment Due Extension")
	frappe.qb.update(extension).set(extension.status, status).where(condition).run()


def sync_team_flags():
	team = frappe.qb.DocType("Team")
	frappe.qb.update(team).set(team.extend_payment_due_suspension, 1).where(
		team.name.isin(teams_with_running_extension())
	).run()
	frappe.qb.update(team).set(team.extend_payment_due_suspension, 0).where(
		(team.extend_payment_due_suspension == 1) & team.name.notin(teams_with_running_extension())
	).run()
