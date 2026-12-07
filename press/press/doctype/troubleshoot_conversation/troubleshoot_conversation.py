# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import json

import frappe
from frappe.model.document import Document

from press.press.doctype.troubleshoot_message.troubleshoot_message import TroubleshootMessage

# The keys an OpenAI assistant message may carry when it is sent back
OPENAI_ASSISTANT_KEYS = ("role", "content", "refusal", "tool_calls")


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

	def on_trash(self):
		frappe.db.delete("Troubleshoot Message", {"conversation": self.name})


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


def on_doctype_update():
	# Covers the chat history list: a user's conversations in one team, newest first
	frappe.db.add_index("Troubleshoot Conversation", ["user", "team", "modified"])
