# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Troubleshoot keeps a chat for 30 days after its last message, as its data notice says."""

import datetime

import frappe
from frappe.utils import add_days, get_datetime, get_first_day, getdate, now_datetime

from press.utils.jobs import has_job_timeout_exceeded

RETENTION_DAYS = 30
BATCH_SIZE = 500


def delete_old_conversations():
	"""Daily: delete the chats idle for 30 days or more, with their messages and filed-ticket records."""
	cutoff = retention_cutoff()
	while names := frappe.get_all(
		"Troubleshoot Conversation", filters={"modified": ("<", cutoff)}, pluck="name", limit=BATCH_SIZE
	):
		delete_records_of(names)
		frappe.db.delete("Troubleshoot Conversation", {"name": ("in", names)})
		# Tests run in one transaction that they roll back at the end
		if not frappe.flags.in_test:
			frappe.db.commit()  # nosemgrep
		if has_job_timeout_exceeded():
			return


def delete_records_of(conversations: list[str]):
	"""The messages and filed-ticket records of conversations, which go with them."""
	frappe.db.delete("Troubleshoot Message", {"conversation": ("in", conversations)})
	frappe.db.delete("Troubleshoot Support Ticket", {"conversation": ("in", conversations)})


def retention_cutoff() -> datetime.datetime:
	"""30 days ago, but never in this month: the monthly limit adds up this month's message costs."""
	return min(add_days(now_datetime(), -RETENTION_DAYS), get_datetime(get_first_day(getdate())))
