# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""What the AI support assistant can do on a site whose team accepted a request that lets it in."""

import re

import frappe
from frappe import _
from frappe.model import default_fields
from frappe.model.base_document import get_controller
from frappe.utils import cint

from press.access.sql_guard import check_read_only_statement
from press.access.support_access import (
	AI_ASSISTANT_DOCTYPES,
	has_ai_assistant_grant,
	has_support_access,
	is_ai_assistant,
)
from press.agent import Agent
from press.api import client
from press.mcp import dashboard, runner
from press.utils import _system_user

MAX_ROWS = 10_000
# Below the 30 second read timeout of the Agent client, so the Agent stops the query first
MAX_STATEMENT_TIME = 25
# Tables that hold live credentials: session ids and OAuth tokens and secrets
SECRET_TABLES = {"tabsessions", "taboauth bearer token", "taboauth authorization code", "taboauth client"}


@frappe.whitelist()
def list_tools() -> list[dict]:
	"""The Frappe Cloud tools that call_tool runs, each with its description and the JSON schema of its arguments."""
	check_assistant()
	return [
		{"name": name, "description": tool["description"], "input_schema": tool["input_schema"]}
		for name, tool in tools().items()
	]


@frappe.whitelist(methods=["POST"])
def call_tool(tool: str, arguments: dict | str | None = None):
	"""Run one tool from list_tools. Its own checks let it read only what an accepted request covers."""
	check_assistant()
	if not (found := tools().get(tool)):
		frappe.throw(_("There is no tool named {0}").format(tool))

	from frappe_mcp.server.tools import run_tool

	return run_tool(found, frappe.parse_json(arguments) or {})


def tools() -> dict:
	"""The Troubleshoot tools that read what the dashboard shows, with list_documents scoped to a grant."""
	# The registry refuses first when frappe-mcp is not installed
	found = {name: tool for name, tool in runner.registry().items() if is_dashboard_read(tool)}

	from frappe_mcp.server import tools as mcp_tools

	found["list_documents"] = mcp_tools.get_tool(list_documents, mcp_tools.ToolOptions())
	return found


def is_dashboard_read(tool: dict) -> bool:
	"""A dashboard read. The Troubleshoot SQL, code and ticket tools are left out: the assistant has its own."""
	module = tool["fn"].__module__
	return module in ("press.mcp.dashboard", "press.mcp.whitelisted_tools") or module.startswith("press.api.")


def list_documents(
	doctype: str, filters: dict, fields: list[str] | None = None, order_by: str | None = None, limit: int = 20
) -> list[dict]:
	"""List documents of one type that belong to a site, bench group or server you were let in to.

	Args:
		doctype: A document type from list_doctypes, such as "Agent Job".
		filters: Field filters that name that site, bench group or server, such as {"site": "example.frappe.cloud", "status": "Failure"}.
		fields: Fields to return, such as ["name", "status"]. Defaults to the name only.
		order_by: Sort order, such as "creation desc".
		limit: Number of rows to return, at most 100.
	"""
	dashboard.check_readable(doctype)
	client.check_permissions(doctype)
	# Plain dashboard fields only: frappe.get_all puts names and sort orders into the SQL as written
	# `doctype` is a standard field but not a column
	allowed = {*getattr(get_controller(doctype), "dashboard_fields", ()), *default_fields} - {"doctype"}
	# A dynamic link, such as Agent Job's server, needs its type field to name the server's doctype
	link_types = {
		field.options
		for field in frappe.get_meta(doctype).fields
		if field.fieldtype == "Dynamic Link" and field.fieldname in allowed
	}
	valid_filters = frappe._dict(
		{key: value for key, value in filters.items() if key in allowed | link_types}
	)
	team = granted_team(doctype, valid_filters)
	if frappe.get_meta(doctype).has_field("team"):
		valid_filters.team = team
	rows = frappe.get_all(
		doctype,
		fields=[field for field in fields or ["name"] if isinstance(field, str) and field in allowed],
		filters=valid_filters,
		order_by=check_order_by(order_by, allowed),
		limit=max(1, min(cint(limit), dashboard.MAX_ROWS)),
	)
	return dashboard.to_result(rows)


