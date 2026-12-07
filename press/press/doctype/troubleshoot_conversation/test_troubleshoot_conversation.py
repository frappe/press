# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.troubleshoot_conversation.troubleshoot_conversation import (
	TroubleshootConversation,
)

TOOL_USE = {
	"type": "tool_use",
	"id": "toolu_01",
	"name": "get_document",
	"input": {"doctype": "Site", "name": "example.frappe.cloud"},
}
TOOL_RESULT = {"type": "tool_result", "tool_use_id": "toolu_01", "content": '{"status": "Active"}'}
THINKING = {"type": "thinking", "thinking": "", "signature": "c2lnbmF0dXJl"}


def response(*content: dict, **usage: int) -> dict:
	return {
		"id": "msg_01",
		"model": "claude-opus-5-5",
		"stop_reason": "tool_use" if content[-1]["type"] == "tool_use" else "end_turn",
		"content": list(content),
		"usage": usage,
	}


class TestTroubleshootConversation(FrappeTestCase):
	def setUp(self):
		super().setUp()
		team = create_test_team()
		self.conversation = TroubleshootConversation(
			{"doctype": "Troubleshoot Conversation", "team": team.name, "user": team.user}
		).insert()

	def tearDown(self):
		frappe.db.rollback()

	def test_new_conversation_is_tagged_with_the_provider_that_writes_it(self):
		self.assertEqual(self.conversation.provider, "Anthropic")

	def test_transcript_replays_thinking_tool_use_and_tool_result_blocks_in_order(self):
		self.conversation.add_message("user", "My site is slow")
		self.conversation.add_response(response(THINKING, TOOL_USE))
		self.conversation.add_message("user", [TOOL_RESULT])
		self.conversation.add_response(response({"type": "text", "text": "An update ran at 11am."}))

		self.assertEqual(
			self.conversation.transcript(),
			[
				{"role": "user", "content": [{"type": "text", "text": "My site is slow"}]},
				{"role": "assistant", "content": [THINKING, TOOL_USE]},
				{"role": "user", "content": [TOOL_RESULT]},
				{"role": "assistant", "content": [{"type": "text", "text": "An update ran at 11am."}]},
			],
		)

	def test_response_stores_its_model_stop_reason_and_token_usage(self):
		message = self.conversation.add_response(
			response(TOOL_USE, input_tokens=1200, output_tokens=80, cache_read_input_tokens=1000)
		)

		self.assertEqual(
			(message.model, message.stop_reason, message.input_tokens, message.output_tokens),
			("claude-opus-5-5", "tool_use", 1200, 80),
		)
		self.assertEqual(message.cache_read_input_tokens, 1000)

	def test_message_cannot_be_edited_after_it_joins_the_transcript(self):
		message = self.conversation.add_message("user", "My site is slow")
		message.content = '[{"type": "text", "text": "edited"}]'

		with self.assertRaisesRegex(frappe.ValidationError, "can't be changed once it's in the transcript"):
			message.save()

	def test_deleting_a_conversation_deletes_its_messages(self):
		self.conversation.add_message("user", "My site is slow")

		self.conversation.delete()

		self.assertFalse(frappe.db.exists("Troubleshoot Message", {"conversation": self.conversation.name}))
