import frappe

from press.press.doctype.payment_due_extension.payment_due_extension import (
	remove_payment_due_extension,
	teams_with_running_extension,
)


def execute():
	"""Give every submitted or cancelled extension a status that matches its dates,
	then set each team's flag from its running extension."""
	remove_payment_due_extension()
	frappe.db.set_value(
		"Payment Due Extension",
		{"docstatus": 1, "extension_date": (">=", frappe.utils.today()), "status": ("!=", "Active")},
		"status",
		"Active",
	)
	frappe.db.set_value(
		"Payment Due Extension", {"docstatus": 2, "status": ("!=", "Cancelled")}, "status", "Cancelled"
	)
	sync_team_flags()


def sync_team_flags():
	team = frappe.qb.DocType("Team")
	frappe.qb.update(team).set(team.extend_payment_due_suspension, 1).where(
		team.name.isin(teams_with_running_extension())
	).run()
	frappe.qb.update(team).set(team.extend_payment_due_suspension, 0).where(
		(team.extend_payment_due_suspension == 1) & team.name.notin(teams_with_running_extension())
	).run()
