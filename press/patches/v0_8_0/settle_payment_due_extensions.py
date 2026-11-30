import frappe

from press.press.doctype.payment_due_extension.payment_due_extension import PaymentDueExtension


def execute():
	"""Give every submitted or cancelled extension a status that matches its dates.
	Suspension now reads the extension, not the removed Team flag."""
	today = frappe.utils.today()
	for name in frappe.get_all(
		"Payment Due Extension",
		{"docstatus": 1, "extension_date": ("<", today), "status": ("not in", ("Paid", "Expired"))},
		pluck="name",
	):
		PaymentDueExtension("Payment Due Extension", name).close()

	frappe.db.set_value(
		"Payment Due Extension",
		{"docstatus": 1, "extension_date": (">=", today), "status": ("!=", "Active")},
		"status",
		"Active",
	)
	frappe.db.set_value(
		"Payment Due Extension", {"docstatus": 2, "status": ("!=", "Cancelled")}, "status", "Cancelled"
	)
