# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""The placeholder user that takes the place of deleted users."""

import frappe
from frappe import _

DELETED_USER = "deleted-user@frappe.cloud"
# A LIKE pattern for the placeholder, and for the users that older deletions renamed to deleted-user-<n>
DELETED_USERS = "deleted-user%@frappe.cloud"
REDACTED = "REDACTED"


def create_deleted_user():
	if frappe.db.exists("User", DELETED_USER):
		return

	frappe.get_doc(
		{
			"doctype": "User",
			"email": DELETED_USER,
			"first_name": "Deleted",
			"last_name": "User",
			"enabled": 0,
			"user_type": "Website User",
			"send_welcome_email": 0,
		}
	).insert(ignore_permissions=True)


def validate_deleted_user(user):
	"""The placeholder must never sign in or get access."""
	if user.name != DELETED_USER or user.is_new():
		return

	if user.enabled or user.get("roles") or user.get("new_password") or user.api_key:
		frappe.throw(
			_("{0} takes the place of deleted users. It cannot sign in or have roles.").format(DELETED_USER)
		)


def validate_deleted_user_trash(user):
	if user.name == DELETED_USER:
		frappe.throw(_("{0} takes the place of deleted users. It cannot be deleted.").format(DELETED_USER))


def is_deleted_user(user: str) -> bool:
	"""Matches DELETED_USERS."""
	return user.startswith("deleted-user") and user.endswith("@frappe.cloud")
