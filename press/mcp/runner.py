# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Run the assistant's MCP tools in this process, for the Troubleshoot reply loop."""

import json

import frappe
from frappe.utils.response import json_handler

from press.agent import AgentRequestSkippedException
from press.mcp import dashboard_mcp, frappe_mcp, troubleshoot_mcp
from press.mcp.browser_fetch import NeedsBrowser
from press.press.doctype.troubleshoot_conversation.access import NeedsAccess

# A tool result is sent to the model on every later call, so a long one costs on each of them
MAX_RESULT_CHARS = 20_000
# The Agent's own "Previous N requests have failed. Try again later." reads as a cue to retry at once
AGENT_PAUSED = (
	"Error: this server's agent didn't answer an earlier request, so Frappe Cloud has paused requests to it "
	"until it answers again, which takes minutes. Retrying won't help: don't read this server again in this "
	"answer. Answer with what you have, and say what you couldn't check."
)


def list_tools() -> list[dict]:
	"""Each tool's name, description and JSON schema of its arguments."""
	return [
		{"name": tool["name"], "description": tool["description"], "input_schema": tool["input_schema"]}
		for tool in registry().values()
	]


def call_tool(name: str, arguments: str) -> str:
	"""Run one tool call. The result, or the error that stopped it, goes back to the model as text."""
	tool = registry().get(name)
	if not tool:
		return f"Error: there is no tool named {name}"

	from frappe_mcp.server.tools import run_tool

	try:
		result = run_tool(tool, json.loads(arguments or "{}"))
	except (NeedsBrowser, NeedsAccess):
		# Not errors: the answer pauses until the user's browser fetches, or the user decides on access
		raise
	except AgentRequestSkippedException:
		return AGENT_PAUSED
	except Exception as error:
		# The model reads the error and can fix its arguments or try another tool
		return f"Error: {error}"
	# Metrics and documents carry datetimes; the default json.dumps would fail the whole answer
	return truncate(json.dumps(result, default=json_handler))


def registry() -> dict:
	if frappe_mcp is None:
		frappe.throw(
			"Troubleshoot needs the frappe-mcp package, which isn't installed. Install it in the bench's environment."
		)

	import press.mcp.access_request
	import press.mcp.bench_code
	import press.mcp.bench_storage
	import press.mcp.dashboard
	import press.mcp.feedback
	import press.mcp.follow_ups
	import press.mcp.frappe_docs
	import press.mcp.frappe_forum
	import press.mcp.github_code
	import press.mcp.past_tickets
	import press.mcp.plans
	import press.mcp.shared_server
	import press.mcp.site_database
	import press.mcp.support_ticket
	import press.mcp.troubleshoot_kb
	import press.mcp.whitelisted_tools

	_ = (
		press.mcp.access_request,
		press.mcp.bench_code,
		press.mcp.bench_storage,
		press.mcp.dashboard,
		press.mcp.feedback,
		press.mcp.follow_ups,
		press.mcp.frappe_docs,
		press.mcp.frappe_forum,
		press.mcp.github_code,
		press.mcp.past_tickets,
		press.mcp.plans,
		press.mcp.shared_server,
		press.mcp.site_database,
		press.mcp.support_ticket,
		press.mcp.troubleshoot_kb,
		press.mcp.whitelisted_tools,
	)
	# frappe_mcp is installed past the check above
	return {**dashboard_mcp._tool_registry, **troubleshoot_mcp._tool_registry}  # type: ignore[union-attr]


def truncate(text: str) -> str:
	if len(text) <= MAX_RESULT_CHARS:
		return text
	return text[:MAX_RESULT_CHARS] + " [truncated: ask for a shorter time window or fewer rows]"
