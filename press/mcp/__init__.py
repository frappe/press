# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.utils.data import sbool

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
	if not sbool(str(frappe.get_value("Press Settings", None, "enable_mcp"))):
		frappe.throw("MCP is not enabled", frappe.AuthenticationError)

	import press.mcp.dashboard

	_ = press.mcp.dashboard
