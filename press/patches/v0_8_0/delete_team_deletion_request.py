"""Account deletion runs only through Personal Data Deletion Request now."""

import frappe

DOCTYPES = ("Team Deletion Request", "Team Member Deletion Request", "Team Deletion Step Timing")
IN_PROGRESS = ("Deletion Verified", "Processing Deletion", "Failed")


def execute():
	log_deletions_in_progress()
	for doctype in DOCTYPES:
		# The history of the requests holds team names, and legacy team names are emails
		frappe.db.delete("Version", {"ref_doctype": doctype})
		frappe.db.delete("Comment", {"reference_doctype": doctype})
		frappe.db.delete("Deleted Document", {"deleted_doctype": doctype})
		frappe.delete_doc("DocType", doctype, ignore_missing=True, force=True)
		frappe.db.sql_ddl(f"DROP TABLE IF EXISTS `tab{doctype}`")  # nosemgrep: frappe-using-db-sql


def log_deletions_in_progress():
	"""The old job is gone. Staff finish these with a Personal Data Deletion Request of the owner."""
	doctype = DOCTYPES[0]
	if not frappe.db.table_exists(doctype):
		return
	teams = frappe.get_all(doctype, {"status": ("in", IN_PROGRESS)}, pluck="team")
	if teams:
		frappe.log_error(title=f"Confirmed {doctype} records were removed", message=", ".join(teams))
