# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Prometheus metrics of the shared servers a team's site runs on."""

import frappe

from press.access import ownership
from press.api.server import server_metrics
from press.guards import role_guard
from press.mcp import READ_ONLY, dashboard_mcp
from press.mcp.dashboard import to_result

# Whole-server totals only: nothing here names or splits out another team's sites
SERVER_QUERIES = ("cpu", "network", "iops", "space", "loadavg", "memory", "oom_kills")
DATABASE_QUERIES = (
	*SERVER_QUERIES,
	"database_uptime",
	"database_commands_count",
	"database_connections",
	"database_connections_refused",
	"innodb_bp_size",
	"innodb_bp_size_of_total_ram",
	"innodb_bp_miss_percent",
	"innodb_avg_row_lock_time",
)
OWN_SERVER = (
	"Site {site} runs on this team's own {kind} {host}, not a shared one. "
	'Use server_analytics with name "{host}" for its metrics.'
)
NO_HOST = 'Site {site} has no {kind} on record. Use server="application" for the server that runs its bench.'
# A private server of another team: don't name it, server_analytics would refuse it too
UNAVAILABLE = (
	"Metrics for the {kind} under Site {site} aren't available. Check the site's own metrics instead."
)


@dashboard_mcp.tool(annotations=READ_ONLY)
def shared_server_analytics(
	site: str, query: str, timezone: str, start: str, end: str, server: str = "application"
) -> dict:
	"""Shared server: one Prometheus metric of the shared application or database server a site runs on.

	The metric covers the whole server, so it includes the load of other teams' sites on it, which this
	tool can't name or split out. Use it to tell whether a slow site matches a busy server. The result names
	the server. For a site on the team's own server, use server_analytics.

	Args:
		site: The site's name, such as "example.frappe.cloud".
		query: "cpu", "network", "iops", "space", "loadavg", "memory" or "oom_kills". The database server also has "database_uptime", "database_commands_count", "database_connections", "database_connections_refused", "innodb_bp_size", "innodb_bp_size_of_total_ram", "innodb_bp_miss_percent" and "innodb_avg_row_lock_time".
		timezone: An IANA time zone for the returned dates, such as "Asia/Kolkata".
		start: Start of the window, ISO 8601, such as "2026-12-07T05:00:00Z".
		end: End of the window, ISO 8601.
		server: "application" for the server that runs the site's bench, or "database" for its database server.
	"""
	host = SharedHost(site, server)
	host.check_query(query)
	metrics = server_metrics(host.name, query, timezone, start, end, host.doctype_label)
	return to_result({"server": host.name, **metrics})


class SharedHost:
	"""The shared application or database server under a site the team can access."""

	def __init__(self, site: str, server: str):
		if server not in ("application", "database"):
			frappe.throw(f'Unknown server "{server}". Use "application" or "database".')
		check_site(site)
		self.site = site
		self.database = server == "database"
		self.doctype = "Database Server" if self.database else "Server"
		self.name = self.find()
		self.check_shared()

	@property
	def doctype_label(self) -> str:
		return "Database Server" if self.database else "Application Server"

	@property
	def kind(self) -> str:
		return "database server" if self.database else "server"

	def find(self) -> str:
		application = frappe.db.get_value("Site", self.site, "server")
		if not self.database:
			return application
		return frappe.db.get_value("Server", application, "database_server")

	def check_shared(self):
		if not self.name:
			frappe.throw(NO_HOST.format(site=self.site, kind=self.kind))
		public, team = frappe.db.get_value(self.doctype, self.name, ("public", "team")) or (0, None)
		if public:
			return
		if team == frappe.local.team().name:
			frappe.throw(OWN_SERVER.format(site=self.site, kind=self.kind, host=self.name))
		frappe.throw(UNAVAILABLE.format(site=self.site, kind=self.kind))

	def check_query(self, query: str):
		queries = DATABASE_QUERIES if self.database else SERVER_QUERIES
		if query not in queries:
			frappe.throw(f"query must be one of: {', '.join(queries)}")


def check_site(site: str):
	if not (ownership.has_document_access("Site", site) and role_guard.permits("Site", site)):
		frappe.throw(f"You don't have access to Site {site}", frappe.PermissionError)
