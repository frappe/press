# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""The model behind Troubleshoot: an OpenAI-compatible Chat Completions endpoint from Press Settings."""

import frappe
import requests

# One answer can take a while on a slow model, and it runs in a background job
TIMEOUT_SECONDS = 180


class ChatModel:
	def __init__(self):
		settings = frappe.get_cached_doc("Press Settings")
		self.base_url = (settings.troubleshoot_base_url or "").rstrip("/")
		self.model = settings.troubleshoot_model
		self.api_key = settings.get_password("troubleshoot_api_key", raise_exception=False)
		if not (self.base_url and self.model and self.api_key):
			frappe.throw(
				"Troubleshoot's model isn't set up. Fill in the Troubleshoot section of Press Settings."
			)
		if settings.troubleshoot_provider != "OpenAI":
			frappe.throw(
				"Troubleshoot supports only OpenAI-compatible endpoints for now. Set the provider to OpenAI in Press Settings."
			)

	def complete(self, messages: list[dict], tools: list[dict], tool_choice: str = "auto") -> dict:
		"""One Chat Completions call. The model answers, or asks for tool calls unless tool_choice is "none"."""
		response = requests.post(
			f"{self.base_url}/chat/completions",
			headers={"Authorization": f"Bearer {self.api_key}"},
			json={"model": self.model, "messages": messages, "tools": tools, "tool_choice": tool_choice},
			timeout=TIMEOUT_SECONDS,
		)
		if not response.ok:
			frappe.throw(f"The model's endpoint returned {response.status_code}: {response.text[:300]}")
		return response.json()


def tool_definitions(tools: list[dict]) -> list[dict]:
	"""MCP tools in the Chat Completions format."""
	return [
		{
			"type": "function",
			"function": {
				"name": tool["name"],
				"description": tool["description"],
				"parameters": tool["input_schema"],
			},
		}
		for tool in tools
	]


def tool_calls(response: dict) -> list[dict]:
	return response["choices"][0]["message"].get("tool_calls") or []


def tool_result(call: dict, content: str) -> dict:
	"""The message that answers one tool call. Its id must be the one the model sent."""
	return {"role": "tool", "tool_call_id": call["id"], "content": content}
