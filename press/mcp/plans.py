# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""The plans a user can pick, as the dashboard's plan pickers list them, so a recommendation is one they can take."""

import frappe

from press.access import ownership
from press.api.server import plans as server_plans
from press.api.site import get_dedicated_server_price, get_site_plans
from press.guards import role_guard
from press.mcp import READ_ONLY, dashboard_mcp
from press.press.doctype.server.server import is_dedicated_server

SERVER_DOCTYPES = ("Server", "Database Server")
# The picker's rules have used these; the model needs only the plan itself
PICKER_FIELDS = (
	"restricted_plan",
	"clusters",
	"allowed_apps",
	"bench_versions",
	"cloud_providers",
	"dedicated_server_plan",
	"restrict_based_on_dedicated_server_plan",
	"minimum_server_price_usd",
	"allow_downgrading_from_other_plan",
)
# The picker prices these providers as AWS
AWS_PRICED = ("Generic", "Scaleway")


@dashboard_mcp.tool(annotations=READ_ONLY)
def list_site_plans(site: str) -> dict:
	"""The plans this site can move to, cheapest first, with each plan's price and limits, as its plan picker shows them.

	Only plans for the site's kind of server (shared or dedicated) and its cloud provider are listed, as each
	provider has its own prices, and plans the site can't take are left out. Recommend a plan only from this
	list, and base it on the site's usage: site_current_plan and analytics_daily_usage. Give the plan's
	monthly price and what changes. Every team wants to spend less, so say when a smaller plan fits the
	usage. Only the user can change the plan, from the site's page. Prices and limits can change, and the
	dashboard can refuse a plan for a reason this list doesn't show, so tell the user to check the plan in
	the site's plan picker before they switch.

	Args:
		site: The site's name, such as "example.frappe.cloud".
	"""
	picker = SitePicker(site)
	plans = [plan for plan in get_site_plans() if picker.offers(plan)]
	return {"plans": [shown(plan) for plan in plans]}


@dashboard_mcp.tool(annotations=READ_ONLY)
def list_server_plans(server: str = "", cluster: str = "") -> dict:
	"""The server plans this user can pick, cheapest first, as the dashboard's plan picker lists them.

	With a server, the plans it can move to: its region and platform, and on some providers at least its
	current disk. Without one, the plans for a new application server in `cluster`. Recommend a plan only from
	this list, and base it on the server's CPU, memory and disk use from server_analytics. Give the plan's
	monthly price and what changes, and say when a smaller plan fits the usage. Only the user can change it.
	Prices and limits can change, and the dashboard can refuse a plan for a reason this list doesn't show,
	so tell the user to check the plan in the server's plan picker before they switch.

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


class SitePicker:
	"""The site plan picker's rules for one site, and the plan change's, as the dashboard applies them."""

	def __init__(self, site: str):
		if not (ownership.has_document_access("Site", site) and role_guard.permits("Site", site)):
			frappe.throw(f"You don't have access to Site {site}", frappe.PermissionError)
		self.server, self.group, self.plan = frappe.db.get_value("Site", site, ["server", "group", "plan"])
		self.price = frappe.db.get_value("Site Plan", self.plan, "price_usd") if self.plan else None
		self.dedicated = is_dedicated_server(self.server)
		provider = frappe.db.get_value("Server", self.server, "provider")
		self.provider = "AWS EC2" if provider in AWS_PRICED else provider
		group = frappe.db.get_value("Release Group", self.group, ["public", "central_bench"]) or (0, 0)
		self.private_bench = not any(group)
		self.server_price = get_dedicated_server_price(self.server) if self.dedicated else 0
		self.kept_for = kept_for()

	def offers(self, plan: dict) -> bool:
		return (
			plan["name"] != self.plan
			and self.fits_server(plan)
			and self.fits_bench(plan)
			and self.can_change_to(plan)
		)

	def fits_server(self, plan: dict) -> bool:
		"""Dedicated or shared as the site's server, priced for its provider, and within its server's price."""
		return (
			bool(plan.get("dedicated_server_plan")) == self.dedicated
			and (not plan.get("cloud_providers") or self.provider in plan["cloud_providers"])
			and not (
				self.dedicated
				and plan.get("restrict_based_on_dedicated_server_plan")
				and not (self.server_price or 0) >= (plan.get("minimum_server_price_usd") or 0)
			)
		)

	def fits_bench(self, plan: dict) -> bool:
		"""Kept for the site's bench group, if kept for any, and allowing a private bench on one."""
		groups = self.kept_for.get(plan["name"])
		return (not groups or self.group in groups) and not (
			self.private_bench and not plan.get("private_benches")
		)

	def can_change_to(self, plan: dict) -> bool:
		"""As Site Plan Change: a cheaper plan that doesn't allow downgrading to it refuses the change."""
		downgrade = self.price is not None and self.price > (plan.get("price_usd") or 0)
		return not (downgrade and not plan.get("allow_downgrading_from_other_plan"))


def kept_for() -> dict[str, set[str]]:
	"""The bench groups each restricted plan is kept for, whether or not they have an active bench now.

	The picker's restricted_plan flag counts only groups with an active bench.
	"""
	rows = frappe.get_all(
		"Site Plan Release Group",
		{"parenttype": "Site Plan", "parentfield": "release_groups"},
		["parent", "release_group"],
	)
	groups: dict[str, set[str]] = {}
	for row in rows:
		groups.setdefault(row.parent, set()).add(row.release_group)
	return groups


def shown(plan: dict) -> dict:
	return {key: value for key, value in plan.items() if key not in PICKER_FIELDS}
