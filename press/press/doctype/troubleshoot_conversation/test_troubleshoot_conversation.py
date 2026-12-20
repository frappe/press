# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.troubleshoot_conversation.access import GUIDE
from press.press.doctype.troubleshoot_conversation.troubleshoot_conversation import (
	FEEDBACK_PROMPT,
	FOLLOW_UPS_PROMPT,
	SENT_STAMP_NOTE,
	TOOL_OUTPUT_IS_DATA,
	TroubleshootConversation,
	access_tools,
)
from press.press.doctype.troubleshoot_settings.test_troubleshoot_settings import (
	TEST_PROMPTS,
	configure_settings,
)

QUESTION = {"role": "user", "content": "My site is slow"}
ARGUMENTS = {"doctype": "Site", "name": "example.frappe.cloud"}

# Anthropic Messages API: tool calls and results are content blocks
TOOL_USE = {"type": "tool_use", "id": "toolu_01", "name": "get_document", "input": ARGUMENTS}
TOOL_RESULT = {"type": "tool_result", "tool_use_id": "toolu_01", "content": '{"status": "Active"}'}
THINKING = {"type": "thinking", "thinking": "", "signature": "c2lnbmF0dXJl"}

# OpenAI Chat Completions: tool calls sit beside the content, and each result is a tool message
TOOL_CALL = {
	"id": "call_01",
	"type": "function",
	"function": {"name": "get_document", "arguments": '{"doctype": "Site", "name": "example.frappe.cloud"}'},
}
TOOL_MESSAGE = {"role": "tool", "tool_call_id": "call_01", "content": '{"status": "Active"}'}


def anthropic_response(*content: dict, **usage: int) -> dict:
	return {
		"id": "msg_01",
		"model": "claude-opus-5-5",
		"stop_reason": "tool_use" if content[-1]["type"] == "tool_use" else "end_turn",
		"content": list(content),
		"usage": usage,
	}


def openai_response(message: dict, finish_reason: str, usage: dict | None = None) -> dict:
	return {
		"id": "chatcmpl-01",
		"model": "gpt-5",
		"choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
		"usage": usage or {},
	}


# The note after the chat, for a chat without any access
NO_ACCESS = (
	"The access this chat has, sent again before each reply. It isn't news: don't mention it to the user "
	"unless they ask, or a call was refused for access. No Site Database Access: the user hasn't allowed it. "
	"Ask for it with request_access if an answer needs it. No Bench Access: the user hasn't allowed it. Ask "
	"for it with request_access if an answer needs it."
)


