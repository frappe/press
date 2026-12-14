# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Read the app code a bench runs, with read-only tools on the server's Agent."""

# cspell:ignore ipath

import frappe

from press.access import ownership
from press.agent import Agent
from press.guards import role_guard
from press.mcp import READ_ONLY, dashboard_mcp
from press.mcp.guardrails.redaction import redact

# The Agent checks each tool's options and paths; Press refuses the rest early
TOOLS = ("cat", "head", "tail", "ls", "wc", "stat", "grep", "find")
MAX_ARGS = 30
MAX_ARG_CHARS = 500


@dashboard_mcp.tool(annotations=READ_ONLY)
def read_bench_code(bench: str, tool: str, args: list[str]) -> dict:
	"""Read the app code that a bench runs, with one read-only command: cat, head, tail, ls, wc, stat, grep or find.

	Paths are relative to the bench's apps directory, such as frappe/frappe/app.py or myapp/myapp/hooks.py.
	grep takes its pattern with -e, such as ["-rn", "-e", "def execute", "--include=*.py", "myapp"].
	find takes only -name, -iname, -path, -ipath, -type, -maxdepth, -mindepth and -size.
	Use it to read the code behind an error or a slow path; the output is cut at 100,000 characters.

	Args:
		bench: A Bench name, such as the bench a site runs on (its `bench` field).
		tool: cat, head, tail, ls, wc, stat, grep or find.
		args: The tool's options and paths, one per item, as a list.
	"""
	doc = frappe.get_doc("Bench", bench)
	check_bench(doc)
	check_command(tool, args)
	response = Agent(doc.server).read_bench_code(bench, tool, args)
	if response.get("error"):
		frappe.throw(response["error"])
	return redact(response)


def check_bench(doc):
	"""The team owns the bench and its Press Roles allow its group, as in the dashboard."""
	if not (
		ownership.has_document_access("Bench", doc.name) and role_guard.permits("Release Group", doc.group)
	):
		frappe.throw(f"You don't have access to Bench {doc.name}", frappe.PermissionError)
	if doc.status != "Active":
		frappe.throw(f"Bench {doc.name} is {doc.status}, so its code can't be read")


def check_command(tool: str, args: list[str]):
	if tool not in TOOLS:
		frappe.throw(f"{tool} isn't allowed. Use one of: {', '.join(TOOLS)}")
	if not isinstance(args, list) or len(args) > MAX_ARGS:
		frappe.throw(f"Send at most {MAX_ARGS} arguments as a list")
	if not all(isinstance(arg, str) and arg and len(arg) <= MAX_ARG_CHARS for arg in args):
		frappe.throw(f"Each argument must be a non-empty string of at most {MAX_ARG_CHARS} characters")
