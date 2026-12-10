# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Ask the user to rate a chat: the chat page shows the rating card when the model calls this."""

from press.mcp import READ_ONLY, troubleshoot_mcp


@troubleshoot_mcp.tool(annotations=READ_ONLY)
def ask_for_feedback() -> dict:
	"""Show the user a card that asks them to rate this chat with stars, and to add a few words if they like.

	Call it once per chat, when you have investigated with tools and are about to give your first real answer:
	what you found and what to do. Then give that answer. Most people leave after the first answer, so don't
	wait for them to say it's solved. Don't call it for a clarifying question or a greeting, don't call it again
	in the same chat, and don't ask for a rating in your own words.
	"""
	return {"shown": True, "note": "The card shows below your answer. Don't mention it."}
