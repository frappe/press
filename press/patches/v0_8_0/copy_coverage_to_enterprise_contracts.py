import frappe

FIELDS = ("apps_covered", "servers_covered", "sites_covered")


def execute():
	"""Copy apps, servers and sites covered from the plan to contracts made before a contract kept its own."""
	contracts = frappe.get_all(
		"Enterprise Contract", {field: ("is", "not set") for field in FIELDS}, ["name", "plan"]
	)
	for contract in contracts:
		values = frappe.db.get_value("Enterprise Warranty Plan", contract.plan, FIELDS, as_dict=True)
		if values and any(values.values()):
			frappe.db.set_value("Enterprise Contract", contract.name, values, update_modified=False)
