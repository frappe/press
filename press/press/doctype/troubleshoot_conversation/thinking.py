# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""The model's reasoning: kept with each message for staff, never shown on the chat page or sent back."""

# Gateways name the reasoning differently: vLLM, LiteLLM and DeepSeek send reasoning_content
REASONING_KEYS = ("reasoning_content", "reasoning")
# Kept with the message; it can hold the prompt's own words, so the page and the model never get it
KEY = "reasoning"


def reasoning(response_message: dict) -> str | None:
	"""The reasoning a Chat Completions message carries, under whichever key its gateway uses."""
	for key in REASONING_KEYS:
		if isinstance(text := response_message.get(key), str) and text.strip():
			return text.strip()
	return None


def for_request(message: dict) -> dict:
	"""The message as the provider's API takes it back, without the reasoning kept with it."""
	return {key: value for key, value in message.items() if key != KEY} if KEY in message else message
