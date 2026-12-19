# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""A reply that adds context to one of the user's support tickets: the model drafts it, only the user sends it."""

import frappe
from frappe.utils import cint

from press.mcp.past_tickets import ticket_user
from press.press.doctype.troubleshoot_conversation.helpdesk import Helpdesk

# A reply would reopen a closed ticket; a problem that's back gets a new ticket
CLOSED = "Closed"
MAX_MESSAGE_CHARS = 10_000


def draft(ticket: int, message: str) -> dict:
	"""The model's draft, for one of the signed-in user's tickets that isn't closed."""
	helpdesk = Helpdesk()
	found = open_ticket(helpdesk, cint(ticket))
	return {
		"ticket": found["name"],
		"subject": found.get("subject") or f"Ticket {found['name']}",
		"url": helpdesk.page(found["name"]),
		"message": check_message(message),
	}


def send(ticket: int, message: str, conversation: str) -> str:
	"""Add the user's version of a reply to their ticket, and return the ticket's page."""
	helpdesk = Helpdesk()
	found = open_ticket(helpdesk, cint(ticket))
	return helpdesk.add_reply(found["name"], check_message(message), conversation)


def open_ticket(helpdesk: Helpdesk, ticket: int) -> dict:
	found = helpdesk.own_ticket(ticket_user(), ticket) or {}
	if not found:
		frappe.throw(f"You have no support ticket {ticket}. Find yours with list_my_support_tickets.")
	if found.get("status") == CLOSED:
		frappe.throw(
			f"Ticket {ticket} is closed, so a reply can't go on it. Draft a new support ticket instead."
		)
	return found


def check_message(message: str) -> str:
	message = (message or "").strip()
	if not message:
		frappe.throw("A reply needs a message. Write what to add to the ticket.")
	if len(message) > MAX_MESSAGE_CHARS:
		frappe.throw(f"A reply can be at most {MAX_MESSAGE_CHARS} characters. Shorten it.")
	return message
