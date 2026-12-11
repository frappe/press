# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import datetime
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, now_datetime

from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.troubleshoot_conversation.retention import (
	delete_old_conversations,
	retention_cutoff,
)
from press.press.doctype.troubleshoot_conversation.troubleshoot_conversation import (
	TroubleshootConversation,
)

RETENTION = "press.press.doctype.troubleshoot_conversation.retention"


class TestRetention(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_team()

	def tearDown(self):
		frappe.db.rollback()

	def create_chat(self, idle_days: int) -> str:
		"""A conversation with a question and a filed-ticket record, last active idle_days ago."""
		doc = TroubleshootConversation(
			{
				"doctype": "Troubleshoot Conversation",
				"team": self.team.name,
				"user": self.team.user,
				"provider": "OpenAI",
			}
		).insert(ignore_permissions=True)
		doc.add_message({"role": "user", "content": "Why is my site slow?"})
		frappe.get_doc(
			{"doctype": "Troubleshoot Support Ticket", "conversation": doc.name, "draft": "call-1"}
		).insert(ignore_permissions=True)
		last_active = add_days(now_datetime(), -idle_days)
		frappe.db.set_value(doc.doctype, doc.name, "modified", last_active, update_modified=False)
		return doc.name

	def records_of(self, name: str) -> tuple[bool, int, int]:
		return (
			bool(frappe.db.exists("Troubleshoot Conversation", name)),
			frappe.db.count("Troubleshoot Message", {"conversation": name}),
			frappe.db.count("Troubleshoot Support Ticket", {"conversation": name}),
		)

	def test_a_chat_idle_for_more_than_30_days_goes_with_its_messages_and_ticket_records(self):
		old = self.create_chat(idle_days=45)

		delete_old_conversations()

		self.assertEqual(self.records_of(old), (False, 0, 0))

	def test_a_chat_active_in_the_last_30_days_is_kept_whole(self):
		recent = self.create_chat(idle_days=10)

		delete_old_conversations()

		self.assertEqual(self.records_of(recent), (True, 1, 1))

	def test_the_cutoff_is_30_days_ago_in_the_middle_of_a_month(self):
		now = datetime.datetime(2026, 12, 15, 10, 0)
		with (
			patch(f"{RETENTION}.now_datetime", return_value=now),
			patch(f"{RETENTION}.getdate", return_value=now.date()),
		):
			self.assertEqual(retention_cutoff(), datetime.datetime(2026, 11, 15, 10, 0))

	def test_the_cutoff_never_reaches_into_this_month_whose_costs_the_monthly_limit_counts(self):
		# On the 31st, 30 days ago is the 1st of the same month
		now = datetime.datetime(2026, 12, 31, 10, 0)
		with (
			patch(f"{RETENTION}.now_datetime", return_value=now),
			patch(f"{RETENTION}.getdate", return_value=now.date()),
		):
			self.assertEqual(retention_cutoff(), datetime.datetime(2026, 12, 1, 0, 0))
