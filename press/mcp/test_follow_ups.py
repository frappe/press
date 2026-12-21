# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from frappe.tests.utils import FrappeTestCase

from press.mcp.follow_ups import follow_ups, from_call


class TestFollowUps(FrappeTestCase):
	def test_keeps_the_models_first_three_replies_as_written(self):
		replies = ["One", "Write me a support ticket", "Three", "Four"]
		self.assertEqual(follow_ups(replies), ["One", "Write me a support ticket", "Three"])

	def test_drops_blanks_and_repeats_case_ignored(self):
		replies = ["  ", "Check  logs", "check logs", "Read the code"]
		self.assertEqual(follow_ups(replies), ["Check logs", "Read the code"])

	def test_cuts_a_long_reply(self):
		self.assertEqual(len(follow_ups(["x" * 500])[0]), 120)

	def test_a_call_with_broken_arguments_offers_no_replies(self):
		call = {"function": {"name": "suggest_follow_ups", "arguments": "{not json"}}
		self.assertEqual(from_call(call), [])
		self.assertEqual(follow_ups("not a list"), [])
