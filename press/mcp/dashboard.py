# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Read-only MCP tools that see exactly what the caller sees in the dashboard."""

import json

import frappe

from press.api import client
from press.mcp import READ_ONLY, dashboard_mcp
from press.mcp.doctypes import DESCRIPTIONS
from press.mcp.guardrails.redaction import redact

# Payment details and credentials stay out of a model's context
HIDDEN_DOCTYPES = frozenset(
	{
		"Account Request",
		"Mpesa Payment Record",
		"Razorpay Mandate",
		"Site Database User",
		"Stripe Payment Method",
		"User SSH Key",
	}
)
MAX_ROWS = 100
# Lets staff read across teams in the dashboard; tools stay within one team
SKIP_TEAM_FILTER = "skip_team_filter_for_system_user_and_support_agent"


@dashboard_mcp.tool(annotations=READ_ONLY)
def list_doctypes() -> dict[str, str]:
	"""The document types that list_documents and get_document can read, each with what it holds."""
	return {doctype: DESCRIPTIONS.get(doctype, "") for doctype in readable_doctypes()}


def readable_doctypes() -> list[str]:
	return sorted(set(client.ALLOWED_DOCTYPES) - HIDDEN_DOCTYPES)


@dashboard_mcp.tool(annotations=READ_ONLY)
def list_documents(
	doctype: str,
	fields: list[str] | None = None,
	filters: dict | None = None,
	order_by: str | None = None,
	limit: int = 20,
) -> list[dict]:
	"""List documents of one type from the current team, limited by the caller's Press Roles.

	Args:
		doctype: A document type from list_doctypes, such as "Site".
		fields: Fields to return, such as ["name", "status"]. Defaults to the name only.
		filters: Field filters, such as {"status": "Active"}.
		order_by: Sort order, such as "modified desc".
		limit: Number of rows to return, at most 100.
	"""
	check_readable(doctype)
	filters = {key: value for key, value in (filters or {}).items() if key != SKIP_TEAM_FILTER}
	rows = client.get_list(
		doctype, fields=fields, filters=filters, order_by=order_by, limit=min(limit, MAX_ROWS)
	)
	return to_result(rows)


@dashboard_mcp.tool(annotations=READ_ONLY)
def get_document(doctype: str, name: str) -> dict:
	"""Get one document with the fields the dashboard shows for it.

	Args:
		doctype: A document type from list_doctypes, such as "Site".
		name: The document's name, such as "example.frappe.cloud".
	"""
	check_readable(doctype)
	try:
		document = client.get(doctype, name)
	except frappe.PermissionError as error:
		# An empty message or "Not permitted" tells the model nothing
		if str(error) not in ("", "Not permitted"):
			raise
		frappe.throw(f"You don't have access to {doctype} {name}", frappe.PermissionError)
	return to_result(document)


def check_readable(doctype: str):
	if doctype in HIDDEN_DOCTYPES:
		frappe.throw(f"{doctype} is not available to the assistant", frappe.PermissionError)


def to_result(value):
	# frappe.as_json turns dates and decimals into strings that json.dumps accepts
	return redact(json.loads(frappe.as_json(value)))
