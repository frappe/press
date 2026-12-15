# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""The user's own past support tickets on Helpdesk: a list, and one ticket's thread."""

import frappe
from frappe.utils import cint, strip_html_tags

from press.mcp import READ_ONLY, dashboard_mcp
from press.mcp.guardrails.redaction import redact
from press.press.doctype.troubleshoot_conversation.helpdesk import Helpdesk

LISTED = 10
SUMMARY_CHARS = 300
MESSAGE_CHARS = 1500


@dashboard_mcp.tool(annotations=READ_ONLY)
def list_my_support_tickets() -> dict:
	"""The signed-in user's 10 newest support tickets on support.frappe.io: number, subject, status and dates.

	Takes no arguments: it lists only the tickets this user raised, never anyone else's. Use it to see
	whether the problem was reported before, then read a ticket's thread with read_my_support_ticket.
	"""
	email = ticket_user()
	helpdesk = Helpdesk()
	tickets = helpdesk.tickets_raised_by(email, LISTED)
	return redact({"tickets": [summary(helpdesk.url, ticket) for ticket in tickets]})


@dashboard_mcp.tool(annotations=READ_ONLY)
def read_my_support_ticket(ticket: int) -> dict:
	"""One of the user's tickets with its thread: each email from the user and from support, oldest first.

	Only a ticket that the signed-in user raised can be read. Support agents' internal notes aren't included.

	Args:
		ticket: A ticket number from list_my_support_tickets.
	"""
	email = ticket_user()
	helpdesk = Helpdesk()
	found = helpdesk.own_ticket(email, cint(ticket)) or {}
	if not found:
		frappe.throw(f"You have no support ticket {ticket}. Find yours with list_my_support_tickets.")
	thread = [message(row) for row in helpdesk.thread(found["name"])]
	return redact(
		{
			**summary(helpdesk.url, found),
			"description": excerpt(found.get("description"), MESSAGE_CHARS),
			"resolution": excerpt(found.get("resolution_details"), MESSAGE_CHARS),
			"thread": thread,
		}
	)


def ticket_user() -> str:
	"""The signed-in user, whose tickets are the only ones these tools read."""
	if frappe.session.user in ("Guest", "Administrator"):
		frappe.throw("Only a signed-in dashboard user has support tickets")
	return frappe.session.user


def summary(url: str, ticket: dict) -> dict:
	return {
		"ticket": ticket["name"],
		"url": f"{url}/helpdesk/my-tickets/{ticket['name']}",
		"subject": ticket.get("subject"),
		"status": ticket.get("status"),
		"type": ticket.get("ticket_type"),
		"opened": ticket.get("opening_date"),
		"resolved": ticket.get("resolution_date"),
		"excerpt": excerpt(ticket.get("description"), SUMMARY_CHARS),
	}


def message(row: dict) -> dict:
	# Helpdesk records support's emails as sent, and the customer's as received
	return {
		"from": "support" if row.get("sent_or_received") == "Sent" else "user",
		"at": str(row.get("creation") or "")[:16],
		"text": excerpt(row.get("content"), MESSAGE_CHARS),
	}


def excerpt(html: str | None, limit: int) -> str:
	text = " ".join(strip_html_tags(html or "").split())
	return text if len(text) <= limit else text[:limit] + "…"
