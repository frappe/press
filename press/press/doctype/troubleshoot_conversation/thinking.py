# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""What the model writes while it works: its reasoning, and the text it sends with tool calls."""

# Gateways name the reasoning differently: vLLM, LiteLLM and DeepSeek send reasoning_content
REASONING_KEYS = ("reasoning_content", "reasoning")
# Kept with the message for the chat page, and left out of what goes back to the model
KEY = "reasoning"
MAX_CHARS = 4000


def reasoning(response_message: dict) -> str | None:
	"""The reasoning a Chat Completions message carries, under whichever key its gateway uses."""
	for key in REASONING_KEYS:
		if isinstance(text := response_message.get(key), str) and text.strip():
			return text.strip()
	return None


def for_request(message: dict) -> dict:
	"""The message as the provider's API takes it back, without the reasoning kept for the page."""
	return {key: value for key, value in message.items() if key != KEY} if KEY in message else message


def thought(message: dict) -> str:
	"""What the model wrote in one assistant message before its answer, for the page's thinking."""
	parts = [message.get(KEY)]
	if message.get("tool_calls"):
		parts.append(message.get("content"))
	text = "\n\n".join(part.strip() for part in parts if isinstance(part, str) and part.strip())
	return text if len(text) <= MAX_CHARS else text[:MAX_CHARS] + "…"


def thought_step(message: dict) -> list[dict]:
	"""The thinking of one assistant message as a step, or none."""
	text = thought(message)
	return [{"label": "thinking", "detail": text, "kind": "thought"}] if text else []
