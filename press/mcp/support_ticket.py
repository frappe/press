# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Support tickets: the model drafts a ticket, or a reply to one of the user's; only the user sends either."""

from press.mcp import READ_ONLY, dashboard_mcp
from press.press.doctype.troubleshoot_conversation import ticket_form, ticket_reply

# The tools that aren't read-only, though they save nothing: the user sends each draft
DRAFT_ONLY = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True}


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


@dashboard_mcp.tool(annotations=DRAFT_ONLY)
def draft_ticket_reply(ticket: int, message: str) -> dict:
	"""Draft a reply that adds what you found to one of the user's open support tickets.

	Use it when the user already has a ticket about this problem, from list_my_support_tickets, and you
	found something support should know: evidence, what you checked and ruled out, or what changed since
	the ticket was filed. Prefer it to a new ticket for the same problem. You must read the ticket's thread
	with read_my_support_ticket before you draft, so the reply doesn't repeat it and fits what support last
	said. Nothing is sent: the user sees the draft, changes it, and sends it if they want. It goes on the
	ticket's thread from Troubleshoot's support account, and reopens the ticket for support. A line after
	the user's text names them and links to this chat, so don't add a sign-off or a link of your own.

	Args:
		ticket: The number of a ticket that isn't closed, from list_my_support_tickets.
		message: In Markdown: the context to add, written for a support agent, in at most 10000 characters.
	"""
	return ticket_reply.draft(ticket, message)
