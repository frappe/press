import frappe

DOCTYPES = (
	"Site Analytics",
	"Site Analytics User",
	"Site Analytics Login",
	"Site Analytics Active",
	"Site Analytics DocType",
	"Site Analytics App",
)


def execute():
	for doctype in DOCTYPES:
		frappe.delete_doc("DocType", doctype, force=True, ignore_missing=True)
		frappe.db.sql_ddl(f"DROP TABLE IF EXISTS `tab{doctype}`")