class TestTroubleshootConversation(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_team()

	def tearDown(self):
		frappe.db.rollback()

	def create_conversation(self, provider: str) -> TroubleshootConversation:
		return TroubleshootConversation(
			{
				"doctype": "Troubleshoot Conversation",
				"team": self.team.name,
				"user": self.team.user,
				"provider": provider,
			}
		).insert()

	def test_anthropic_transcript_replays_thinking_tool_use_and_tool_result_blocks_in_order(self):
		conversation = self.create_conversation("Anthropic")
		conversation.add_message(QUESTION)
		conversation.add_response(anthropic_response(THINKING, TOOL_USE))
		conversation.add_message({"role": "user", "content": [TOOL_RESULT]})
		conversation.add_response(anthropic_response({"type": "text", "text": "An update ran at 11am."}))

		self.assertEqual(
			conversation.transcript(),
			[
				QUESTION,
				{"role": "assistant", "content": [THINKING, TOOL_USE]},
				{"role": "user", "content": [TOOL_RESULT]},
				{"role": "assistant", "content": [{"type": "text", "text": "An update ran at 11am."}]},
			],
		)

	def test_openai_transcript_replays_tool_calls_and_tool_messages_in_order(self):
		conversation = self.create_conversation("OpenAI")
		conversation.add_message(QUESTION)
		called = {"role": "assistant", "content": None, "refusal": None, "tool_calls": [TOOL_CALL]}
		conversation.add_response(openai_response(called, "tool_calls"))
		conversation.add_message(TOOL_MESSAGE)
		answer = {"role": "assistant", "content": "An update ran at 11am.", "annotations": []}
		conversation.add_response(openai_response(answer, "stop"))

		self.assertEqual(
			conversation.transcript(),
			[
				QUESTION,
				{"role": "assistant", "tool_calls": [TOOL_CALL]},
				TOOL_MESSAGE,
				{"role": "assistant", "content": "An update ran at 11am."},
			],
		)

	def test_anthropic_response_stores_its_model_stop_reason_and_token_usage(self):
		configure_settings()
		conversation = self.create_conversation("Anthropic")
		message = conversation.add_response(
			anthropic_response(TOOL_USE, input_tokens=1200, output_tokens=80, cache_read_input_tokens=1000)
		)

		self.assertEqual(
			(message.model, message.stop_reason, message.input_tokens, message.output_tokens),
			("claude-opus-5-5", "tool_use", 1200, 80),
		)
		self.assertEqual(message.cache_read_input_tokens, 1000)
		# Anthropic counts cached tokens apart: 1200 at $2, 1000 at $0.50 and 80 at $8 per million
		self.assertAlmostEqual(message.cost, 0.00354)

	def test_openai_response_stores_prompt_completion_and_cached_tokens(self):
		configure_settings()
		conversation = self.create_conversation("OpenAI")
		usage = {
			"prompt_tokens": 1200,
			"completion_tokens": 80,
			"prompt_tokens_details": {"cached_tokens": 1000},
		}
		message = conversation.add_response(
			openai_response({"role": "assistant", "tool_calls": [TOOL_CALL]}, "tool_calls", usage)
		)

		self.assertEqual(
			(message.model, message.stop_reason, message.input_tokens, message.output_tokens),
			("gpt-5", "tool_calls", 1200, 80),
		)
		self.assertEqual((message.role, message.cache_read_input_tokens), ("assistant", 1000))
		# OpenAI's 1200 prompt tokens include the 1000 cached, so only 200 are at the full price
		self.assertAlmostEqual(message.cost, 0.00154)

	def test_the_model_gets_the_tool_results_of_earlier_questions(self):
		conversation = self.create_conversation("OpenAI")
		earlier_call = {"role": "assistant", "content": None, "tool_calls": [TOOL_CALL]}
		earlier_answer = {"role": "assistant", "content": "The site is active."}
		follow_up = {"role": "user", "content": "Yes, draft a ticket."}
		for message in (QUESTION, earlier_call, TOOL_MESSAGE, earlier_answer, follow_up):
			conversation.add_message(message)
		configure_settings()

		# Between the system prompt, and the access and time notes
		sent = conversation.request_messages([])[1:-2]

		# A follow-up such as "yes" needs what the earlier tools found, not only the answer
		self.assertEqual(
			[message["role"] for message in sent], ["user", "assistant", "tool", "assistant", "user"]
		)
		self.assertEqual(sent[1:4], [earlier_call, TOOL_MESSAGE, earlier_answer])
		self.assertTrue(sent[4]["content"].endswith(follow_up["content"]))

	def test_provider_cannot_change_once_the_conversation_exists(self):
		conversation = self.create_conversation("Anthropic")
		conversation.provider = "OpenAI"

		with self.assertRaisesRegex(frappe.CannotChangeConstantError, "cannot be changed"):
			conversation.save()

	def test_message_cannot_be_edited_after_it_joins_the_transcript(self):
		message = self.create_conversation("OpenAI").add_message(QUESTION)
		message.message = '{"role": "user", "content": "edited"}'

		with self.assertRaisesRegex(frappe.ValidationError, "can't be changed once it's in the transcript"):
			message.save()

	def test_deleting_a_conversation_deletes_its_messages(self):
		conversation = self.create_conversation("OpenAI")
		conversation.add_message(QUESTION)

		conversation.delete()

		self.assertFalse(frappe.db.exists("Troubleshoot Message", {"conversation": conversation.name}))

	def test_system_message_joins_the_prompts_and_the_tool_output_rule(self):
		configure_settings()
		content = self.create_conversation("OpenAI").system_message()["content"]

		team = f"{self.team.user}'s team"
		self.assertEqual(
			content,
			f"Help the team {team}. The user hasn't picked a site, bench or server.\n\n{GUIDE}\n\n"
			f"{access_tools()}\n\n"
			f"{TEST_PROMPTS['press_map_prompt']}\n\n{TEST_PROMPTS['ticket_prompt']}\n\n{TOOL_OUTPUT_IS_DATA}"
			f"\n\n{SENT_STAMP_NOTE}"
			f"\n\n{FEEDBACK_PROMPT}\n\n{FOLLOW_UPS_PROMPT}",
		)
