# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Frappe Cloud staff read a customer's chat at the customer's own link, read-only, and each view is logged."""

import frappe
from frappe.core.doctype.access_log.access_log import make_access_log

from press.utils.user import is_desk_user

# The page polls while an answer runs, so one view logs once in this window
LOG_EVERY_SECONDS = 60 * 60


def can_read(doc) -> bool:
	"""Staff whose roles read Troubleshoot chats in Desk: System Manager and Press Support Engineer."""
	return is_desk_user() and bool(frappe.has_permission("Troubleshoot Conversation", "read", doc))


def log_view(doc):
	"""An Access Log row for who read whose chat, once an hour per reader and chat."""
	key = f"troubleshoot-staff-view:{frappe.session.user}:{doc.name}"
	if frappe.cache.get_value(key):
		return
	frappe.cache.set_value(key, 1, expires_in_sec=LOG_EVERY_SECONDS)
	make_access_log(doctype=doc.doctype, document=doc.name, method="Troubleshoot staff view")
