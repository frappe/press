# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt


def get_data():
	return {
		"fieldname": "linked_docname",
		# Names are autoincremented, so a Press Job can share the name of a Cluster Creation.
		"dynamic_links": {"linked_docname": ["Cluster Creation", "linked_doctype"]},
		"internal_links": {"Cluster": "new_cluster_name"},
		"transactions": [{"items": ["Cluster", "Press Workflow"]}],
	}
