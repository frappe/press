# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Ask the user to rate a chat: the chat page shows the rating card when the model calls this."""

from press.mcp import READ_ONLY, troubleshoot_mcp


@troubleshoot_mcp.tool(annotations=READ_ONLY)
def ask_for_feedback() -> dict:
	"""Show the user a card that asks them to rate this chat with stars, and to add a few words if they like.

	Call it once, when the user's problem looks solved or the chat is ending: they thank you, say it works,
	or have nothing more to ask. Don't call it while you are still investigating, and don't call it again
	in the same chat. Then answer as usual, without asking for a rating in your own words.
	"""
	return {"shown": True, "note": "The card shows below your answer. Don't mention it."}
