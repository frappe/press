# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe

from press.press.doctype.site_security_incident.site_security_incident import (
	CUSTOMER_STEPS,
	RESPONSE_ACTIONS,
)


def execute():
	# Migrate turns the old checkbox values into the text "1" and "0".
	for field in [*RESPONSE_ACTIONS, *CUSTOMER_STEPS]:
		frappe.db.sql(
			f"""update `tabSite Security Incident`
			set `{field}` = if(`{field}` = '1', 'Completed', 'Pending')
			where `{field}` in ('0', '1') or `{field}` is null"""
		)
