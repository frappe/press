# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Replies the user can send next with one click: the chat page shows them under the answer."""

import json

from press.mcp import READ_ONLY, troubleshoot_mcp

MAX_REPLIES = 3
MAX_REPLY_CHARS = 120


@troubleshoot_mcp.tool(annotations=READ_ONLY)
def suggest_follow_ups(replies: list[str]) -> dict:
	"""Offer the user replies they can send next with one click. Call it once before each answer, while offered.

	Write 3 short replies in the user's own voice, as they would type them, that take the investigation on
	from your answer, such as "Show me the slowest queries" or "How do I add that index?". Make one of them
	ask for a support ticket, such as "Write me a support ticket", only when the user is still stuck, the problem
	is on the Frappe Cloud side, or they sound unhappy, and never after they said no to one. When your
	answer offers to draft a ticket, one reply must accept it, such as "Yes, draft the
	ticket". Leave it out when you already drafted a ticket in this answer, or the question isn't about a
	problem. Then give your answer, and don't mention the replies in it. Don't call it when you decline a
	question that isn't about Frappe Cloud.

	Args:
		replies: 3 short replies in the user's voice, under 80 characters each.
	"""
	return {
		"follow_ups": follow_ups(replies),
		"note": "The replies show below your answer. Don't mention them.",
	}


def follow_ups(replies) -> list[str]:
	"""Up to 3 of the model's replies, trimmed, without blanks or repeats."""
	kept: list[str] = []
	for reply in replies if isinstance(replies, list) else []:
		text = " ".join(str(reply).split())[:MAX_REPLY_CHARS]
		if text and text.lower() not in (seen.lower() for seen in kept):
			kept.append(text)
	return kept[:MAX_REPLIES]


def from_call(call: dict) -> list[str]:
	"""The replies of one suggest_follow_ups call, as the tool kept them."""
	try:
		arguments = json.loads(call["function"]["arguments"] or "{}")
	except ValueError:
		arguments = {}
	return follow_ups(arguments.get("replies") if isinstance(arguments, dict) else None)
