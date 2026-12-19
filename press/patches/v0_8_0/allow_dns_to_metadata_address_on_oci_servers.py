import frappe

from press.press.doctype.server.server import Server


def execute():
	"""OCI serves DNS on the metadata address, which the DOCKER-USER rule of 0e77c7138a drops."""
	for name in frappe.get_all("Server", {"provider": "OCI", "status": "Active"}, pluck="name"):
		# Queues the play, so migrate does not wait for the servers
		Server("Server", name).setup_iptables()
