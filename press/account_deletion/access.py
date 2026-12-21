# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe

from press.utils.deleted_user import is_deleted_user


def is_team_marked_for_deletion(team: str) -> bool:
	"""The owner confirmed the deletion of their account, or it is done."""
	owner = frappe.db.get_value("Team", team, "user")
	if not owner:
		return False
	confirmed = {"email": owner, "status": "Pending Approval"}
	return is_deleted_user(owner) or bool(frappe.db.exists("Personal Data Deletion Request", confirmed))