def check_order_by(order_by: str | None, allowed: set[str]) -> str | None:
	"""A dashboard field with an optional direction, such as "creation desc"."""
	if not order_by:
		return None
	match = re.fullmatch(r"(\w+)(?: (asc|desc))?", order_by.strip(), re.IGNORECASE)
	if not (match and match.group(1) in allowed):
		frappe.throw(_("Sort by one dashboard field, such as {0}").format('"creation desc"'))
	return order_by.strip()


def linked_doctype(field, filters: dict) -> str | None:
	"""The doctype a link field points to. A dynamic link, such as Agent Job's server, names it in another filter."""
	if not field:
		return None
	if field.fieldtype == "Link":
		return field.options
	if field.fieldtype == "Dynamic Link":
		return filters.get(field.options)
	return None


def granted_team(doctype: str, filters: dict) -> str:
	"""The team of the site, bench group or server that the filters name, if a grant lets the assistant read it."""
	meta = frappe.get_meta(doctype)
	for fieldname, value in filters.items():
		link_doctype = linked_doctype(meta.get_field(fieldname), filters)
		if (
			link_doctype in AI_ASSISTANT_DOCTYPES
			and isinstance(value, str)
			and has_support_access(link_doctype, value)
		):
			return frappe.db.get_value(link_doctype, value, "team")
	frappe.throw(
		_("Filter on a site, bench group or server that you were let in to, such as {0}").format(
			'{"site": "example.frappe.cloud"}'
		),
		frappe.PermissionError,
	)
	return None


@frappe.whitelist(methods=["POST"])
def run_sql_query(site: str, query: str) -> dict:
	"""Run one read-only query on the site's database. The Agent runs it in a read-only transaction."""
	check_access(site)
	check_query(query)
	return frappe.get_doc("Site", site).run_logged_sql_query(
		query, commit=False, max_rows=MAX_ROWS, max_statement_time=MAX_STATEMENT_TIME
	)


@frappe.whitelist(methods=["POST"])
def read_bench_code(site: str, tool: str, args: list[str]) -> dict:
	"""Run one read-only command, such as grep, on the app code of the site's bench. The Agent checks it."""
	check_access(site)
	bench = get_shareable_bench(site)
	return Agent(bench.server).read_bench_code(bench.name, tool, args)


def get_shareable_bench(site: str):
	"""The site's bench, if its code is the site team's to share: a shared bench, or one of the team's own."""
	team, bench_name = frappe.db.get_value("Site", site, ["team", "bench"])
	if not bench_name:
		frappe.throw(_("{0} has no bench").format(site))
	bench = frappe.db.get_value("Bench", bench_name, ["name", "group", "server"], as_dict=True)
	group = frappe.db.get_value(
		"Release Group", bench.group, ["team", "public", "central_bench"], as_dict=True
	)
	if not (group.public or group.central_bench or group.team == team):
		frappe.throw(_("{0} runs on a bench of another team").format(site), frappe.PermissionError)
	return bench


def check_query(query: str):
	for name, _is_keyword in check_read_only_statement(query):
		if name.lower() in SECRET_TABLES:
			frappe.throw(
				_("{0} holds credentials, so it cannot be read").format(name), frappe.PermissionError
			)


def check_assistant():
	if _system_user() or not is_ai_assistant():
		frappe.throw(_("Only the AI assistant's user can call this"), frappe.PermissionError)


def check_access(site: str):
	check_assistant()
	if not has_ai_assistant_grant("Site", site):
		frappe.throw(
			_("The team of {0} has not accepted a request that lets the AI assistant in").format(site),
			frappe.PermissionError,
		)
