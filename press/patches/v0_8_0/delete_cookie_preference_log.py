"""Nothing sets cookie preferences now, and the logs hold visitor IP addresses."""

import frappe

DOCTYPE = "Cookie Preference Log"


def execute():
	frappe.db.delete("Deleted Document", {"deleted_doctype": DOCTYPE})
	frappe.delete_doc("DocType", DOCTYPE, ignore_missing=True, force=True)
	frappe.db.sql_ddl(f"DROP TABLE IF EXISTS `tab{DOCTYPE}`")  # nosemgrep: frappe-using-db-sql
