# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""What the AI support assistant can do on a site whose team accepted a request that lets it in."""

import frappe
from frappe import _

from press.access.sql_guard import check_read_only_statement
from press.access.support_access import has_ai_assistant_grant, is_ai_assistant
from press.agent import Agent
from press.utils import _system_user

MAX_ROWS = 10_000
# Below the 30 second read timeout of the Agent client, so the Agent stops the query first
MAX_STATEMENT_TIME = 25
# Tables that hold live credentials: session ids and OAuth tokens and secrets
SECRET_TABLES = {"tabsessions", "taboauth bearer token", "taboauth authorization code", "taboauth client"}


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


def check_access(site: str):
	if _system_user() or not is_ai_assistant():
		frappe.throw(_("Only the AI assistant's user can call this"), frappe.PermissionError)
	if not has_ai_assistant_grant("Site", site):
		frappe.throw(
			_("The team of {0} has not accepted a request that lets the AI assistant in").format(site),
			frappe.PermissionError,
		)
