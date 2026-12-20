# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json
import re
import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, now_datetime

from press.api.tests.test_troubleshoot import configure_model, enable_troubleshoot, sign_in
from press.mcp import frappe_mcp
from press.mcp.test_bench_code import create_bench_record, create_group_record
from press.mcp.test_github_code import TREE, tree_url
from press.press.doctype.press_role.test_press_role import create_test_site_record
from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.troubleshoot_conversation.chat_model import ChatModel
from press.press.doctype.troubleshoot_conversation.test_troubleshoot_conversation import (
	NO_ACCESS,
	QUESTION,
	openai_response,
)
from press.press.doctype.troubleshoot_conversation.troubleshoot_conversation import (
	BENCH_TOOLS,
	CHAT_TOO_LONG,
	CUT_OFF_NOTE,
	CUT_OFF_SUFFIX,
	DATABASE_TOOL,
	REPEATED_FAILURE,
	SHORTENED_RESULT,
	STOPPED_ANSWER,
	STOPPED_CALL,
	UNCOUNTED_TOKENS,
	TroubleshootConversation,
	access_tools,
	in_utc,
)
from press.press.doctype.troubleshoot_settings.test_troubleshoot_settings import TEST_PROMPTS

FINAL_ROUND_PROMPT = TEST_PROMPTS["final_round_prompt"]
WRAP_UP_PROMPT = TEST_PROMPTS["wrap_up_prompt"]

CONTROLLER = "press.press.doctype.troubleshoot_conversation.troubleshoot_conversation"
POST = "press.press.doctype.troubleshoot_conversation.chat_model.requests.post"
MAX_ROUNDS = "press.press.doctype.troubleshoot_conversation.troubleshoot_conversation.MAX_ROUNDS"
ENQUEUE = "press.press.doctype.troubleshoot_conversation.troubleshoot_conversation.frappe.enqueue_doc"
TROUBLESHOOT = "press.press.doctype.troubleshoot_conversation.troubleshoot_conversation"


def http(status: int = 200, body: dict | None = None, text: str = "") -> MagicMock:
	return MagicMock(ok=status < 400, status_code=status, json=MagicMock(return_value=body), text=text)


def calls(name: str, arguments: str = "{}") -> MagicMock:
	call = {"id": f"call-{name}", "type": "function", "function": {"name": name, "arguments": arguments}}
	message = {"role": "assistant", "content": None, "tool_calls": [call]}
	return http(body=openai_response(message, "tool_calls"))


def answers(text: str) -> MagicMock:
	return http(body=openai_response({"role": "assistant", "content": text}, "stop"))


def cut(text: str) -> MagicMock:
	return http(body=openai_response({"role": "assistant", "content": text}, "length"))


def too_long() -> MagicMock:
	return http(400, text="This model's maximum context length is 128000 tokens. Please reduce the length.")


