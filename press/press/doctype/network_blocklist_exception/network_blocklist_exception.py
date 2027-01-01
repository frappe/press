# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import ipaddress

import frappe
from frappe.model.document import Document

from press.security import ip_blocklist


class NetworkBlocklistException(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		network: DF.Data
		reason: DF.SmallText
	# end: auto-generated types

	def validate(self):
		network = self.parse_network()
		if ip_blocklist.is_too_wide(network):
			frappe.throw(
				f"{network} is too wide and could unblock most of the list. Enter a smaller network."
			)
		self.network = str(network)

	def parse_network(self):
		try:
			return ipaddress.ip_network(self.network.strip(), strict=False)
		except ValueError:
			frappe.throw(
				f"{self.network} is not an IP address or network. "
				"Enter one IP address or CIDR network, like 203.0.113.7 or 203.0.113.0/24."
			)

	def on_update(self):
		if self.has_value_changed("network"):
			ip_blocklist.rebuild()

	def after_delete(self):
		ip_blocklist.rebuild()
