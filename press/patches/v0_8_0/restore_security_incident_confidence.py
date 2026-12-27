# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe


def execute():
	# High Priority was a Confidence option; the incidents it marked were all Confirmed
	frappe.db.set_value(
		"Site Security Incident",
		{"confidence": "High Priority"},
		{"confidence": "Confirmed", "high_priority": 1},
		update_modified=False,
	)
