# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe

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
# The staff tools under press/mcp/tools still register here, but nothing serves them:
# they skip Press permissions and wait to be reworked onto dashboard access.
mcp = frappe_mcp.MCP("press-mcp") if frappe_mcp else MCPNotInstalled()


@dashboard_mcp.register()
def handler():
	check_troubleshoot_enabled()
	# Staff act as a member of the team picked in the dashboard, as its banner says
	frappe.flags.in_team_context = True

	import press.mcp.dashboard
	import press.mcp.whitelisted_tools

	_ = press.mcp.dashboard, press.mcp.whitelisted_tools


def check_troubleshoot_enabled():
	"""Refuse the assistant and its tools unless the team's master switch is on."""
	if not frappe.local.team().troubleshoot_enabled:
		frappe.throw("Troubleshoot is not enabled for this team", frappe.PermissionError)