@unittest.skipUnless(frappe_mcp, "the assistant's tools need frappe-mcp")
class TestTroubleshootRun(FrappeTestCase):
	def setUp(self):
		super().setUp()
		team = create_test_team()
		enable_troubleshoot(team.name)
		configure_model()
		sign_in(team.user, team.name)
		self.conversation = TroubleshootConversation(
			{
				"doctype": "Troubleshoot Conversation",
				"team": team.name,
				"user": team.user,
				"provider": "OpenAI",
				"status": "Running",
			}
		).insert(ignore_permissions=True)
		self.conversation.add_message(QUESTION)

	def tearDown(self):
		frappe.flags.in_team_context = False
		if hasattr(frappe.local, "request"):
			del frappe.local.request
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def status(self) -> tuple:
		return frappe.db.get_value("Troubleshoot Conversation", self.conversation.name, ["status", "error"])

	def test_every_round_starts_alike_and_ends_with_the_access_and_the_time(self):
		with patch(POST, side_effect=[calls("list_doctypes"), answers("Your site looks fine.")]) as post:
			self.conversation.run()

		first, second = (call.kwargs["json"]["messages"] for call in post.call_args_list)
		# Only what changes goes last, so the gateway can cache everything before it
		self.assertEqual(second[: len(first) - 2], first[:-2])
		for messages in (first, second):
			self.assertEqual(messages[-2], {"role": "system", "content": NO_ACCESS})
			self.assertEqual(messages[-1]["role"], "system")
			self.assertRegex(messages[-1]["content"], r"^The time is \d{4}-\d\d-\d\dT")

	def test_a_question_goes_out_stamped_with_when_it_was_sent_and_is_saved_without_it(self):
		with patch(POST, side_effect=[answers("Your site looks fine.")]) as post:
			self.conversation.run()

		sent = next(m for m in post.call_args.kwargs["json"]["messages"] if m["role"] == "user")
		self.assertRegex(
			sent["content"], rf"^\[Sent \d{{4}}-\d\d-\d\d \d\d:\d\d UTC\] {re.escape(QUESTION['content'])}$"
		)
		self.assertEqual(self.conversation.transcript()[0], QUESTION)
		self.assertEqual(self.conversation.chat_view()[0]["content"], QUESTION["content"])

	def test_a_saved_time_is_stamped_in_utc_whatever_the_system_time_zone(self):
		with patch(f"{CONTROLLER}.get_system_timezone", return_value="Asia/Kolkata"):
			self.assertEqual(in_utc(datetime(2026, 12, 19, 10, 30)), "2026-12-19 05:00 UTC")

	def test_run_calls_the_tools_the_model_asks_for_then_stores_its_answer(self):
		with patch(POST, side_effect=[calls("list_doctypes"), answers("Your site looks fine.")]) as post:
			self.conversation.run()

		transcript = self.conversation.transcript()
		self.assertEqual(
			[message["role"] for message in transcript], ["user", "assistant", "tool", "assistant"]
		)
		self.assertIn('"Site"', transcript[2]["content"])
		self.assertEqual(self.status(), ("Idle", None))
		self.assertEqual(post.call_args.kwargs["json"]["messages"][0]["role"], "system")
		self.assertEqual(
			self.conversation.chat_view()[-1],
			{
				"role": "assistant",
				"content": "Your site looks fine.",
				"stopped": False,
				"steps": [{"label": "list_doctypes", "detail": "{}"}],
				"ticket": None,
				"ticket_reply": None,
				"follow_ups": [],
			},
		)

	def test_the_answer_offers_the_models_follow_ups_and_hides_the_call_from_its_steps(self):
		replies = '{"replies": ["Show me the slowest queries", "Write me a support ticket", "How do I add an index?"]}'
		with patch(POST, side_effect=[calls("suggest_follow_ups", replies), answers("Add an index.")]):
			self.conversation.run()

		answer = self.conversation.chat_view()[-1]
		self.assertEqual(
			answer["follow_ups"],
			["Show me the slowest queries", "Write me a support ticket", "How do I add an index?"],
		)
		self.assertEqual(answer["steps"], [])

	def test_the_models_notes_show_but_its_thinking_is_never_shown_or_sent_back(self):
		call = {"id": "call-1", "type": "function", "function": {"name": "list_doctypes", "arguments": "{}"}}
		thinking = {
			"role": "assistant",
			"content": "Let me see what I can read.",
			"reasoning_content": "The system prompt says to check the plan first.",
			"tool_calls": [call],
		}
		with patch(
			POST, side_effect=[http(body=openai_response(thinking, "tool_calls")), answers("Fine.")]
		) as post:
			self.conversation.run()

		stored = self.conversation.transcript()[1]
		self.assertEqual(stored["reasoning"], "The system prompt says to check the plan first.")
		shown = [
			self.conversation.chat_view()[-1]["steps"],
			self.conversation.progress_view(self.conversation.transcript()[:-1])["steps"],
		]
		note = {"label": "note", "detail": "Let me see what I can read.", "kind": "note"}
		self.assertEqual(shown[0], [note, {"label": "list_doctypes", "detail": "{}"}])
		self.assertEqual(
			shown[1],
			[{**note, "state": "done"}, {"label": "list_doctypes", "detail": "{}", "state": "done"}],
		)
		self.assertNotIn("check the plan first", str(shown))
		sent = post.call_args.kwargs["json"]["messages"]
		self.assertFalse(any("reasoning" in message for message in sent))

	def stop(self):
		"""The user's Stop, as the API makes it while the job runs."""
		TroubleshootConversation("Troubleshoot Conversation", self.conversation.name).stop()

	def test_a_stop_between_rounds_keeps_what_ran_and_drops_the_late_reply(self):
		replies = iter([calls("list_doctypes"), answers("A late answer.")])

		def stopped_before_the_second(*args, **kwargs):
			reply = next(replies)
			if reply.json()["choices"][0]["message"]["content"] == "A late answer.":
				self.stop()
			return reply

		with patch(POST, side_effect=stopped_before_the_second):
			self.conversation.run()

		self.assertEqual(self.status(), ("Idle", None))
		answer = self.conversation.chat_view()[-1]
		self.assertEqual((answer["content"], answer["stopped"]), (STOPPED_ANSWER, True))
		self.assertEqual([step["label"] for step in answer["steps"]], ["list_doctypes"])
		late = frappe.get_all(
			"Troubleshoot Message",
			filters={"conversation": self.conversation.name, "discarded": 1},
			pluck="message",
		)
		self.assertIn("A late answer.", late[0])

	def test_a_stop_during_a_tool_call_keeps_one_result_for_it(self):
		def stopped_while_running(*args, **kwargs):
			self.stop()
			return "The doctypes."

		with (
			patch(POST, side_effect=[calls("list_doctypes")]) as post,
			patch(f"{TROUBLESHOOT}.run_allowed", side_effect=stopped_while_running),
		):
			self.conversation.run()

		results = [m["content"] for m in self.conversation.transcript() if m["role"] == "tool"]
		self.assertEqual(results, [STOPPED_CALL])
		self.assertEqual(post.call_count, 1)
		self.assertEqual(self.status(), ("Idle", None))

	def test_no_write_is_left_uncommitted_while_the_model_replies(self):
		replies = iter([calls("list_doctypes"), cut("A long answer"), answers("Your site looks fine.")])
		pending = []

		def reply(*args, **kwargs):
			pending.append(frappe.db.transaction_writes)
			return next(replies)

		def committed():
			# Tests never commit, so this only counts the writes made since
			frappe.db.transaction_writes = 0

		committed()
		with patch(POST, side_effect=reply), patch(f"{TROUBLESHOOT}.commit", side_effect=committed):
			self.conversation.run()

		# A Stop locks the chat's row, so a write held over a reply would make it wait
		self.assertEqual(pending, [0, 0, 0])
		self.assertEqual(self.status(), ("Idle", None))

	def test_a_stop_while_an_access_request_waits_clears_the_request(self):
		site = f"asked-{frappe.generate_hash(length=6)}.example.com"
		create_test_site_record(site, site.split(".")[0], self.conversation.team)
		asked = json.dumps({"resources": [{"resource_type": "Site", "resource": site, "database": True}]})
		with patch(POST, side_effect=[calls("request_access", asked)]):
			self.conversation.run()

		self.stop()

		self.conversation.reload()
		self.assertEqual((self.conversation.status, self.conversation.access_request), ("Idle", None))
		self.assertEqual(self.conversation.unanswered_calls(), [])

	def test_a_run_a_newer_question_replaced_stops_without_touching_the_chat(self):
		self.conversation.db_set("run_started", now_datetime())
		self.conversation.run_started = add_to_date(now_datetime(), seconds=-30)

		with patch(POST) as post:
			self.conversation.run()

		post.assert_not_called()
		self.assertEqual(self.status(), ("Running", None))

	def test_a_tool_error_goes_back_to_the_model_as_text(self):
		hidden = '{"doctype": "Stripe Payment Method", "name": "any"}'
		with patch(POST, side_effect=[calls("get_document", hidden), answers("I can't read that.")]):
			self.conversation.run()

		self.assertEqual(
			self.conversation.transcript()[2]["content"],
			"Error: Stripe Payment Method is not available to the assistant",
		)

	def test_a_call_that_failed_twice_in_an_answer_is_not_run_again(self):
		hidden = '{"doctype": "Stripe Payment Method", "name": "any"}'
		reordered = '{"name": "any", "doctype": "Stripe Payment Method"}'
		replies = [
			calls("get_document", hidden),
			calls("get_document", reordered),
			calls("get_document", hidden),
		]
		with patch(POST, side_effect=[*replies, answers("I can't read that.")]):
			self.conversation.run()

		results = [m["content"] for m in self.conversation.transcript() if m["role"] == "tool"]
		error = "Error: Stripe Payment Method is not available to the assistant"
		self.assertEqual(results, [error, error, REPEATED_FAILURE])

	def test_failures_of_an_earlier_answer_dont_stop_a_call_in_the_next_one(self):
		hidden = '{"doctype": "Stripe Payment Method", "name": "any"}'
		replies = [
			calls("get_document", hidden),
			calls("get_document", hidden),
			answers("I can't read that."),
		]
		with patch(POST, side_effect=replies):
			self.conversation.run()
		self.conversation.add_message({"role": "user", "content": "Try again"})
		with patch(ENQUEUE):
			self.conversation.start_run()
		with patch(POST, side_effect=[calls("get_document", hidden), answers("Still no.")]):
			self.conversation.run()

		results = [m["content"] for m in self.conversation.transcript() if m["role"] == "tool"]
		self.assertNotIn(REPEATED_FAILURE, results)

	def test_run_marks_the_conversation_failed_when_the_model_endpoint_fails(self):
		with (
			patch(POST, return_value=http(500, text="upstream down")),
			self.assertRaisesRegex(frappe.ValidationError, "returned 500"),
		):
			self.conversation.run()

		self.assertEqual(self.status(), ("Failed", "The model's endpoint returned 500: upstream down"))

	def test_the_last_round_asks_for_an_answer_with_what_the_tools_found(self):
		with (
			patch(MAX_ROUNDS, 2),
			patch(POST, side_effect=[calls("list_doctypes"), answers("Two sites are broken.")]) as post,
		):
			self.conversation.run()

		last_request = post.call_args.kwargs["json"]
		# Tools stay offered, so the request still starts like the cached ones before it
		self.assertEqual(last_request["tool_choice"], "auto")
		self.assertEqual(last_request["messages"][-1], {"role": "system", "content": FINAL_ROUND_PROMPT})
		self.assertEqual(self.status(), ("Idle", None))
		self.assertEqual(self.conversation.transcript()[-1]["content"], "Two sites are broken.")
		self.assertNotIn(FINAL_ROUND_PROMPT, json.dumps(self.conversation.transcript()))

	def test_a_last_round_that_still_calls_tools_gets_one_more_call_without_them(self):
		with (
			patch(MAX_ROUNDS, 1),
			patch(POST, side_effect=[calls("list_doctypes"), answers("Two sites are broken.")]) as post,
		):
			self.conversation.run()

		self.assertEqual(post.call_args.kwargs["json"]["tool_choice"], "none")
		self.assertEqual(
			self.conversation.transcript()[-2]["content"],
			"Error: list_doctypes can't be used now. Only answering is left.",
		)
		self.assertEqual(self.conversation.transcript()[-1]["content"], "Two sites are broken.")
		self.assertEqual(self.status(), ("Idle", None))

	def test_the_round_before_last_offers_and_runs_only_the_draft(self):
		with (
			patch(MAX_ROUNDS, 3),
			patch(
				POST,
				side_effect=[
					calls("list_doctypes"),
					calls("list_doctypes"),
					answers("I couldn't find the cause."),
				],
			) as post,
		):
			self.conversation.run()

		first, wrap_up, _ = (call.kwargs["json"] for call in post.call_args_list)
		# Only the draft is offered, as the wrap-up prompt says
		self.assertEqual([tool["function"]["name"] for tool in wrap_up["tools"]], ["draft_support_ticket"])
		self.assertGreater(len(first["tools"]), 1)
		self.assertEqual(wrap_up["messages"][-1], {"role": "system", "content": WRAP_UP_PROMPT})
		refused = self.conversation.transcript()[-2]["content"]
		self.assertEqual(
			refused,
			"Error: list_doctypes can't be used now. Only draft_support_ticket is left.",
		)
		self.assertEqual(self.status(), ("Idle", None))

	def test_a_run_near_the_context_window_skips_to_the_draft_and_the_answer(self):
		configure_model(troubleshoot_context_tokens=1000)
		with patch(POST, side_effect=[answers("Here is what I found so far.")]) as post:
			self.conversation.run()

		# The system prompt alone fills most of a 1,000-token window, so the first round wraps up
		request = post.call_args.kwargs["json"]
		self.assertEqual(request["messages"][-1], {"role": "system", "content": WRAP_UP_PROMPT})
		self.assertEqual([tool["function"]["name"] for tool in request["tools"]], ["draft_support_ticket"])
		self.assertEqual(self.status(), ("Idle", None))

	def test_a_run_near_its_job_timeout_skips_to_the_draft_and_the_answer(self):
		self.conversation.db_set("run_started", add_to_date(now_datetime(), minutes=-13))
		with patch(POST, side_effect=[answers("Here is what I found so far.")]) as post:
			self.conversation.run()

		request = post.call_args.kwargs["json"]
		self.assertEqual(request["messages"][-1], {"role": "system", "content": WRAP_UP_PROMPT})
		self.assertEqual(self.status(), ("Idle", None))

	def test_a_fresh_run_with_room_in_the_window_investigates_with_every_tool(self):
		self.conversation.db_set("run_started", now_datetime())
		with patch(POST, side_effect=[answers("Your site looks fine.")]) as post:
			self.conversation.run()

		request = post.call_args.kwargs["json"]
		self.assertNotEqual(request["messages"][-1], {"role": "system", "content": WRAP_UP_PROMPT})
		self.assertGreater(len(request["tools"]), 2)

	def test_a_request_too_long_for_the_model_is_answered_without_this_questions_tool_results(self):
		with patch(
			POST, side_effect=[calls("list_doctypes"), too_long(), answers("Your sites look fine.")]
		) as post:
			self.conversation.run()

		retry = post.call_args_list[-1].kwargs["json"]
		self.assertEqual(retry["tool_choice"], "none")
		self.assertEqual(retry["messages"][-1], {"role": "system", "content": FINAL_ROUND_PROMPT})
		tool_results = [m["content"] for m in retry["messages"] if m["role"] == "tool"]
		self.assertEqual(tool_results, [SHORTENED_RESULT])
		# The stored transcript keeps the whole result
		self.assertIn('"Site"', self.conversation.transcript()[2]["content"])
		self.assertEqual(self.conversation.transcript()[-1]["content"], "Your sites look fine.")
		self.assertEqual(self.status(), ("Idle", None))

	def test_a_chat_still_too_long_after_shortening_fails_with_a_clear_message(self):
		with (
			patch(POST, side_effect=[too_long(), too_long()]),
			self.assertRaisesRegex(frappe.ValidationError, "Start a new chat"),
		):
			self.conversation.run()

		self.assertEqual(self.status(), ("Failed", CHAT_TOO_LONG))

	def test_a_cut_off_answer_is_asked_for_again_and_only_the_second_is_shown(self):
		with patch(
			POST, side_effect=[cut("Your site is **Active**. Its latest job is an Up"), answers("Short.")]
		) as post:
			self.conversation.run()

		again = post.call_args_list[-1].kwargs["json"]["messages"]
		self.assertEqual(again[-1], {"role": "system", "content": CUT_OFF_NOTE})
		self.assertEqual(self.conversation.chat_view()[-1]["content"], "Short.")
		stored = frappe.get_all(
			"Troubleshoot Message",
			filters={"conversation": self.conversation.name, "role": "assistant"},
			fields=["discarded", "stop_reason"],
			order_by="creation asc",
		)
		self.assertEqual([(m.discarded, m.stop_reason) for m in stored], [(1, "length"), (0, "stop")])

	def test_an_answer_cut_off_twice_says_so(self):
		with patch(POST, side_effect=[cut("First try"), cut("Second try")]):
			self.conversation.run()

		self.assertEqual(self.conversation.chat_view()[-1]["content"], "Second try" + CUT_OFF_SUFFIX)
		self.assertEqual(self.status(), ("Idle", None))

	def test_each_reply_keeps_the_providers_whole_response(self):
		with patch(POST, side_effect=[answers("Your site looks fine.")]):
			self.conversation.run()

		raw = frappe.db.get_value(
			"Troubleshoot Message",
			{"conversation": self.conversation.name, "role": "assistant"},
			"raw_response",
		)
		self.assertEqual(json.loads(raw)["choices"][0]["finish_reason"], "stop")

	def test_a_chat_whose_questions_and_answers_fill_the_window_takes_no_more_questions(self):
		# About 100k estimated tokens, past 40% of the default 128k window
		self.conversation.add_message({"role": "assistant", "content": "A long answer. " * 20_000})

		with self.assertRaisesRegex(frappe.ValidationError, "Start a new chat"):
			self.conversation.check_room(ChatModel(), "And now?")

	def test_a_window_too_small_for_the_prompts_and_tools_takes_no_questions(self):
		configure_model(troubleshoot_context_tokens=1000)

		with self.assertRaisesRegex(frappe.ValidationError, "can't take questions right now"):
			self.conversation.check_room(ChatModel(), "Is my site up?")

	def test_a_question_leaves_room_for_the_notes_and_stamps_it_doesnt_count(self):
		# 40% of 100k is 40k; the chat estimate fits it only without the allowance
		configure_model(troubleshoot_context_tokens=100_000)
		estimate = 40_000 - UNCOUNTED_TOKENS // 2

		with (
			patch(f"{CONTROLLER}.estimate_tokens", side_effect=[estimate, 100]),
			self.assertRaisesRegex(frappe.ValidationError, "Start a new chat"),
		):
			self.conversation.check_room(ChatModel(), "And now?")

	def test_a_short_chat_takes_a_question(self):
		self.conversation.check_room(ChatModel(), "Is my site up?")

	def pick(self, resource_type: str, resource: str, **switches):
		self.conversation.db_set({"resource_type": resource_type, "resource": resource, **switches})

	def offered(self) -> set[str]:
		return {tool["function"]["name"] for tool in self.conversation.chat_tools()}

	def test_every_tool_is_offered_whatever_the_access(self):
		self.assertLessEqual({*BENCH_TOOLS, DATABASE_TOOL, "request_access"}, self.offered())
		self.pick("Site", "a.example.com", allow_database_queries=0, allow_bench_access=0)
		self.assertLessEqual({*BENCH_TOOLS, DATABASE_TOOL}, self.offered())

	def test_a_run_without_access_sends_every_tool_and_a_note_after_the_chat_saying_to_ask(self):
		with patch(POST, side_effect=[answers("Your site looks fine.")]) as post:
			self.conversation.run()

		request = post.call_args.kwargs["json"]
		names = {tool["function"]["name"] for tool in request["tools"]}
		self.assertLessEqual({*BENCH_TOOLS, DATABASE_TOOL}, names)
		self.assertIn(
			"- read_bench_code, with Bench Access: Read the app code", request["messages"][0]["content"]
		)
		self.assertEqual(request["messages"][-2], {"role": "system", "content": NO_ACCESS})

	def test_the_system_prompt_stays_the_same_when_access_changes_and_the_note_follows_it(self):
		self.pick("Site", "a.example.com", allow_database_queries=0, allow_bench_access=0)
		prompt = self.conversation.system_message()
		self.pick("Site", "a.example.com", allow_database_queries=1, allow_bench_access=0)

		self.assertEqual(self.conversation.system_message(), prompt)
		self.assertIn(
			"Site Database Access: the sites a.example.com.",
			self.conversation.access_note()["content"],
		)

	def test_the_prompt_names_each_tool_that_needs_access_with_its_description(self):
		tools = access_tools()
		self.assertIn(
			"- run_read_only_query, with Site Database Access: Run one read-only SQL query on the site's "
			"database (MariaDB), and get at most 50 rows back.\n",
			tools,
		)
		self.assertIn("- bench_get_processes, with Bench Access: Bench: the status of each process", tools)

	def test_a_bench_call_without_bench_access_is_refused_and_points_to_request_access(self):
		arguments = '{"bench": "bench-1", "tool": "ls", "args": ["frappe"]}'
		with (
			patch(POST, side_effect=[calls("read_bench_code", arguments), answers("I can't read it.")]),
			patch("press.mcp.runner.call_tool") as call_tool,
		):
			self.conversation.run()

		call_tool.assert_not_called()
		result = next(m for m in self.conversation.transcript() if m["role"] == "tool")
		self.assertEqual(
			result["content"],
			"No access: this chat has no Bench Access to Bench bench-1. Call request_access to ask the user.",
		)

	def test_a_database_query_without_access_is_refused_without_running_it(self):
		arguments = json.dumps({"site": "elsewhere.example.com", "query": "SELECT 1"})
		with (
			patch(POST, side_effect=[calls(DATABASE_TOOL, arguments), answers("I can't read it.")]),
			patch("press.mcp.runner.call_tool") as call_tool,
		):
			self.conversation.run()

		call_tool.assert_not_called()
		result = next(m for m in self.conversation.transcript() if m["role"] == "tool")
		self.assertEqual(
			result["content"],
			"No access: this chat has no Site Database Access to Site elsewhere.example.com. Call "
			"request_access to ask the user.",
		)

	def test_a_bench_outside_the_chats_access_is_refused_and_points_to_request_access(self):
		team = self.conversation.team
		group, other = create_group_record(team), create_group_record(team)
		self.pick("Release Group", group, allow_bench_access=1)
		elsewhere = create_bench_record(team, other)
		arguments = json.dumps({"bench": elsewhere, "tool": "ls", "args": ["frappe"]})
		with (
			patch(POST, side_effect=[calls("read_bench_code", arguments), answers("I can't read it.")]),
			patch("press.mcp.runner.call_tool") as call_tool,
		):
			self.conversation.run()

		call_tool.assert_not_called()
		result = next(m for m in self.conversation.transcript() if m["role"] == "tool")
		self.assertEqual(
			result["content"],
			f"No access: this chat has no Bench Access to Bench {elsewhere}. Call request_access to ask the user.",
		)

	def test_turning_bench_access_off_mid_answer_refuses_the_next_bench_call(self):
		team = self.conversation.team
		group = create_group_record(team)
		bench = create_bench_record(team, group)
		self.pick("Release Group", group, allow_bench_access=1)
		arguments = json.dumps({"bench": bench, "tool": "ls", "args": ["frappe"]})

		def model(*args, **kwargs):
			# The user turns Bench Access off after the first round
			if model.calls == 1:
				frappe.db.set_value(
					"Troubleshoot Conversation", self.conversation.name, "allow_bench_access", 0
				)
			model.calls += 1
			return [
				calls("read_bench_code", arguments),
				calls("read_bench_code", arguments),
				answers("Done."),
			][model.calls - 1]

		model.calls = 0
		with (
			patch(POST, side_effect=model),
			patch("press.mcp.runner.call_tool", return_value="[]") as call_tool,
		):
			self.conversation.run()

		call_tool.assert_called_once()
		results = [m["content"] for m in self.conversation.transcript() if m["role"] == "tool"]
		self.assertEqual(
			results,
			[
				"[]",
				f"No access: this chat has no Bench Access to Bench {bench}. Call request_access to ask the user.",
			],
		)

	def test_a_request_for_access_pauses_the_answer_and_its_wait_is_never_lost(self):
		site = f"asked-{frappe.generate_hash(length=6)}.example.com"
		create_test_site_record(site, site.split(".")[0], self.conversation.team)
		asked = json.dumps(
			{
				"resources": [
					{"resource_type": "Site", "resource": site, "database": True, "reason": "Error Log"}
				]
			}
		)
		with patch(POST, side_effect=[calls("request_access", asked)]):
			self.conversation.run()

		self.conversation.reload()
		self.assertEqual(self.conversation.status, "Waiting")
		self.assertEqual(
			json.loads(self.conversation.access_request),
			[{"resource_type": "Site", "resource": site, "database": 1, "bench": 0, "reason": "Error Log"}],
		)
		frappe.db.set_value(
			"Troubleshoot Conversation",
			self.conversation.name,
			"modified",
			add_to_date(now_datetime(), hours=-3),
			update_modified=False,
		)
		self.conversation.reload()
		self.assertEqual(self.conversation.current_status(), ("Waiting", None))

	def test_two_access_requests_in_one_reply_make_one_request(self):
		sites = [f"asked-{frappe.generate_hash(length=6)}.example.com" for _ in range(2)]
		for site in sites:
			create_test_site_record(site, site.split(".")[0], self.conversation.team)
		requests = [
			{
				"id": f"call-{index}",
				"type": "function",
				"function": {
					"name": "request_access",
					"arguments": json.dumps(
						{"resources": [{"resource_type": "Site", "resource": site, "database": True}]}
					),
				},
			}
			for index, site in enumerate(sites)
		]
		reply = {"role": "assistant", "content": None, "tool_calls": requests}
		with patch(POST, side_effect=[http(body=openai_response(reply, "tool_calls"))]):
			self.conversation.run()

		self.conversation.reload()
		self.assertEqual([row["resource"] for row in json.loads(self.conversation.access_request)], sites)

	def test_the_time_note_gives_the_time_in_the_users_time_zone(self):
		self.conversation.db_set("time_zone", "Asia/Kolkata")
		with patch(POST, side_effect=[answers("Your site looks fine.")]) as post:
			self.conversation.run()

		note = post.call_args.kwargs["json"]["messages"][-1]["content"]
		self.assertRegex(
			note, r"^The time is \d{4}-\d\d-\d\dT.* \(UTC\), which is .* Asia/Kolkata \(UTC\+05:30\)"
		)

	def test_a_round_that_reads_github_waits_for_the_browser_then_goes_on_from_that_round(self):
		reads = calls("read_github_code", '{"repository": "acme/myapp"}')
		with patch(POST, side_effect=[reads]):
			self.conversation.run()

		self.assertEqual(self.status(), ("Waiting", None))
		self.assertEqual(json.loads(self.conversation.browser_fetches), [{"url": tree_url(), "kind": "tree"}])
		# The call has no result until the browser sends the tree
		self.assertEqual([m["role"] for m in self.conversation.transcript()], ["user", "assistant"])

		with patch(ENQUEUE) as enqueue:
			self.conversation.resume_with([{"url": tree_url(), "status": 200, "body": TREE}])
		enqueue.assert_called_once()
		with patch(POST, side_effect=[answers("Your app has one folder.")]) as post:
			self.conversation.run()

		transcript = self.conversation.transcript()
		self.assertEqual([m["role"] for m in transcript], ["user", "assistant", "tool", "assistant"])
		self.assertIn("README.md", transcript[2]["content"])
		self.assertEqual(post.call_count, 1)
		self.assertEqual(self.status(), ("Idle", None))
		self.assertEqual(self.conversation.current_round, 2)

	def test_a_new_question_after_a_stopped_pause_closes_the_calls_left_without_a_result(self):
		reads = calls("read_github_code", '{"repository": "acme/myapp"}')
		with patch(POST, side_effect=[reads]):
			self.conversation.run()

		self.conversation.close_paused_calls()

		self.assertEqual(
			self.conversation.transcript()[-1],
			{"role": "tool", "tool_call_id": "call-read_github_code", "content": STOPPED_CALL},
		)
		self.assertEqual(self.conversation.unanswered_calls(), [])

	def test_the_context_used_is_the_last_replys_input_and_output_tokens_of_the_window(self):
		configure_model(troubleshoot_context_tokens=64_000)
		usage = {"prompt_tokens": 12_000, "completion_tokens": 400}
		reply = http(body=openai_response({"role": "assistant", "content": "Fine."}, "stop", usage))
		with patch(POST, side_effect=[reply]):
			self.conversation.run()

		self.assertEqual(self.conversation.context_usage(), {"used": 12_400, "window": 64_000})
