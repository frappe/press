# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe

from press.press.doctype.security_breach_type.security_breach_type import DECEMBER_2026_BREACH_TYPES


def execute():
	names = [breach_type for breach_type, *_ in DECEMBER_2026_BREACH_TYPES]
	frappe.db.set_value(
		"Security Breach Type", {"name": ("in", names)}, "show_in_dashboard", 1, update_modified=False
	)
