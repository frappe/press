# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import json

import frappe
from frappe.model.document import Document

from press.press.doctype.troubleshoot_message.troubleshoot_message import TroubleshootMessage


class TroubleshootConversation(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		error: DF.Code | None
		provider: DF.Literal["Anthropic"]
		site: DF.Link | None
		status: DF.Literal["Idle", "Running", "Failed"]
		team: DF.Link
		title: DF.Data | None
		user: DF.Link
	# end: auto-generated types

	def add_message(self, role: str, content: str | list[dict]) -> TroubleshootMessage:
		"""Append a user or system message, such as a question or tool results."""
		if isinstance(content, str):
			content = [{"type": "text", "text": content}]
		return self.insert_message(role=role, content=content)

	def add_response(self, response: dict) -> TroubleshootMessage:
		"""Append Claude's reply as the Messages API returned it, with its usage."""
		usage = response.get("usage") or {}
		return self.insert_message(
			role="assistant",
			content=response["content"],
			model=response.get("model"),
			message_id=response.get("id"),
			stop_reason=response.get("stop_reason"),
			input_tokens=usage.get("input_tokens"),
			output_tokens=usage.get("output_tokens"),
			cache_creation_input_tokens=usage.get("cache_creation_input_tokens"),
			cache_read_input_tokens=usage.get("cache_read_input_tokens"),
		)

	def insert_message(self, content: list[dict], **fields) -> TroubleshootMessage:
		message = TroubleshootMessage(
			{
				"doctype": "Troubleshoot Message",
				"conversation": self.name,
				"content": json.dumps(content),
				**fields,
			}
		)
		return message.insert(ignore_permissions=True)

	def transcript(self) -> list[dict]:
		"""The messages to send back to the Messages API, oldest first."""
		messages = frappe.get_all(
			"Troubleshoot Message",
			filters={"conversation": self.name},
			fields=["role", "content"],
			order_by="creation asc",
		)
		return [{"role": message.role, "content": json.loads(message.content)} for message in messages]

	def on_trash(self):
		frappe.db.delete("Troubleshoot Message", {"conversation": self.name})


def on_doctype_update():
	# Covers the chat history list: a user's conversations in one team, newest first
	frappe.db.add_index("Troubleshoot Conversation", ["user", "team", "modified"])
