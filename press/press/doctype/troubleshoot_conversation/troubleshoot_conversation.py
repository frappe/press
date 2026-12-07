# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import json
from datetime import datetime, timezone

import frappe
from frappe.model.document import Document

from press.mcp import runner
from press.press.doctype.troubleshoot_conversation.chat_model import (
	ChatModel,
	tool_calls,
	tool_definitions,
	tool_result,
)
from press.press.doctype.troubleshoot_conversation.helpdesk import Helpdesk
from press.press.doctype.troubleshoot_conversation.ticket_form import ticket
from press.press.doctype.troubleshoot_message.troubleshoot_message import TroubleshootMessage
from press.press.doctype.troubleshoot_support_ticket.troubleshoot_support_ticket import (
	TroubleshootSupportTicket,
)

# The keys an OpenAI assistant message may carry when it is sent back
OPENAI_ASSISTANT_KEYS = ("role", "content", "refusal", "tool_calls")
MAX_ROUNDS = 10
DRAFT_TOOL = "draft_support_ticket"
FINAL_ROUND_PROMPT = (
	"You have used all your tool calls. Answer now with what you found, and say what you couldn't check."
)
WRAP_UP_PROMPT = (
	"Investigating is over: this is your last round with tools, and only the support ticket tools are left. "
	"If the cause is still unknown, the fix needs Frappe Cloud staff, or the user asked for a ticket, "
	"draft one now. Otherwise call no tool."
)
TICKET_TOOLS = {"get_support_ticket_form", DRAFT_TOOL}
SYSTEM_PROMPT = """You are Troubleshoot, the Frappe Cloud assistant. You help a user of the team "{team}" find out why something is wrong with their sites, benches or servers.

- Check facts with the tools before you answer. They see only what this team sees in the dashboard, and all of them only read.
- You can't change anything. When a fix needs an action, tell the user where to do it in the dashboard.
- When the tools can't find the cause, or the fix needs Frappe Cloud staff, read get_support_ticket_form and call draft_support_ticket. It only drafts: the user edits the draft and decides whether to file it. If the user asks for a ticket, draft it before your tool calls run out.
- The time now is {now} (UTC). For tools that take a start and an end, pass ISO 8601 times and the time zone "UTC", unless the user names another one.
- {site}
- Answer briefly, in Markdown: what you found, then what to do. If the tools can't tell, say so."""
# Kept out of SYSTEM_PROMPT's format(), so the rules may hold braces
TICKET_PROMPT = """When you draft a support ticket:
- Always set the product (custom_app) and the module (custom_reference_module), and the sub-module (custom_sub_reference_module) whenever its shown_if holds. Helpdesk sends the ticket to a team by them, and staff can't triage a ticket without them.
- The product is "Frappe Cloud" for a problem with a site, bench, server, billing or the dashboard. Pick an app, such as "ERPNext", only when the problem is in that app's own features.
- Take every value from the field's options in get_support_ticket_form. For the sub-module, use the options listed under the chosen module in options_by_parent.
- Name the site, bench or server the problem is on. Pick the sub-module "Creation" only when creating one failed, because then there is nothing to name.
- Fill every field that is required, or whose required_if holds for your values. Leave the user_only fields empty: the user answers them.
- If the draft returns fields in "missing", draft again with them filled. If only the user knows the value, ask them in your answer.
- Write only what the tools returned. Don't make up links, ticket numbers, log lines or error messages."""


