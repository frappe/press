# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Support tickets: the model reads Helpdesk's form and drafts a ticket; only the user files it."""

import frappe
from frappe.utils import strip_html_tags

from press.mcp import READ_ONLY, dashboard_mcp
from press.mcp.guardrails.redaction import redact
from press.press.doctype.troubleshoot_conversation import ticket_form
from press.press.doctype.troubleshoot_conversation.helpdesk import Helpdesk

# The one tool that isn't read-only, though it saves nothing: the user files the draft
DRAFT_ONLY = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True}
PAST_TICKETS = 10
EXCERPT_CHARS = 800


@dashboard_mcp.tool(annotations=READ_ONLY)
def get_support_ticket_form() -> dict:
	"""Helpdesk's new ticket form as this team sees it: each field and the values it takes. Read it before draft_support_ticket.

	A field with options_by_parent takes its options from the value of the field named in depends_on.
	A field with shown_if exists only while that condition holds, and required_if says when it's required.
	Leave out the fields marked user_only: the user answers those.
	"""
	return ticket_form.get_form()


@dashboard_mcp.tool(annotations=DRAFT_ONLY)
def draft_support_ticket(subject: str, description: str, fields: dict | None = None) -> dict:
	"""Draft a support ticket when the tools can't find the cause, or the fix needs Frappe Cloud staff.

	Nothing is filed: the user sees the draft as an editable form, changes it, and files it if they want.
	The result lists the fields the form didn't accept ("dropped") and the required fields still empty
	("missing"), so you can draft again with them, or tell the user what to fill in.

	Args:
		subject: One line that names the problem, such as "example.frappe.cloud returns 502 since 11am".
		description: In Markdown: what the user reported, what you checked and found, and what you couldn't check.
		fields: Values for the form's other fields, by fieldname, such as {"ticket_type": "Question"}.
			The product and module are always Frappe Cloud and Custom.
	"""
	return ticket_form.draft(subject, description, fields or {})


@dashboard_mcp.tool(annotations=READ_ONLY)
def get_my_past_support_tickets() -> dict:
	"""The signed-in user's 10 newest support tickets on support.frappe.io, each with support's last reply.

	Takes no arguments: it reads only the tickets this user raised, never anyone else's. Use it to see
	whether the problem was reported before, and what support found or advised then.
	"""
	email = frappe.session.user
	if email in ("Guest", "Administrator"):
		frappe.throw("Only a signed-in dashboard user has support tickets")
	helpdesk = Helpdesk()
	tickets = helpdesk.tickets_raised_by(email, PAST_TICKETS)
	replies = last_replies(helpdesk, [ticket["name"] for ticket in tickets])
	past = [past_ticket(helpdesk.url, ticket, replies.get(ticket["name"])) for ticket in tickets]
	return redact({"tickets": past})


def last_replies(helpdesk: Helpdesk, tickets: list[str]) -> dict[str, dict]:
	"""Support's newest reply on each ticket. Replies come newest first, so the first one wins."""
	if not tickets:
		return {}
	replies: dict[str, dict] = {}
	for reply in helpdesk.staff_replies(tickets):
		replies.setdefault(reply["reference_name"], reply)
	return replies


def past_ticket(url: str, ticket: dict, reply: dict | None) -> dict:
	return {
		"ticket": ticket["name"],
		"url": f"{url}/helpdesk/my-tickets/{ticket['name']}",
		"subject": ticket.get("subject"),
		"status": ticket.get("status"),
		"type": ticket.get("ticket_type"),
		"opened": ticket.get("opening_date"),
		"resolved": ticket.get("resolution_date"),
		"description": excerpt(ticket.get("description")),
		"resolution": excerpt(ticket.get("resolution_details")),
		"last_support_reply": excerpt(reply.get("content") if reply else None),
	}


def excerpt(html: str | None) -> str:
	text = " ".join(strip_html_tags(html or "").split())
	return text if len(text) <= EXCERPT_CHARS else text[:EXCERPT_CHARS] + "…"
