# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe

from press.press.doctype.site_security_incident.site_security_incident import get_monthly_subscription


def execute():
	# Records so far were created on 27 December 2026, so today's plans match the incident month
	teams = frappe.get_all(
		"Site Security Incident", filters={"team": ("is", "set")}, pluck="team", distinct=True
	)
	for team in teams:
		currency, amount = get_monthly_subscription(team)
		frappe.db.set_value(
			"Site Security Incident",
			{"team": team},
			{"subscription_currency": currency, "monthly_subscription_amount": amount},
			update_modified=False,
		)
