import frappe

DOCTYPES = ("Site User", "Site User Session")


def execute():
	for doctype in DOCTYPES:
		frappe.delete_doc("DocType", doctype, force=True, ignore_missing=True)
		# delete_doc keeps the table, and Frappe has no API to drop one
		frappe.db.sql_ddl(f"DROP TABLE IF EXISTS `tab{doctype}`")  # nosemgrep: frappe-using-db-sql
