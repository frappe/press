"""Retention for Console Log, the audit log of the System Console."""

import frappe
from frappe.desk.doctype.console_log.console_log import ConsoleLog
from frappe.utils import add_days, now_datetime


class PressConsoleLog(ConsoleLog):
	@staticmethod
	def clear_old_logs(days: int = 365):
		"""A script can hold personal data. Frappe blocks deleting one log, so Log Settings deletes in bulk."""
		frappe.db.delete("Console Log", {"creation": ("<", add_days(now_datetime(), -days))})
