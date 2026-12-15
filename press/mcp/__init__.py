# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe

from press.guards import role_guard

try:
	import frappe_mcp
except ImportError:
	# frappe-mcp pins Werkzeug and pydantic below the pins of Frappe 16
	frappe_mcp = None


class MCPNotInstalled:
	"""Keep the tools as plain functions, and do not expose the MCP endpoint."""

	def tool(self, *args, **kwargs):
		return lambda function: function

	def register(self, *args, **kwargs):
		return lambda function: function


dashboard_mcp = frappe_mcp.MCP("press") if frappe_mcp else MCPNotInstalled()
# Tools only Troubleshoot's chat runs, as they need the user's browser; /mcp never serves them
troubleshoot_mcp = frappe_mcp.MCP("press-troubleshoot") if frappe_mcp else MCPNotInstalled()
# MCP clients treat a tool without annotations as one that may write
READ_ONLY = {"readOnlyHint": True}


@dashboard_mcp.register()
def handler():
	check_troubleshoot_enabled()
	# Staff act as a member of the team picked in the dashboard, as its banner says
	frappe.flags.in_team_context = True

	import press.mcp.bench_code
	import press.mcp.bench_storage
	import press.mcp.dashboard
	import press.mcp.frappe_docs
	import press.mcp.frappe_forum
	import press.mcp.past_tickets
	import press.mcp.plans
	import press.mcp.site_database
	import press.mcp.support_ticket
	import press.mcp.whitelisted_tools

	_ = (
		press.mcp.bench_code,
		press.mcp.bench_storage,
		press.mcp.dashboard,
		press.mcp.frappe_docs,
		press.mcp.frappe_forum,
		press.mcp.past_tickets,
		press.mcp.plans,
		press.mcp.site_database,
		press.mcp.support_ticket,
		press.mcp.whitelisted_tools,
	)


def check_troubleshoot_enabled():
	"""Refuse the assistant and its tools unless the team's switch is on and it pays for a site or server."""
	team = frappe.local.team()
	if not team.troubleshoot_enabled:
		frappe.throw("Troubleshoot is not enabled for this team", frappe.PermissionError)
	if not team.has_paid_subscription():
		frappe.throw("Troubleshoot is for teams with a paid site or server", frappe.PermissionError)
	if not role_guard.allows("allow_troubleshoot"):
		frappe.throw(
			"Your role in this team doesn't include Troubleshoot. Ask the team owner to turn on Troubleshoot in your role.",
			frappe.PermissionError,
		)
