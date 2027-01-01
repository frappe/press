# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe

from press.press.doctype.site_security_incident.site_security_incident import (
	CUSTOMER_STEPS,
	RESPONSE_ACTIONS,
)

DOCTYPE = "Site Security Incident"


def execute():
	# Migrate turns the old checkbox values into the text "1" and "0".
	for field in [*RESPONSE_ACTIONS, *CUSTOMER_STEPS]:
		frappe.db.set_value(DOCTYPE, {field: "1"}, field, "Completed", update_modified=False)
		frappe.db.set_value(DOCTYPE, {field: ("in", ["0", ""])}, field, "Pending", update_modified=False)
		frappe.db.set_value(DOCTYPE, {field: ("is", "not set")}, field, "Pending", update_modified=False)
