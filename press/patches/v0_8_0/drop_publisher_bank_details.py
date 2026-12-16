import frappe

COLUMNS = ("bank_account_holder_name", "bank_account_number", "other_bank_details")


def execute():
	"""Model sync keeps the columns of removed fields, so drop them to delete the bank details."""
	for column in COLUMNS:
		if frappe.db.has_column("Marketplace Publisher Profile", column):
			drop = f"ALTER TABLE `tabMarketplace Publisher Profile` DROP COLUMN `{column}`"
			frappe.db.sql_ddl(drop)  # nosemgrep: frappe-using-db-sql
