# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe


def is_team_marked_for_deletion(team: str) -> bool:
	return bool(
		frappe.db.exists(
			"Team Deletion Request",
			{
				"team": team,
				"status": ("in", ["Deletion Verified", "Processing Deletion", "Failed", "Deleted"]),
			},
		)
	)
