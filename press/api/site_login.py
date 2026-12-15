# Copyright (c) 2025, Frappe and contributors
# For license information, please see license.txt

import frappe


@frappe.whitelist(allow_guest=True, methods=["POST"])
def sync_product_site_user(**data):
	"""Accept and drop user updates from the webhook on existing product sites.

	Do not rename or remove: product sites still post to this path.
	"""
