# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""A read-only SQL query on a site's database, for Troubleshoot, only when the user allows it."""

import frappe
import sqlparse

from press.access import ownership
from press.access.dev_tools import check_dev_tools
from press.agent import Agent
from press.guards import role_guard
from press.mcp import READ_ONLY, dashboard_mcp
from press.mcp.guardrails.redaction import redact

MAX_ROWS = 50
# Under the Agent's 30s gunicorn timeout, which would end the request with a 502
MAX_STATEMENT_TIME_SECONDS = 25
READ_STATEMENTS = ("SELECT", "SHOW", "EXPLAIN", "DESCRIBE", "DESC", "WITH")
# The Site field that ties a site to each kind of resource a conversation can pick
SCOPE_FIELDS = {"Site": "name", "Release Group": "group", "Server": "server"}


@dashboard_mcp.tool(annotations=READ_ONLY)
def run_read_only_query(site: str, query: str) -> dict:
	"""Run one read-only SQL query on the site's database (MariaDB), and get at most 50 rows back.

	Only SELECT, SHOW, EXPLAIN, DESCRIBE and WITH ... SELECT work. Frappe tables are named `tab<DocType>`,
	such as `tabUser`. Use it only when the user allowed database queries in this conversation; otherwise
	it refuses, and you can tell the user where to allow it. Select only the columns you need: the results
	can hold the site's personal data.

	Args:
		site: A site of this team in the conversation's scope: the picked site, a site on the picked bench
			or server, or any of the team's sites when none is picked.
		query: One SQL statement.
	"""
	check_allowed(site)
	statement = read_only_statement(query)
	doc = frappe.get_doc("Site", site)
	if not frappe.db.get_value("Site Plan", doc.plan, "database_access"):
		frappe.throw(f"Database queries need a plan with Database Access, and {site} is on {doc.plan}")

	frappe.get_doc(
		{
			"doctype": "SQL Playground Log",
			"site": site,
			"team": doc.team,
			"query": statement,
			"committed": 0,
			"source": "Troubleshoot",
		}
	).insert(ignore_permissions=True)
	agent = Agent(doc.server)
	return redact(
		agent.run_sql_query_in_database(
			doc, statement, False, max_rows=MAX_ROWS, max_statement_time=MAX_STATEMENT_TIME_SECONDS
		)
	)


def check_allowed(site: str):
	"""Refuse outside a Troubleshoot conversation whose user allowed queries on a site in its scope."""
	name = frappe.flags.get("troubleshoot_conversation")
	if not name:
		frappe.throw("Database queries run only in a Troubleshoot conversation", frappe.PermissionError)
	allowed, resource_type, resource = frappe.db.get_value(
		"Troubleshoot Conversation", name, ["allow_database_queries", "resource_type", "resource"]
	)
	if not in_scope(site, resource_type, resource):
		frappe.throw(
			f"{site} isn't in this conversation's scope. Query the picked site, or a site on the picked bench or server.",
			frappe.PermissionError,
		)
	if not allowed:
		frappe.throw(
			"The user hasn't allowed database queries in this conversation. Ask them to tick Site Database Access under the chat box.",
			frappe.PermissionError,
		)
	if not (ownership.has_document_access("Site", site) and role_guard.permits("Site", site)):
		frappe.throw(f"You don't have access to Site {site}", frappe.PermissionError)
	# An employee in the team's context ticks the box too, so it is no consent of the team
	check_dev_tools("Site", site)


def in_scope(site: str, resource_type: str | None, resource: str | None) -> bool:
	"""Whether the site is the picked one, on the picked bench or server, or the chat picked nothing."""
	if not resource:
		return True
	field = SCOPE_FIELDS.get(resource_type or "")
	return bool(field) and frappe.db.get_value("Site", site, field) == resource


def read_only_statement(query: str) -> str:
	"""The query, if it is one statement that only reads. The Agent checks again and runs it read-only."""
	statements = [statement for statement in sqlparse.parse(query or "") if str(statement).strip(" \n\t;")]
	if len(statements) != 1:
		frappe.throw("Send exactly one SQL statement. Run each statement as its own query.")
	statement = statements[0]
	text = str(statement)
	first = statement.token_first(skip_cm=True, skip_ws=True)
	word = first.normalized.upper() if first else ""
	if (
		word not in READ_STATEMENTS
		or (word == "WITH" and statement.get_type() != "SELECT")
		or "/*!" in text
		or "/*M!" in text.upper()
		or " INTO OUTFILE" in text.upper()
		or " INTO DUMPFILE" in text.upper()
	):
		frappe.throw("Only SELECT, SHOW, EXPLAIN, DESCRIBE and WITH ... SELECT queries are allowed")
	# Without comments: the Agent drops a query that starts with one
	return sqlparse.format(text, strip_comments=True).strip().rstrip(";").strip()
