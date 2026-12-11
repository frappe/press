# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Support tickets: the model reads Helpdesk's form and drafts a ticket; only the user files it."""

from press.mcp import READ_ONLY, dashboard_mcp
from press.press.doctype.troubleshoot_conversation import ticket_form

# The one tool that isn't read-only, though it saves nothing: the user files the draft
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
