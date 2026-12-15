# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""The plans a user can pick, as the dashboard's plan pickers list them, so a recommendation is one they can take."""

import frappe

from press.access import ownership
from press.api.server import plans as server_plans
from press.api.site import get_site_plans
from press.guards import role_guard
from press.mcp import READ_ONLY, dashboard_mcp

SERVER_DOCTYPES = ("Server", "Database Server")


@dashboard_mcp.tool(annotations=READ_ONLY)
def list_site_plans() -> dict:
	"""The site plans this user can pick, cheapest first, with each plan's price and limits, as the dashboard lists them.

	Recommend a plan only from this list, and base it on the site's usage: site_current_plan and
	analytics_daily_usage. Give the plan's monthly price and what changes. Every team wants to spend less, so
	say when a smaller plan fits the usage. Only the user can change the plan, from the site's page.
	Plans kept for particular benches aren't listed.
	"""
	plans = [plan for plan in get_site_plans() if not plan.get("restricted_plan")]
	for plan in plans:
		for key in ("restricted_plan", "clusters", "allowed_apps", "bench_versions"):
			plan.pop(key, None)
	return {"plans": plans}


@dashboard_mcp.tool(annotations=READ_ONLY)
def list_server_plans(server: str = "", cluster: str = "") -> dict:
	"""The server plans this user can pick, cheapest first, as the dashboard's plan picker lists them.

	With a server, the plans it can move to: its region and platform, and on some providers at least its
	current disk. Without one, the plans for a new application server in `cluster`. Recommend a plan only from
	this list, and base it on the server's CPU, memory and disk use from server_analytics. Give the plan's
	monthly price and what changes, and say when a smaller plan fits the usage. Only the user can change it.

	Args:
		server: An application or database server of this team, from list_documents on "Server" or "Database Server".
		cluster: For a new server: a region, from list_documents on "Cluster". Leave it empty with a server.
	"""
	if server:
		doctype = server_doctype(server)
		region = frappe.db.get_value(doctype, server, "cluster")
		return server_plans(doctype, cluster=region, resource_name=server)
	if not cluster:
		frappe.throw(
			'Server plans depend on the server and its region. Pass a server of this team, or for a new server a cluster from list_documents on "Cluster".'
		)
	return server_plans("Server", cluster=cluster)


def server_doctype(server: str) -> str:
	"""Which kind of server it is, once the team's ownership and Press Roles allow it."""
	for doctype in SERVER_DOCTYPES:
		if frappe.db.exists(doctype, server):
			if ownership.has_document_access(doctype, server) and role_guard.permits(doctype, server):
				return doctype
			break
	frappe.throw(f"You don't have access to server {server}", frappe.PermissionError)
	return ""