class TroubleshootConversation(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		error: DF.Code | None
		provider: DF.Literal["Anthropic", "OpenAI"]
		site: DF.Link | None
		status: DF.Literal["Idle", "Running", "Failed"]
		team: DF.Link
		title: DF.Data | None
		user: DF.Link
	# end: auto-generated types

	def add_message(self, message: dict) -> TroubleshootMessage:
		"""Append a message in the provider's own format, such as a question or a tool result."""
		return self.insert_message(message)

	def add_response(self, response: dict) -> TroubleshootMessage:
		"""Append the model's reply as the provider's API returned it, with its usage."""
		message, fields = RESPONSE_PARSERS[self.provider](response)
		return self.insert_message(message, **fields)

	def insert_message(self, message: dict, **fields) -> TroubleshootMessage:
		row = TroubleshootMessage(
			{
				"doctype": "Troubleshoot Message",
				"conversation": self.name,
				"role": message["role"],
				"message": json.dumps(message),
				**fields,
			}
		)
		return row.insert(ignore_permissions=True)

	def transcript(self) -> list[dict]:
		"""The messages to send back to the provider's API, oldest first."""
		messages = frappe.get_all(
			"Troubleshoot Message",
			filters={"conversation": self.name},
			order_by="creation asc",
			pluck="message",
		)
		return [json.loads(message) for message in messages]

	def run(self):
		"""Background job: answer the latest question, running the tools that the model asks for."""
		# Work in the conversation's team, which may not be the user's default team
		frappe.local._current_team = frappe.get_doc("Team", self.team)
		frappe.flags.in_team_context = True
		try:
			self.answer()
		except Exception as error:
			rollback()
			self.db_set({"status": "Failed", "error": str(error)})
			commit()
			raise
		self.db_set("status", "Idle")

	def answer(self):
		model = ChatModel()
		tools = tool_definitions(runner.list_tools())
		for attempt in range(1, MAX_ROUNDS + 1):
			nudge, offered, choice = round_plan(attempt, tools)
			response = model.complete([self.system_message(), *self.transcript(), *nudge], offered, choice)
			self.add_response(response)
			for call in tool_calls(response):
				content = runner.call_tool(call["function"]["name"], call["function"]["arguments"])
				self.add_message(tool_result(call, content))
			# A round is saved whole, so a failure never leaves a tool call without its result
			commit()
			if not tool_calls(response):
				return
		frappe.throw(f"Troubleshoot stopped after {MAX_ROUNDS} rounds of tool calls without an answer")

	def system_message(self) -> dict:
		team = frappe.db.get_value("Team", self.team, "team_title") or self.team
		site = f"The user picked the site {self.site}." if self.site else "The user hasn't picked a site."
		now = datetime.now(timezone.utc).isoformat(timespec="seconds")
		prompt = SYSTEM_PROMPT.format(team=team, now=now, site=site)
		return {"role": "system", "content": f"{prompt}\n\n{TICKET_PROMPT}"}

	def chat_view(self) -> list[dict]:
		"""The questions and answers that the chat page shows, with the tool calls and ticket draft behind each."""
		transcript = self.transcript()
		drafts, filed = self.drafts(transcript), self.filed_tickets()
		view, steps, draft = [], [], None
		for message in transcript:
			if message["role"] == "user":
				view.append({"role": "user", "content": message["content"]})
			elif message["role"] == "tool" and message["tool_call_id"] in drafts:
				name = message["tool_call_id"]
				draft = {"draft": name, **drafts[name], "filed": filed.get(name)}
			elif message["role"] == "assistant" and message.get("tool_calls"):
				steps += [
					{"label": call["function"]["name"], "detail": call["function"]["arguments"]}
					for call in message["tool_calls"]
				]
			elif message["role"] == "assistant":
				content = message.get("content") or ""
				view.append({"role": "assistant", "content": content, "steps": steps, "ticket": draft})
				steps, draft = [], None
		return view

	def drafts(self, transcript: list[dict]) -> dict[str, dict]:
		"""The ticket drafts the model made, by the id of the call that made each one."""
		calls = {
			call["id"]
			for message in transcript
			if message["role"] == "assistant"
			for call in message.get("tool_calls") or []
			if call["function"]["name"] == DRAFT_TOOL
		}
		results = [
			message
			for message in transcript
			if message["role"] == "tool" and message["tool_call_id"] in calls
		]
		return {
			message["tool_call_id"]: draft
			for message in results
			if (draft := parse_draft(message["content"]))
		}

	def filed_tickets(self) -> dict[str, str]:
		rows = frappe.get_all(
			"Troubleshoot Support Ticket", filters={"conversation": self.name}, fields=["draft", "ticket"]
		)
		return {row.draft: row.ticket for row in rows}

	def file_support_ticket(self, draft: str, subject: str, description: str, fields: dict) -> str:
		"""File the user's version of a ticket draft on Helpdesk, once per draft, and return its page."""
		if draft not in self.drafts(self.transcript()):
			frappe.throw("Troubleshoot didn't draft that ticket in this conversation")
		submitted = ticket(subject, description, fields)
		if filed := self.filed_tickets().get(draft):
			return filed
		try:
			# The unique (conversation, draft) row makes a second click wait, then fail here
			record = TroubleshootSupportTicket(
				{"doctype": "Troubleshoot Support Ticket", "conversation": self.name, "draft": draft}
			).insert(ignore_permissions=True)
		except frappe.UniqueValidationError:
			frappe.clear_last_message()  # Frappe's "must be unique" message; the user gets the ticket instead
			# A locking read sees the row the first click committed, which this request's snapshot predates
			filters = {"conversation": self.name, "draft": draft}
			return frappe.db.get_value("Troubleshoot Support Ticket", filters, "ticket", for_update=True)
		record.db_set({"subject": submitted["subject"], "ticket": Helpdesk().file_ticket(submitted)})
		return record.ticket

	def on_trash(self):
		frappe.db.delete("Troubleshoot Message", {"conversation": self.name})
		frappe.db.delete("Troubleshoot Support Ticket", {"conversation": self.name})


def anthropic_response(response: dict) -> tuple[dict, dict]:
	"""Split a Messages API response into the assistant message and its metadata."""
	usage = response.get("usage") or {}
	message = {"role": "assistant", "content": response["content"]}
	return message, {
		"model": response.get("model"),
		"message_id": response.get("id"),
		"stop_reason": response.get("stop_reason"),
		"input_tokens": usage.get("input_tokens"),
		"output_tokens": usage.get("output_tokens"),
		"cache_creation_input_tokens": usage.get("cache_creation_input_tokens"),
		"cache_read_input_tokens": usage.get("cache_read_input_tokens"),
	}


def openai_response(response: dict) -> tuple[dict, dict]:
	"""Split a Chat Completions response into the assistant message and its metadata."""
	choice = response["choices"][0]
	usage = response.get("usage") or {}
	# A response message also carries output-only keys, such as annotations, that a request refuses
	message = {
		key: value
		for key, value in choice["message"].items()
		if key in OPENAI_ASSISTANT_KEYS and value is not None
	}
	return message, {
		"model": response.get("model"),
		"message_id": response.get("id"),
		"stop_reason": choice.get("finish_reason"),
		"input_tokens": usage.get("prompt_tokens"),
		"output_tokens": usage.get("completion_tokens"),
		"cache_read_input_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
	}


RESPONSE_PARSERS = {"Anthropic": anthropic_response, "OpenAI": openai_response}


def round_plan(attempt: int, tools: list[dict]) -> tuple[list[dict], list[dict], str]:
	"""A round's one-off system messages, the tools it offers, and its tool choice.

	The second-to-last round offers only the ticket tools, so a long investigation can still end in a
	draft; the last offers none, so the model answers with what it found instead of throwing it away.
	"""
	if attempt == MAX_ROUNDS:
		return [{"role": "system", "content": FINAL_ROUND_PROMPT}], tools, "none"
	if attempt == MAX_ROUNDS - 1:
		ticket_tools = [tool for tool in tools if tool["function"]["name"] in TICKET_TOOLS]
		return [{"role": "system", "content": WRAP_UP_PROMPT}], ticket_tools, "auto"
	return [], tools, "auto"


def parse_draft(content: str) -> dict | None:
	"""A draft from its tool result; None when the tool refused it."""
	try:
		draft = json.loads(content)
	except ValueError:
		return None
	return draft if isinstance(draft, dict) and draft.get("subject") else None


def commit():
	# Tests run in one transaction that they roll back at the end
	if not frappe.flags.in_test:
		frappe.db.commit()  # nosemgrep


def rollback():
	if not frappe.flags.in_test:
		frappe.db.rollback()


def on_doctype_update():
	# Covers the chat history list: a user's conversations in one team, newest first
	frappe.db.add_index("Troubleshoot Conversation", ["user", "team", "modified"])
