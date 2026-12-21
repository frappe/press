# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""The model behind Troubleshoot: an OpenAI-compatible Chat Completions endpoint from Press Settings."""

import json

import frappe
import requests
from frappe.utils import cint

# One answer can take a while on a slow model, and it runs in a background job
TIMEOUT_SECONDS = 180
DEFAULT_CONTEXT_TOKENS = 128_000
# JSON and code come out near 3 characters a token; guessing high keeps the estimate on the safe side
CHARS_PER_TOKEN = 3
# How OpenAI-compatible endpoints word a request that doesn't fit the model's context window
CONTEXT_ERRORS = (
	"context length",
	"context_length",
	"context window",
	"maximum context",
	"too many tokens",
	"too long",
)


class ContextTooLong(Exception):
	"""The request doesn't fit in the model's context window."""


class ChatModel:
	def __init__(self):
		settings = frappe.get_cached_doc("Press Settings")
		self.base_url = (settings.troubleshoot_base_url or "").rstrip("/")
		self.model = settings.troubleshoot_model
		self.api_key = settings.get_password("troubleshoot_api_key", raise_exception=False)
		self.context_tokens = context_window()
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
		if response.status_code in (400, 413) and is_context_error(response.text):
			raise ContextTooLong(response.text[:300])
		if not response.ok:
			frappe.throw(f"The model's endpoint returned {response.status_code}: {response.text[:300]}")
		return response.json()


def context_window() -> int:
	"""The model's context window in tokens, from Press Settings."""
	tokens = frappe.get_cached_value("Press Settings", None, "troubleshoot_context_tokens")
	return cint(tokens) or DEFAULT_CONTEXT_TOKENS


def is_context_error(text: str) -> bool:
	text = text.lower()
	return any(phrase in text for phrase in CONTEXT_ERRORS)


def estimate_tokens(messages: list[dict], tools: list[dict]) -> int:
	"""A rough, high count of the tokens a request sends, without a tokenizer for every model."""
	return len(json.dumps([messages, tools], ensure_ascii=False)) // CHARS_PER_TOKEN


def cut_off(response: dict) -> bool:
	"""Whether the model stopped because it reached its output limit, in either provider's shape."""
	choices = response.get("choices")
	reason = choices[0].get("finish_reason") if choices else response.get("stop_reason")
	return reason in ("length", "max_tokens")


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
