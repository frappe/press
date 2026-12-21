# Copyright (c) 2023, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document
from frappe.utils import add_days, now_datetime


class AnsibleConsoleLog(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from press.press.doctype.ansible_console_output.ansible_console_output import (
			AnsibleConsoleOutput,
		)

		command: DF.Code | None
		error: DF.Code | None
		inventory: DF.Code | None
		output: DF.Table[AnsibleConsoleOutput]
	# end: auto-generated types

	@staticmethod
	def clear_old_logs(days: int = 365):
		"""The inventory, the command and its output can hold data from the servers."""
		old = {"creation": ("<", add_days(now_datetime(), -days))}
		names = frappe.get_all("Ansible Console Log", filters=old, pluck="name")
		if names:
			frappe.db.delete(
				"Ansible Console Output", {"parenttype": "Ansible Console Log", "parent": ("in", names)}
			)
			frappe.db.delete("Ansible Console Log", {"name": ("in", names)})
