# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe


def execute():
	frappe.db.set_value(
		"Site Security Incident",
		{"status": "Awaiting Customer Acknowledgement"},
		"status",
		"Communication Sent",
		update_modified=False,
	)
