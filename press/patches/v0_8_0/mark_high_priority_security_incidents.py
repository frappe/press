# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe

# Breach types where the attacker changed something on the site
HIGH_PRIORITY_BREACH_TYPES = (
	"Server Script Created or Changed",
	"API Key Created",
	"AI Tools Called",
	"User Records Changed",
)


def execute():
	incident = frappe.qb.DocType("Site Security Incident")
	breach = frappe.qb.DocType("Site Security Incident Breach")
	names = (
		frappe.qb.from_(incident)
		.join(breach)
		.on((breach.parent == incident.name) & (breach.parenttype == "Site Security Incident"))
		.select(incident.name)
		.distinct()
		.where(incident.confidence == "Confirmed")
		.where(incident.status == "Uncommunicated")
		.where(breach.breach_type.isin(HIGH_PRIORITY_BREACH_TYPES))
		.run(pluck=True)
	)
	if names:
		frappe.db.set_value(
			"Site Security Incident",
			{"name": ("in", names)},
			"confidence",
			"High Priority",
			update_modified=False,
		)
