# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from frappe.tests.utils import FrappeTestCase

from press.mcp.follow_ups import TICKET_REPLY, follow_ups, from_call


class TestFollowUps(FrappeTestCase):
	def test_keeps_two_model_replies_and_always_ends_with_the_ticket_reply(self):
		self.assertEqual(follow_ups(["One", "Two", "Three"]), ["One", "Two", TICKET_REPLY])

	def test_drops_the_models_own_ticket_reply_blanks_and_repeats(self):
		replies = ["write me a support ticket", "  ", "Check  logs", "Check logs", "Read the code"]
		self.assertEqual(follow_ups(replies), ["Check logs", "Read the code", TICKET_REPLY])

	def test_cuts_a_long_reply(self):
		self.assertEqual(len(follow_ups(["x" * 500])[0]), 120)

	def test_a_call_with_broken_arguments_still_offers_the_ticket_reply(self):
		call = {"function": {"name": "suggest_follow_ups", "arguments": "{not json"}}
		self.assertEqual(from_call(call), [TICKET_REPLY])
		self.assertEqual(follow_ups("not a list"), [TICKET_REPLY])
