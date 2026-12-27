# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe


def execute():
	# Records so far were created on 27 December 2026, so a team's partner state now matches it then
	partner_teams = frappe.get_all(
		"Team", or_filters={"erpnext_partner": 1, "partner_email": ("is", "set")}, pluck="name"
	)
	if partner_teams:
		frappe.db.set_value(
			"Site Security Incident",
			{"team": ("in", partner_teams)},
			"is_partner_site",
			1,
			update_modified=False,
		)
