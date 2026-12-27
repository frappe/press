# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _

from press.access.utils import is_outside_employee, is_staff
from press.utils import get_current_team
from press.utils.security_overview import SecurityOverview


@frappe.whitelist()
def get_overview() -> dict:
	"""What the current team can do to make its account, sites and servers more secure."""
	team = get_current_team()
	if not can_view_security_page(team):
		frappe.throw(_("You do not have permission to see the security page."), frappe.PermissionError)
	return {**SecurityOverview(team).as_dict(), "is_preview": not is_open_to_customers()}


def can_view_security_page(team: str) -> bool:
	"""Staff see the page of their own team before customers do."""
	# Employees can switch into any team, and this page lists the weak points of one
	if is_outside_employee(team):
		return False
	return is_staff() or is_open_to_customers()


def is_open_to_customers() -> bool:
	return bool(frappe.db.get_single_value("Press Settings", "show_security_page"))
