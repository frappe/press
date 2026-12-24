# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import time

import frappe
from frappe.model.document import Document
from frappe.utils import add_days, now_datetime

from press.security import ip_blocklist, ip_blocklist_push


class NetworkBlocklist(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		artex_networks: DF.Code | None
		failed_servers: DF.Code | None
		networks: DF.Code | None
		spamhaus_networks: DF.Code | None
		total: DF.Int
		updated_servers: DF.Int
	# end: auto-generated types

	@staticmethod
	def clear_old_logs(days: int = 30):
		frappe.db.delete("Network Blocklist", {"creation": ("<", add_days(now_datetime(), -days))})

	def autoname(self):
		"""Unix time. A second list in the same second gets the next free second."""
		name = int(time.time())
		while frappe.db.exists("Network Blocklist", str(name)):
			name += 1
		self.name = str(name)

	def validate(self):
		downloaded = f"{self.spamhaus_networks or ''}\n{self.artex_networks or ''}"
		networks = ip_blocklist.blockable_networks(downloaded.split())
		self.networks = "\n".join(networks)
		self.total = len(networks)

	def after_insert(self):
		self.sync_cloudflare()
		if self.networks != self.get_previous_networks():
			ip_blocklist_push.push_after_commit()

	def get_previous_networks(self) -> str | None:
		return frappe.db.get_value(
			"Network Blocklist", {"name": ("!=", self.name)}, "networks", order_by="creation desc"
		)

	def sync_cloudflare(self):
		if frappe.db.get_single_value("Press Settings", "cloudflare_ip_list_id"):
			frappe.enqueue(
				"press.security.cloudflare.sync_ip_blocklist", queue="short", enqueue_after_commit=True
			)
