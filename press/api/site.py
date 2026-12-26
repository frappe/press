# Copyright (c) 2019, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

import json
from typing import TYPE_CHECKING

import frappe
import requests
import wrapt
from boto3 import client
from botocore.exceptions import ClientError
from frappe.core.utils import find
from frappe.desk.doctype.tag.tag import add_tag
from frappe.query_builder import Case
from frappe.query_builder.functions import Count
from frappe.query_builder.terms import ValueWrapper
from frappe.rate_limiter import rate_limit
from frappe.utils import cint, flt, sbool, time_diff_in_hours
from frappe.utils.data import format_datetime, get_datetime
from frappe.utils.password import get_decrypted_password
from frappe.utils.typing_validations import validate_argument_types
from frappe.utils.user import is_system_user

from press.access.actions import SiteActions
from press.access.decorators import check_action
from press.access.support_access import has_support_access
from press.guards import role_guard
from press.mcp.whitelist import mcp_whitelist
from press.press.doctype.agent_job.agent_job import job_detail
from press.press.doctype.app.app import get_app_from_policies
from press.press.doctype.marketplace_app.marketplace_app import (
	get_plans_for_app,
	get_total_installs_by_app,
)
from press.press.doctype.remote_file.remote_file import (
	BACKUP_FILE_KEYS,
	get_remote_key,
	validate_files_belong_to_team,
)
from press.press.doctype.root_domain.root_domain import get_matching_domain
from press.press.doctype.server.server import is_dedicated_server
from press.press.doctype.site.site import (
	Site,
	get_updates_between_current_and_next_apps,
)
from press.press.doctype.site.site_plan_utils import (
	attach_warranty_info_to_dedicated_servers,
	get_available_warranty_quota_for_server,
	get_next_allowed_dedicated_product_warranty_change_date,
	is_product_warranty_enabled_for_plan_,
)
from press.press.doctype.site_config.site_config import parse_json_config_value
from press.press.doctype.site_plan.plan import Plan
from press.press.doctype.site_update.site_update import benches_with_available_update
from press.press.doctype.team_change.team_change import confirm_transfer
from press.utils import (
	_system_user,
	get_client_blacklisted_keys,
	get_current_team,
	get_frappe_backups,
	get_last_doc,
	log_error,
	ssrf,
	unique,
)
from press.utils.dns import check_dns_cname_a
from press.utils.user import is_desk_user

if TYPE_CHECKING:
	from press.press.doctype.bench.bench import Bench
	from press.press.doctype.database_server.database_server import DatabaseServer
	from press.press.doctype.deploy_candidate.deploy_candidate import DeployCandidate
	from press.press.doctype.release_group.release_group import ReleaseGroup
	from press.press.doctype.server.server import Server
	from press.press.doctype.team.team import Team


def protected(doctypes):
	"""
	This decorator is stupid. It works in magical ways. It checks whether the
	owner of the Doctype (one of `doctypes`) is the same as the current team.

	The stupid magical part of this decorator is how it gets the name of the
	Doctype (see: `get_protected_doctype_name`); in order of precedence:
	1. kwargs value with key `name`
	2. first value in kwargs value with key `filters` i.e. ≈ `kwargs['filters'].values()[0]`
	3. first value in the args tuple
	4. kwargs value with key `snake_case(doctypes[0])`
	"""

	if not isinstance(doctypes, list):
		doctypes = [doctypes]

	@wrapt.decorator
	def wrapper(wrapped, instance, args, kwargs):
		user_type = frappe.session.data.user_type or frappe.get_cached_value(
			"User", frappe.session.user, "user_type"
		)

		# System users have access to all endpoints, except in a team's context.
		if user_type == "System User" and not frappe.flags.in_team_context:
			return wrapped(*args, **kwargs)

		# Get the name of the document being accessed.
		if not (docname := get_protected_doctype_name(args, kwargs, doctypes)):
			frappe.throw("Name not found, API access not permitted", frappe.PermissionError)  # nosemgrep

		# A list would match any of its names in the team check below
		if not isinstance(docname, (str, int)):
			frappe.throw("Invalid name, API access not permitted", frappe.PermissionError)  # nosemgrep

		current_team = frappe.local.team().name
		for doctype in doctypes:
			if has_protected_access(doctype, docname, current_team):
				return wrapped(*args, **kwargs)

		frappe.throw("Not Permitted", frappe.PermissionError)  # nosemgrep
		return None

	return wrapper


def has_protected_access(doctype: str, docname: str, team: str) -> bool:
	if frappe.db.get_value(doctype, docname, "team") == team:
		return role_guard.permits(doctype, docname)
	return has_support_access(doctype, docname)


def get_protected_doctype_name(args: list, kwargs: dict, doctypes: list[str]):
	# 1. Name from kwargs["name"] or kwargs["doc_name"]
	if name := (kwargs.get("name") or kwargs.get("doc_name")):
		return name

	# 2. Name from first value in filters
	filters = kwargs.get("filters", {})
	if name := get_name_from_filters(filters):
		return name

	#  3. Name from first value in args
	if len(args) >= 1 and args[0]:
		return args[0]

	if len(doctypes) == 0:
		return None

	# 4. Name from snakecased first `doctypes` name
	doctype = doctypes[0]
	key = doctype.lower().replace(" ", "_")
	return kwargs.get(key)


def get_name_from_filters(filters: dict):
	values = [v for v in filters.values()]
	if len(values) == 0:
		return None

	value = values[0]
	if isinstance(value, int | str):
		return value

	return None


def validate_files_for_new_site(files: dict, team: str):
	"""Site Replication creates the site from desk, under the operator's own team."""
	if _system_user():
		return

	validate_files_belong_to_team(files, team)


def _new(site, server: str | None = None, ignore_plan_validation: bool = False):
	team = get_current_team(get_doc=True)
	if not team.enabled:
		frappe.throw(
			"You cannot create a new site because your account is disabled. Please <b>create a new account</b> or reach out to us at <a href='https://support.frappe.io'>support.frappe.io</a>"
		)

	files = site.get("files", {})
	validate_files_for_new_site(files, team.name)

	apps = [{"app": app} for app in site["apps"]]

	group = get_group_for_new_site_and_set_localisation_app(site, apps)
	domain = site.get("domain")
	if not (domain and frappe.db.exists("Root Domain", {"name": domain})):
		frappe.throw(
			"The site does not have a root domain set. Please <b>setup a root domain</b> for the site."
		)

	cluster = site.get("cluster") or frappe.db.get_single_value("Press Settings", "cluster")

	Bench = frappe.qb.DocType("Bench")
	Server = frappe.qb.DocType("Server")
	ProxyServer = frappe.qb.DocType("Proxy Server")
	ProxyServerDomain = frappe.qb.DocType("Proxy Server Domain")

	proxy_servers = (
		frappe.qb.from_(ProxyServer)
		.join(ProxyServerDomain)
		.on(ProxyServer.name == ProxyServerDomain.parent)
		.select(ProxyServer.name)
		.where(ProxyServerDomain.domain == domain)
		.where(ProxyServer.status == "Active")
	).run(as_dict=True)
	proxy_servers = [d.name for d in proxy_servers]

	bench_query = (
		frappe.qb.from_(Bench)
		.join(Server)
		.on(Bench.server == Server.name)
		.select(Bench.name, Bench.server)
		.where(Server.proxy_server.isin(proxy_servers))
		.where(Bench.status == "Active")
		.where(Bench.group == site["group"])
		.orderby(Case().when(Bench.cluster == cluster, 1).else_(0), order=frappe.qb.desc)
		.orderby(Bench.creation, order=frappe.qb.desc)
		.limit(1)
	)

	if server:
		bench_query = bench_query.where(Server.name == server)
	else:
		bench_query.orderby(Server.use_for_new_sites, order=frappe.qb.desc)

	bench = bench_query.run(as_dict=True).pop()

	plan = site["plan"]
	app_plans = site.get("selected_app_plans")
	if not ignore_plan_validation:
		validate_plan(bench.server, site.get("name"), plan, is_new=True)

	site = frappe.get_doc(
		{
			"doctype": "Site",
			"subdomain": site["name"],
			"domain": domain,
			"group": group,
			"server": server,
			"cluster": cluster,
			"apps": apps,
			"app_plans": app_plans,
			"team": team.name,
			"free": team.free_account,
			"subscription_plan": plan,
			"version": site.get("version"),
			"remote_config_file": files.get("config"),
			"remote_database_file": files.get("database"),
			"remote_public_file": files.get("public"),
			"remote_private_file": files.get("private"),
			"skip_failing_patches": site.get("skip_failing_patches", False),
		},
	)

	if app_plans and len(app_plans) > 0:
		subscription_docs = get_app_subscriptions(app_plans, team.name)

		# Set the secret keys for subscription in config
		secret_keys = {f"sk_{s.document_name}": s.secret_key for s in subscription_docs}
		site._update_configuration(secret_keys, save=False)

	site.insert(ignore_permissions=True)

	if app_plans and len(app_plans) > 0:
		# Set site in subscription docs
		for doc in subscription_docs:
			doc.site = site.name
			doc.save(ignore_permissions=True)

	return {
		"site": site.name,
		"job": frappe.db.get_value(
			"Agent Job",
			filters={
				"site": site.name,
				"job_type": ("in", ["New Site", "New Site from Backup"]),
			},
		),
	}


def get_localisation_apps_for_country(country, apps):
	"""Return the localisation marketplace apps for the country.

	Multiple marketplace apps can define a localisation app for the same
	country, so return every one whose parent marketplace app is among the
	apps being installed instead of an arbitrary single match.
	"""
	app_names = [app["app"] for app in apps]
	MarketplaceLocalisationApp = frappe.qb.DocType("Marketplace Localisation App")
	MarketplaceApp = frappe.qb.DocType("Marketplace App")
	return (
		frappe.qb.from_(MarketplaceLocalisationApp)
		.join(MarketplaceApp)
		.on(MarketplaceLocalisationApp.parent == MarketplaceApp.name)
		.select(MarketplaceLocalisationApp.marketplace_app)
		.where(MarketplaceLocalisationApp.country == country)
		.where(MarketplaceApp.app.isin(app_names or [""]))
		.run(pluck="marketplace_app")
	)


def get_group_for_new_site_and_set_localisation_app(site, apps):
	if not (localisation_country := site.get("localisation_country")):
		return site.get("group")

	# if localisation country is selected, move site to a public bench with the same localisation apps
	localisation_apps = get_localisation_apps_for_country(localisation_country, apps)
	if not localisation_apps:
		# none of the selected apps require a localisation app for this country
		return site.get("group")
	restricted_release_group_names = frappe.db.get_all(
		"Site Plan Release Group",
		pluck="release_group",
		filters={"parenttype": "Site Plan", "parentfield": "release_groups"},
	)
	ReleaseGroup = frappe.qb.DocType("Release Group")
	ReleaseGroupApp = frappe.qb.DocType("Release Group App")
	groups = (
		frappe.qb.from_(ReleaseGroup)
		.select(ReleaseGroup.name)
		.join(ReleaseGroupApp)
		.on(ReleaseGroup.name == ReleaseGroupApp.parent)
		.where(ReleaseGroupApp.app.isin(localisation_apps or [""]))
		.where(ReleaseGroup.public == 1)
		.where(ReleaseGroup.enabled == 1)
		.where(ReleaseGroup.name.notin(restricted_release_group_names or [""]))
		.where(ReleaseGroup.version == site.get("version"))
		.groupby(ReleaseGroup.name)
		.having(Count(ReleaseGroupApp.app).distinct() == len(localisation_apps))
		.run(pluck="name")
	)
	if not groups:
		frappe.throw(
			f"Localisation app for {frappe.bold(localisation_country)} is not available for version {site.get('version')}"
		)  # nosemgrep

	apps.extend({"app": app} for app in localisation_apps)
	return groups[0]


def _validate_warranty_change(
	is_new: bool,
	is_system_user: bool,
	is_current_dedicated_server_plan: bool,
	is_current_plan_supported: bool,
	new_plan: str,
	site: str,
	server: str,
) -> None:
	"""Throw if a warranty-affecting plan change is not allowed at this time."""
	if is_new or is_system_user or not is_current_dedicated_server_plan:
		return
	is_new_plan_supported = is_product_warranty_enabled_for_plan_(new_plan)
	if is_current_plan_supported == is_new_plan_supported:
		return
	if is_new_plan_supported:
		# Enabling warranty is gated only by the server quota (it consumes a slot).
		# The cooldown deliberately does not apply: the only enable the cooldown
		# would block is a site reclaiming the slot it itself just gave up, which
		# is legitimate as long as a slot is free. Rotating support to a *different*
		# site is already prevented by the quota plus the cooldown on disabling.
		quota = get_available_warranty_quota_for_server(server)
		if quota.get("available") <= 0:
			frappe.throw(
				"You have exhausted the site warranty quota for this server. To increase limit, please contact support."
			)
		return
	# Disabling warranty is gated by the cooldown to deter freeing a slot only to
	# rotate it onto another site.
	next_warranty_change = get_next_allowed_dedicated_product_warranty_change_date(site)
	if get_datetime() < next_warranty_change:
		pretty_date = format_datetime(next_warranty_change, "MMM d, YYYY hh:mm a")
		frappe.throw(f"Cannot change product warranty for this site before {pretty_date}")  # nosemgrep


def _is_free_dedicated_plan_allowed(server: str, new_site_plan: dict) -> bool:
	"""Return True when a zero-price dedicated plan is permitted for *server*."""
	if not new_site_plan.get("dedicated_server_plan", 0):
		return False
	if frappe.db.get_value("Server", server, "team") != get_current_team():
		return False
	if not new_site_plan.get("restrict_based_on_dedicated_server_plan", 0):
		return True
	min_price = new_site_plan.get("minimum_server_price_usd", 0)
	return get_dedicated_server_price(server) >= min_price


def get_dedicated_server_price(server: str) -> float:
	"""Combined monthly USD cost of a dedicated server: app server plan + its database server plan."""
	app_server_plan, database_server = frappe.db.get_value("Server", server, ["plan", "database_server"])
	app_server_price = frappe.db.get_value("Server Plan", app_server_plan, "price_usd") or 0

	database_server_price = 0
	if database_server:
		database_server_plan = frappe.db.get_value("Database Server", database_server, "plan")
		database_server_price = frappe.db.get_value("Server Plan", database_server_plan, "price_usd") or 0

	return app_server_price + database_server_price


@validate_argument_types
def validate_plan(server: str, site: str, new_plan: str, is_new: bool = False) -> None:
	if not frappe.db.exists("Site Plan", new_plan):
		frappe.throw(f"Plan {new_plan} does not exist", frappe.DoesNotExistError)  # nosemgrep

	if is_new:
		is_current_plan_supported, is_current_dedicated_server_plan = False, False
	else:
		plan_name = frappe.get_value("Site", site, "plan")
		if not plan_name:
			is_current_plan_supported = False
			is_current_dedicated_server_plan = False
		else:
			is_current_plan_supported, is_current_dedicated_server_plan = frappe.db.get_value(
				"Site Plan",
				plan_name,
				["support_included", "dedicated_server_plan"],
			) or (False, False)

	new_site_plan = frappe.db.get_value(
		"Site Plan",
		new_plan,
		[
			"price_usd",
			"dedicated_server_plan",
			"restrict_based_on_dedicated_server_plan",
			"minimum_server_price_usd",
		],
		as_dict=True,
	)

	is_system_user = frappe.session.data.user_type == "System User"

	_validate_warranty_change(
		is_new,
		is_system_user,
		is_current_dedicated_server_plan,
		is_current_plan_supported,
		new_plan,
		site,
		server,
	)

	if new_site_plan.get("price_usd", 0) > 0:
		return

	if _is_free_dedicated_plan_allowed(server, new_site_plan):
		return

	if frappe.session.data.user_type == "System User":
		return

	frappe.throw("You are not allowed to use this plan")  # nosemgrep


def validate_own_server(server: str):
	if is_desk_user(frappe.session.user):
		return

	if frappe.db.get_value("Server", server, "team") != get_current_team():
		# Keep this message generic
		frappe.throw("You can only create benches on your servers", frappe.PermissionError)


def validate_group_for_new_site(group: str):
	"""A site goes on a public bench or a bench of its team."""
	if is_desk_user(frappe.session.user):
		return

	team = get_current_team(get_doc=True)
	owner = frappe.db.get_value("Release Group", group, ["public", "team"], as_dict=True)
	if owner and (owner.public or owner.team in (team.name, team.parent_team)):
		return

	if group not in get_restricted_release_group_names():
		frappe.throw(
			"You can only create sites on public benches and your own benches", frappe.PermissionError
		)


@frappe.whitelist()
def new(site):
	"""
	Dedicated server flow:
	- Search for existing bench group with matching version and selected apps deployed on selected server
	- Reuse group if found, otherwise provision new bench and create site

	Shared/public server flow:
	- If plans supports it, deploy private bench and create site
	- Else create site on shared bench
	"""
	if not hasattr(site, "domain") and not site.get("domain"):
		site["domain"] = frappe.db.get_single_value("Press Settings", "domain")

	selected_dedicated_server = site.get("server")
	plan = site.get("plan")
	apps = site.get("apps", ["frappe"])
	apps = [app for app in apps if app]

	if selected_dedicated_server:
		validate_own_server(selected_dedicated_server)
		if localisation_country := site.get("localisation_country"):
			localisation_app = frappe.db.get_value(
				"Marketplace Localisation App",
				{"country": localisation_country},
				"marketplace_app",
			)
			if localisation_app and localisation_app not in apps:
				apps.append(localisation_app)

		version = site.get("version")
		existing_release_group = _get_existing_bench_group_for_dedicated_server(
			server=selected_dedicated_server,
			version=version,
			apps=apps,
		)
		if existing_release_group:
			team = get_current_team(get_doc=True)
			app_plans = site.get("selected_app_plans")
			site_doc = frappe.get_doc(
				{
					"doctype": "Site",
					"subdomain": site.get("name"),
					"domain": site.get("domain"),
					"group": existing_release_group,
					"server": selected_dedicated_server,
					"cluster": site.get("cluster"),
					"apps": [{"app": app} for app in apps],
					"app_plans": app_plans,
					"team": team.name,
					"free": team.free_account,
					"subscription_plan": plan,
					"version": version,
				},
			)
			site_doc.insert(ignore_permissions=True)

			return {
				"site": site_doc.name,
				"job": frappe.db.get_value(
					"Agent Job",
					filters={
						"site": site_doc.name,
						"job_type": ("in", ["New Site", "New Site from Backup"]),
					},
				),
			}
		apps = site.get("apps")
		return create_site_on_private_bench(
			subdomain=site.get("name"),
			plan=plan,
			cluster=site.get("cluster"),
			apps=apps,
			version=version,
			provider=site.get("provider"),
			localisation_country=localisation_country,
			server=selected_dedicated_server,
		)

	if frappe.db.get_value("Site Plan", plan, "private_bench_support"):
		return create_site_on_private_bench(
			subdomain=site.get("name"),
			plan=plan,
			cluster=site.get("cluster"),
			apps=apps,
			version=site.get("version"),
			provider=site.get("provider"),
			localisation_country=site.get("localisation_country"),
		)

	if group := site.get("group"):
		validate_group_for_new_site(group)
	return _new(site)


def _get_existing_bench_group_for_dedicated_server(
	server: str,
	version: str,
	apps: list[str],
) -> str | None:
	"""
	Find an existing bench group deployed on the selected server that matches version and  includes all selected apps
	"""
	team = get_current_team()
	selected_apps = {app for app in apps if app}
	if not selected_apps or not version or not server:
		return None

	# Query benches on the selected server with matching app list
	Bench = frappe.qb.DocType("Bench")
	ReleaseGroup = frappe.qb.DocType("Release Group")

	benches = (
		frappe.qb.from_(Bench)
		.join(ReleaseGroup)
		.on(Bench.group == ReleaseGroup.name)
		.select(Bench.group)
		.where(Bench.server == server)
		.where(Bench.team == team)
		.where(Bench.status == "Active")
		.where(ReleaseGroup.version == version)
		.where(ReleaseGroup.enabled == 1)
	).run(as_dict=True)

	if not benches:
		return None

	release_groups = list({bench["group"] for bench in benches})
	group_apps = frappe.db.get_all(
		"Release Group App",
		filters={"parent": ("in", release_groups)},
		fields=["parent", "app"],
	)
	apps_by_group: dict[str, set[str]] = {}
	for row in group_apps:
		apps_by_group.setdefault(row.parent, set()).add(row.app)

	for bench in benches:
		bench_apps = apps_by_group.get(bench["group"], set())
		if selected_apps.issubset(bench_apps):
			return bench["group"]

	return None


def create_site_on_private_bench(
	subdomain: str,
	plan: str,
	cluster: str,
	apps: list[str],
	version: str,
	provider: str,
	localisation_country: str | None = None,
	server: str = "",
) -> dict:
	team = get_current_team()

	if localisation_country:
		localisation_app = frappe.db.get_value(
			"Marketplace Localisation App",
			{"country": localisation_country},
			"marketplace_app",
		)
		if localisation_app:
			apps.append(localisation_app)

	app_names = [app for app in apps if app != "frappe"]

	AppSource = frappe.qb.DocType("App Source")
	AppSourceVersion = frappe.qb.DocType("App Source Version")
	frappe_app_source = (
		frappe.qb.from_(AppSource)
		.left_join(AppSourceVersion)
		.on(AppSource.name == AppSourceVersion.parent)
		.select(AppSource.name.as_("source"), AppSource.app, AppSourceVersion.version)
		.where(AppSource.app == "frappe")
		.where(AppSource.public == 1)
		.where(AppSourceVersion.version == version)
		.run(as_dict=True)
	)

	if app_names:
		MarketplaceApp = frappe.qb.DocType("Marketplace App")
		MarketplaceAppVersion = frappe.qb.DocType("Marketplace App Version")
		app_sources = (
			frappe.qb.from_(MarketplaceApp)
			.left_join(MarketplaceAppVersion)
			.on(MarketplaceApp.name == MarketplaceAppVersion.parent)
			.select(
				MarketplaceApp.name.as_("app"),
				MarketplaceAppVersion.source,
			)
			.where(MarketplaceApp.name.isin(app_names))
			.where(MarketplaceAppVersion.version == version)
			.orderby(MarketplaceAppVersion.version, order=frappe.qb.desc)
			.run(as_dict=True)
		)
	else:
		app_sources = []

	apps_with_sources = []
	sources = {x.app: x.source for x in frappe_app_source + app_sources}
	for app in apps:
		if app not in sources:
			frappe.throw(f"Source not found for app {app}. Please verify for a valid app source.")

		apps_with_sources.append({"app": app, "source": sources[app]})

	# Create Site Group Deploy with auto_provision_bench flag
	site_group_deploy = frappe.get_doc(
		{
			"doctype": "Site Group Deploy",
			"auto_provision_bench": 1,
			"site_plan": plan,
			"subdomain": subdomain,
			"apps": apps_with_sources,
			"cluster": cluster,
			"version": version,
			"team": team,
			"provider": provider,
			"server": server,
		}
	).insert(ignore_permissions=True)

	return {
		"site_group_deploy": site_group_deploy.name,
	}


def get_app_subscriptions(app_plans, team_name: str):
	subscriptions = []
	team: Team | None = None

	for app_name, plan_name in app_plans.items():
		is_free = frappe.db.get_value("Marketplace App Plan", plan_name, "is_free")
		if not is_free:
			if not team:
				team = frappe.get_doc("Team", team_name)
			if not team.can_install_paid_apps():
				frappe.throw(
					"You cannot install a Paid app on Free Credits. Please buy credits before trying to install again."
				)

		new_subscription = frappe.get_doc(
			{
				"doctype": "Subscription",
				"document_type": "Marketplace App",
				"document_name": app_name,
				"plan_type": "Marketplace App Plan",
				"plan": plan_name,
				"enabled": 1,
				"team": team_name,
			}
		).insert(ignore_permissions=True)

		subscriptions.append(new_subscription)

	return subscriptions


@frappe.whitelist()
@protected("Site")
def jobs(filters=None, order_by=None, limit_start=None, limit_page_length=None):
	jobs = frappe.get_all(
		"Agent Job",
		fields=["name", "job_type", "creation", "status", "start", "end", "duration"],
		filters=filters,
		start=limit_start,
		limit=limit_page_length,
		order_by=order_by or "creation desc",
	)

	for job in jobs:
		job["status"] = "Pending" if job["status"] == "Undelivered" else job["status"]

	return jobs


def _get_job_team(job_doc) -> str | None:
	if job_doc.site:
		return frappe.db.get_value("Site", job_doc.site, "team")
	if job_doc.bench:
		return frappe.db.get_value("Bench", job_doc.bench, "team")
	if job_doc.server:
		server_type = frappe.db.get_value("Agent Job", job_doc.name, "server_type")
		if server_type == "Server":
			return frappe.db.get_value("Server", job_doc.server, "team")
		if server_type == "Database Server":
			return frappe.db.get_value("Database Server", job_doc.server, "team")
	return None


@frappe.whitelist()
def job(job):
	job_doc = frappe.get_doc("Agent Job", job)

	job_team = _get_job_team(job_doc)
	current_team = get_current_team()
	if job_team and job_team != current_team:
		frappe.throw("Not permitted to access this job", frappe.PermissionError)

	whitelisted_fields = {"name", "job_type", "creation", "status", "start", "end", "duration"}
	job = frappe._dict({k: v for k, v in job_doc.as_dict().items() if k in whitelisted_fields})

	if job.status == "Undelivered":
		job.status = "Pending"

	job.steps = frappe.get_all(
		"Agent Job Step",
		filters={"agent_job": job.name},
		fields=["step_name", "status", "start", "end", "duration", "output"],
		order_by="creation",
	)
	return job


@frappe.whitelist()
@protected("Site")
def running_jobs(name):
	jobs = frappe.get_all("Agent Job", filters={"status": ("in", ("Pending", "Running")), "site": name})
	return [job_detail(job.name) for job in jobs]


@frappe.whitelist()
@protected("Site")
def backup_history(name: str, start_date: str, end_date: str, refresh: bool = False):
	"""Whether a backup was taken on each day of the range, answered even for days the list hides.

	Deliberately not a doc method: the page asks repeatedly while a trail is being built,
	and run_doc_method returns the whole Site document with every answer.
	"""
	from press.press.doctype.site_backup.backup_history import get_backup_history

	if not isinstance(name, str):
		frappe.throw("Could not read the site name. Give it as text, for example demo.frappe.cloud.")

	return get_backup_history(name, start_date, end_date, refresh=cint(refresh))


@frappe.whitelist()
@protected("Site")
def backups(name):
	available_offsite_backups = frappe.db.get_single_value("Press Settings", "offsite_backups_count") or 30
	fields = [
		"name",
		"with_files",
		"database_file",
		"database_size",
		"database_url",
		"config_file_size",
		"config_file_url",
		"config_file",
		"private_file",
		"private_size",
		"private_url",
		"public_file",
		"public_size",
		"public_url",
		"creation",
		"status",
		"offsite",
		"remote_database_file",
		"remote_public_file",
		"remote_private_file",
		"remote_config_file",
	]
	latest_backups = frappe.get_all(
		"Site Backup",
		fields=fields,
		filters={"site": name, "files_availability": "Available", "offsite": 0},
		order_by="creation desc",
		limit=10,
	)
	offsite_backups = frappe.get_all(
		"Site Backup",
		fields=fields,
		filters={"site": name, "files_availability": "Available", "offsite": 1},
		order_by="creation desc",
		limit_page_length=available_offsite_backups,
	)
	return sorted(latest_backups + offsite_backups, key=lambda x: x["creation"], reverse=True)


@frappe.whitelist()
@protected("Site")
def get_backup_link(name, backup, file):
	if file not in BACKUP_FILE_KEYS:
		frappe.throw("Invalid file type")  # nosemgrep

	try:
		remote_file = frappe.db.get_value(
			"Site Backup",
			{"name": backup, "site": name},
			f"remote_{file}_file",
		)
		return frappe.get_doc("Remote File", remote_file).get_download_link()
	except ClientError:
		log_error(title="Offsite Backup Response Exception")


@frappe.whitelist()
@protected("Site")
def domains(name):
	domains = frappe.get_all(
		"Site Domain",
		fields=["name", "domain", "status", "retry_count", "redirect_to_primary"],
		filters={"site": name},
	)
	host_name = frappe.db.get_value("Site", name, "host_name")
	primary = find(domains, lambda x: x.domain == host_name)
	if primary:
		primary.primary = True
	domains.sort(key=lambda domain: not domain.primary)
	return domains


@frappe.whitelist()
def app_details_for_new_public_site():
	fields = [
		"name",
		"title",
		"image",
		"description",
		"app",
		"route",
		"subscription_type",
		{"sources": ["source", "version"]},
		{"localisation_apps": ["marketplace_app", "country"]},
	]

	marketplace_apps = frappe.qb.get_query(
		"Marketplace App",
		fields=fields,
		filters={"status": "Published", "show_for_site_creation": 1},
	).run(as_dict=True)

	marketplace_app_sources = [app["sources"][0]["source"] for app in marketplace_apps if app["sources"]]

	if not marketplace_app_sources:
		return []

	AppSource = frappe.qb.DocType("App Source")
	MarketplaceApp = frappe.qb.DocType("Marketplace App")
	app_source_details = (
		frappe.qb.from_(AppSource)
		.select(
			AppSource.name,
			AppSource.app,
			AppSource.repository_url,
			AppSource.repository,
			AppSource.repository_owner,
			AppSource.branch,
			AppSource.team,
			AppSource.public,
			MarketplaceApp.title.as_("app_title"),
			AppSource.frappe,
		)
		.join(MarketplaceApp)
		.on(AppSource.app == MarketplaceApp.app)
		.where(AppSource.name.isin(marketplace_app_sources))
		.run(as_dict=True)
	)

	total_installs_by_app = get_total_installs_by_app()
	for app in marketplace_apps:
		app["plans"] = get_plans_for_app(app.app)
		app["total_installs"] = total_installs_by_app.get(app.app, 0)
		source_detail = find(app_source_details, lambda x: x.app == app.app)
		if source_detail:
			app.update({**source_detail})

	return marketplace_apps


def _attach_dedicated_server_prices(servers: list[dict]) -> None:
	# Plans with `minimum_server_price_usd` need it, as in `_get_team_dedicated_server_info`
	for server in servers:
		server["price_usd"] = get_dedicated_server_price(server["name"])


def _get_dedicated_server_info_for_release_group(release_group_name: str) -> dict:
	"""
	check servers linked to a release group and determine dedicated server deployment options.

	Returns dict with:
	- case: str - one of:
		- "dedicated_only_single" - exactly one dedicated server
		- "dedicated_only_multiple" - multiple dedicated servers
		- "user_choice_single" - one dedicated server and other public server(s)
		- "user_choice_multiple" - multiple dedicated servers and public server(s)
		- "no_dedicated_server"
	- dedicated_servers: list - Available dedicated servers for user selection
	"""
	current_team = get_current_team()

	linked_servers = frappe.db.get_all(
		"Release Group Server",
		filters={"parent": release_group_name, "parenttype": "Release Group"},
		pluck="server",
	)

	if not linked_servers:
		return {
			"case": "no_dedicated_server",
			"dedicated_servers": [],
		}

	servers = frappe.db.get_all(
		"Server",
		filters={"name": ("in", linked_servers), "status": "Active"},
		fields=["name", "title", "public", "team", "cluster", "provider"],
	)

	servers = attach_warranty_info_to_dedicated_servers(servers)

	public_servers = [s for s in servers if s.public]
	team_private_servers = [s for s in servers if not s.public and s.team == current_team]
	_attach_dedicated_server_prices(team_private_servers)

	num_private = len(team_private_servers)
	has_public_server = bool(public_servers)

	if has_public_server:
		if num_private == 1:
			return {
				"case": "user_choice_single",
				"dedicated_servers": team_private_servers,
			}
		if num_private > 1:
			return {
				"case": "user_choice_multiple",
				"dedicated_servers": team_private_servers,
			}
	else:
		if num_private == 1:
			return {
				"case": "dedicated_only_single",
				"dedicated_servers": team_private_servers,
			}
		if num_private > 1:
			return {
				"case": "dedicated_only_multiple",
				"dedicated_servers": team_private_servers,
			}

	return {
		"case": "no_dedicated_server",
		"dedicated_servers": [],
	}


def _get_team_dedicated_server_info(for_server: str | None = None):
	team = get_current_team()

	filters = {
		"team": team,
		"status": "Active",
		**({"name": for_server} if for_server else {}),
	}

	servers = frappe.db.get_all(
		"Server",
		filters=filters,
		fields=[
			"name",
			"title",
			"cluster",
			"provider",
			"plan",
			"public",
		],
	)
	servers = [server for server in servers if role_guard.permits("Server", server.name)]
	only_on_servers = role_guard.creation.only_on_servers()
	if only_on_servers:
		permitted = role_guard.creation.creation_servers()
		servers = [server for server in servers if server.name in permitted]

	for server in servers:
		# Combined app server + database server cost, matching the gate in
		# `_is_plan_allowed_on_server` so the UI and backend agree.
		server["price_usd"] = get_dedicated_server_price(server["name"])

	if for_server:
		servers = attach_warranty_info_to_dedicated_servers(servers)

	if not servers:
		if for_server:
			frappe.throw(f"Server {for_server} not found")  # nosemgrep
		return {
			"case": "no_dedicated_server",
			"dedicated_servers": [],
		}

	if len(servers) == 1:
		return {
			"case": "dedicated_only_single" if for_server or only_on_servers else "user_choice_single",
			"dedicated_servers": servers,
		}

	return {
		"case": "dedicated_only_multiple" if only_on_servers else "user_choice_multiple",
		"dedicated_servers": servers,
	}


@frappe.whitelist()
def get_release_group_policies_for_site(version: str | None = None, for_bench: str | None = None):
	"""Get mandatory apps from polices for a given version
	If a bench is specified we can get the version from there otherwise we will use the version passed as argument
	"""
	from press.press.doctype.bench.bench import get_apps_in_bench

	apps_in_bench = set()

	if not version and not for_bench:
		frappe.throw("Version or bench must be specified", frappe.ValidationError)

	if not version and for_bench:
		version = frappe.db.get_value("Release Group", for_bench, "version")

	if for_bench:
		apps_in_bench = set(get_apps_in_bench(for_bench))

	assert version, "Version must be specified or derived from bench"

	mandatory_apps = {
		app["app"]
		for app in get_app_from_policies(scope="Frappe Version", target=version, for_installation=True)
	}
	mandatory_apps = mandatory_apps.intersection(apps_in_bench)

	return {"policies": list(mandatory_apps)}


@frappe.whitelist()
def options_for_new(for_bench: str | None = None, for_server: str | None = None):  # noqa: C901
	from press.press.doctype.cloud_provider.cloud_provider import get_cloud_providers
	from press.utils import get_nearest_cluster

	available_versions = get_available_versions(for_bench)

	unique_app_sources = []
	for version in available_versions:
		for app_source in version.group.bench_app_sources:
			if app_source not in unique_app_sources:
				unique_app_sources.append(app_source)

	if for_bench:
		app_source_details = frappe.db.get_all(
			"App Source",
			[
				"name",
				"app",
				"repository_url",
				"repository",
				"repository_owner",
				"branch",
				"team",
				"public",
				"app_title",
				"frappe",
			],
			filters={"name": ("in", unique_app_sources)},
		)

		unique_apps = []
		app_source_details_grouped = {}
		for app_source in app_source_details:
			if app_source.app not in unique_apps:
				unique_apps.append(app_source.app)
			app_source_details_grouped[app_source.name] = app_source

		marketplace_apps = frappe.db.get_all(
			"Marketplace App",
			fields=[
				"title",
				"image",
				"description",
				"app",
				"route",
				"subscription_type",
			],
			filters={"app": ("in", unique_apps)},
		)
		total_installs_by_app = get_total_installs_by_app()
		marketplace_details = {}

		for app in unique_apps:
			details = find(marketplace_apps, lambda x: x.app == app)
			if details:
				details["plans"] = get_plans_for_app(app)
				details["total_installs"] = total_installs_by_app.get(app, 0)
				marketplace_details[app] = details

		set_default_apps(app_source_details_grouped)
	else:
		app_source_details_grouped = app_details_for_new_public_site()
		# app source details are all fetched from marketplace apps for public sites
		marketplace_details = None

	default_domain = frappe.db.get_single_value("Press Settings", "domain")
	cluster_specific_root_domains = frappe.db.get_all(
		"Root Domain",
		{"name": ("like", f"%.{default_domain}"), "enabled": 1},
		["name", "default_cluster as cluster"],
	)

	# providers list from all clusters across versions
	unique_providers = {}
	cloud_providers = get_cloud_providers()
	existing_clusters = set()

	for version in available_versions:
		for cluster in version.group.clusters or []:
			existing_clusters.add(cluster.get("name"))
			provider_name = cluster.get("cloud_provider")
			if provider_name and provider_name in cloud_providers and provider_name not in unique_providers:
				provider_info = cloud_providers.get(provider_name, {})
				unique_providers[provider_name] = {
					"name": provider_name,
					"title": provider_info.get("title", provider_name),
					"image": provider_info.get("image"),
				}

	# Get additional clusters with active servers for deploying sites on private benches
	private_bench_clusters = []
	if not for_bench:
		private_bench_clusters = get_additional_clusters_for_private_benches(
			existing_clusters, cloud_providers, unique_providers
		)

	return {
		"versions": available_versions,
		"domain": default_domain,
		"closest_cluster": get_nearest_cluster(),
		"cluster_specific_root_domains": cluster_specific_root_domains,
		"marketplace_details": marketplace_details,
		"app_source_details": app_source_details_grouped,
		"providers": list(unique_providers.values()),
		"additional_clusters": private_bench_clusters,
		"dedicated_server_config": (_get_team_dedicated_server_info(for_server) if not for_bench else []),
	}


def set_default_apps(app_source_details_grouped):
	press_settings = frappe.get_single("Press Settings")
	default_apps = press_settings.get_default_apps()

	for app_source in app_source_details_grouped.values():
		if app_source["app"] in default_apps:
			app_source["preinstalled"] = True


def get_available_versions(for_bench: str | None = None):
	available_versions = []
	restricted_release_group_names = get_restricted_release_group_names()
	filters: dict[str, int | bool | tuple] = {}
	release_group_filters: dict[str, int | str | bool | tuple] = {}

	if for_bench:
		version = frappe.db.get_value("Release Group", for_bench, "version")
		filters = {"name": version}

		release_group_filters = {"name": for_bench}
	else:
		filters = {"public": True, "status": ("!=", "End of Life")}
		release_group_filters = {
			"public": 1,
			"enabled": 1,
			"saas_bench": 0,
			"name": (
				"not in",
				restricted_release_group_names,
			),  # filter out restricted release groups
		}

	versions = frappe.db.get_all(
		"Frappe Version",
		["name", "default", "status", "number"],
		filters,
		order_by="number desc",
	)

	for version in versions:
		release_group_filters["version"] = version.name
		release_group = frappe.db.get_value(
			"Release Group",
			fieldname=["name", "`default`", "title", "public"],
			filters=release_group_filters,
			order_by="creation desc",
			as_dict=1,
		)

		if release_group:
			version.group = release_group
			if for_bench:
				version.group.dedicated_server_config = (
					_get_dedicated_server_info_for_release_group(release_group.name) or {}
				)

			set_bench_and_clusters(version, for_bench)

			if version.group and version.group.bench and version.group.clusters:
				available_versions.append(version)

	return available_versions


def get_restricted_release_group_names():
	return frappe.db.get_all(
		"Site Plan Release Group",
		pluck="release_group",
		filters={"parenttype": "Site Plan", "parentfield": "release_groups"},
	)


def set_bench_and_clusters(version, for_bench):
	# here we get the last created bench for the release group
	# assuming the last created bench is the latest one
	bench = frappe.db.get_value(
		"Bench",
		filters={"status": "Active", "group": version.group.name},
		order_by="creation desc",
	)
	if bench:
		version.group.bench = bench
		version.group.bench_app_sources = frappe.db.get_all(
			"Bench App", {"parent": bench, "app": ("!=", "frappe")}, pluck="source"
		)
		cluster_names = unique(
			frappe.db.get_all(
				"Bench",
				filters={"candidate": frappe.db.get_value("Bench", bench, "candidate")},
				pluck="cluster",
			)
		)

		allowed_cluster_names: list[str] = []
		if for_bench:
			current_team = get_current_team()
			release_group_servers = frappe.db.get_all(
				"Release Group Server",
				filters={"parent": version.group.name, "parenttype": "Release Group"},
				pluck="server",
			)

			if release_group_servers:
				server_clusters = frappe.db.get_all(
					"Server",
					filters={
						"status": "Active",
						"name": ("in", release_group_servers),
						"cluster": ("in", cluster_names),
					},
					or_filters={
						"public": 1,
						"team": current_team,
					},
					pluck="cluster",
				)
				allowed_cluster_names = list(set(server_clusters))
		else:
			public_servers_clusters = frappe.db.get_all(
				"Server",
				filters={
					"status": "Active",
					"public": 1,
					"cluster": ("in", cluster_names),
				},
				pluck="cluster",
			)
			allowed_cluster_names = list(set(public_servers_clusters))

		filters = {"name": ("in", allowed_cluster_names)}
		if not for_bench:
			filters["public"] = 1

		version.group.clusters = frappe.db.get_all(
			"Cluster",
			filters=filters,
			fields=["name", "title", "image", "beta", "cloud_provider"],
		)


def get_additional_clusters_for_private_benches(existing_clusters, cloud_providers, unique_providers):
	"""
	Fetch clusters from active public servers that are not already in existing_clusters(from benches linked to public release groups) and have a provider that's enabled in at least Site Plan with Private Bench enabled
	"""
	private_bench_site_plans_providers = frappe.db.get_all(
		"Site Plan",
		filters={"private_bench_support": 1, "enabled": 1, "dedicated_server_plan": 0},
		pluck="name",
	)

	if not private_bench_site_plans_providers:
		return []

	filters = {"parent": ("in", private_bench_site_plans_providers)}

	allowed_providers = frappe.db.get_all(
		"Cloud Providers",
		filters=filters,
		pluck="cloud_provider",
	)

	if not allowed_providers:
		return []

	servers_from_allowed_providers = frappe.db.get_all(
		"Server",
		filters={
			"status": "Active",
			"public": 1,
			"provider": ("in", allowed_providers),
		},
		fields=["cluster", "provider"],
	)

	additional_clusters = []
	seen_clusters = set()
	for server in servers_from_allowed_providers:
		cluster_name = server.get("cluster")
		if cluster_name in existing_clusters or cluster_name in seen_clusters:
			continue

		provider_name = server.get("provider")

		cluster_info = frappe.db.get_value(
			"Cluster",
			{"name": cluster_name, "public": 1},
			["name", "title", "image", "beta", "cloud_provider"],
			as_dict=True,
		)

		if cluster_info:
			additional_clusters.append(cluster_info)
			seen_clusters.add(cluster_name)

			if provider_name and provider_name in cloud_providers and provider_name not in unique_providers:
				provider_info = cloud_providers.get(provider_name, {})
				unique_providers[provider_name] = {
					"name": provider_name,
					"title": provider_info.get("title", provider_name),
					"image": provider_info.get("image"),
				}

	return additional_clusters


@frappe.whitelist()
def get_domain():
	return frappe.db.get_value("Press Settings", "Press Settings", ["domain"])


@frappe.whitelist()
def get_new_site_options(group: str | None = None):
	team = get_current_team()
	apps = set()
	filters: dict[str, bool | str] = {"enabled": True}
	versions_filters: dict[str, tuple | str | bool] = {"public": True}

	if group:  # private bench
		filters.update({"name": group, "team": team})
	else:
		filters.update({"public": True})
		versions_filters.update({"status": ("!=", "End of Life")})

	versions = frappe.get_all(
		"Frappe Version",
		["name", "number", "default", "status"],
		filters=versions_filters,
		order_by="`default` desc, number desc",
	)

	for version in versions:
		filters.update({"version": version.name})
		rg = frappe.get_all(
			"Release Group",
			fields=["name", "`default`", "title"],
			filters=filters,
			limit=1,
		)
		if not rg:
			continue
		rg = rg[0]

		benches = frappe.get_all(
			"Bench",
			filters={"status": "Active", "group": rg.name},
			order_by="creation desc",
			limit=1,
		)
		if not benches:
			continue

		bench_name = benches[0].name
		bench_apps = frappe.get_all("Bench App", {"parent": bench_name}, pluck="source")
		app_sources = frappe.get_all(
			"App Source",
			[
				"name",
				"app",
				"repository_url",
				"repository",
				"repository_owner",
				"branch",
				"team",
				"public",
				"app_title",
				"frappe",
			],
			filters={"name": ("in", bench_apps)},
			or_filters={"public": True, "team": team},
		)
		rg["apps"] = sorted(app_sources, key=lambda x: bench_apps.index(x.name))

		# Regions with latest update
		cluster_names = unique(
			frappe.db.get_all(
				"Bench",
				filters={"candidate": frappe.db.get_value("Bench", bench_name, "candidate")},
				pluck="cluster",
			)
		)
		rg["clusters"] = frappe.db.get_all(
			"Cluster",
			filters={"name": ("in", cluster_names), "public": True},
			fields=["name", "title", "image", "beta"],
		)
		version["group"] = rg
		apps.update([source.app for source in app_sources])

	marketplace_apps = frappe.db.get_all(
		"Marketplace App",
		fields=["title", "image", "description", "app", "route"],
		filters={"app": ("in", list(apps))},
	)
	return {
		"versions": versions,
		"marketplace_apps": {row.app: row for row in marketplace_apps},
	}


@frappe.whitelist()
def get_site_plans():
	plans = Plan.get_plans(
		doctype="Site Plan",
		fields=[
			"name",
			"plan_title",
			"plan_description",
			"price_usd",
			"price_inr",
			"cpu_time_per_day",
			"max_storage_usage",
			"max_database_usage",
			"database_access",
			"support_included",
			"offsite_backups",
			"private_benches",
			"monitor_access",
			"dedicated_server_plan",
			"is_trial_plan",
			"allow_downgrading_from_other_plan",
			"private_bench_support",
			"restrict_based_on_dedicated_server_plan",
			"minimum_server_price_usd",
		],
		# TODO: Remove later, temporary change because site plan has all document_type plans
		filters={"document_type": "Site"},
	)

	# Fetch cloud_providers for each plan
	for plan in plans:
		plan.cloud_providers = frappe.get_all(
			"Cloud Providers",
			filters={"parent": plan.name},
			fields=["cloud_provider"],
			pluck="cloud_provider",
		)

	plan_names = [x.name for x in plans]
	if len(plan_names) == 0:
		return []

	filtered_plans = []

	SitePlan = frappe.qb.DocType("Site Plan")
	Bench = frappe.qb.DocType("Bench")
	ReleaseGroup = frappe.qb.DocType("Release Group")
	SitePlanReleaseGroup = frappe.qb.DocType("Site Plan Release Group")
	SitePlanAllowedApp = frappe.qb.DocType("Site Plan Allowed App")

	plan_details_query = (
		frappe.qb.from_(SitePlan)
		.select(SitePlan.name, SitePlanReleaseGroup.release_group, SitePlanAllowedApp.app)
		.left_join(SitePlanReleaseGroup)
		.on(SitePlanReleaseGroup.parent == SitePlan.name)
		.left_join(SitePlanAllowedApp)
		.on(SitePlanAllowedApp.parent == SitePlan.name)
		.where(SitePlan.name.isin(plan_names))
	)

	plan_details_with_bench_query = (
		frappe.qb.from_(plan_details_query)
		.select(
			plan_details_query.name,
			plan_details_query.release_group,
			plan_details_query.app,
			Bench.cluster,
			ReleaseGroup.version,
		)
		.left_join(Bench)
		.on(Bench.group == plan_details_query.release_group)
		.left_join(ReleaseGroup)
		.on(ReleaseGroup.name == plan_details_query.release_group)
		.where(Bench.status == "Active")
	)

	plan_details = plan_details_with_bench_query.run(as_dict=True)
	plan_details_dict = get_plan_details_dict(plan_details)

	for plan in plans:
		if plan.name in plan_details_dict:
			plan.clusters = plan_details_dict[plan.name]["clusters"]
			plan.allowed_apps = plan_details_dict[plan.name]["allowed_apps"]
			plan.bench_versions = plan_details_dict[plan.name]["bench_versions"]
			plan.restricted_plan = True
		else:
			plan.clusters = []
			plan.allowed_apps = []
			plan.bench_versions = []
			plan.restricted_plan = False
		filtered_plans.append(plan)

	return filtered_plans


def get_plan_details_dict(plan_details):
	plan_details_dict = {}

	for plan in plan_details:
		if plan["name"] not in plan_details_dict:
			plan_details_dict[plan["name"]] = {
				"allowed_apps": [],
				"release_groups": [],
				"clusters": [],
				"bench_versions": [],
			}
		if (
			plan["release_group"]
			and plan["release_group"] not in plan_details_dict[plan["name"]]["release_groups"]
		):
			plan_details_dict[plan["name"]]["release_groups"].append(plan["release_group"])
		if plan["app"] and plan["app"] not in plan_details_dict[plan["name"]]["allowed_apps"]:
			plan_details_dict[plan["name"]]["allowed_apps"].append(plan["app"])
		if plan["cluster"] and plan["cluster"] not in plan_details_dict[plan["name"]]["clusters"]:
			plan_details_dict[plan["name"]]["clusters"].append(plan["cluster"])
		if plan["version"] and plan["version"] not in plan_details_dict[plan["name"]]["bench_versions"]:
			plan_details_dict[plan["name"]]["bench_versions"].append(plan["version"])
	return plan_details_dict


@frappe.whitelist()
def get_plans(name=None, rg=None):
	site_name = name
	plans = Plan.get_plans(
		doctype="Site Plan",
		fields=[
			"name",
			"plan_title",
			"price_usd",
			"price_inr",
			"cpu_time_per_day",
			"max_storage_usage",
			"max_database_usage",
			"database_access",
			"support_included",
			"offsite_backups",
			"private_benches",
			"monitor_access",
			"dedicated_server_plan",
			"allow_downgrading_from_other_plan",
		],
		# TODO: Remove later, temporary change because site plan has all document_type plans
		filters={"document_type": "Site"},
	)

	if site_name or rg:
		team = get_current_team()
		release_group_name = rg if rg else frappe.db.get_value("Site", site_name, "group")
		release_group = frappe.get_doc("Release Group", release_group_name)
		is_private_bench = release_group.team == team and not release_group.public
		is_system_user = frappe.db.get_value("User", frappe.session.user, "user_type") == "System User"
		# poor man's bench paywall
		# this will not allow creation of $10 sites on private benches
		# wanted to avoid adding a new field, so doing this with a date check :)
		# TODO: find a better way to do paywalls
		paywall_date = frappe.utils.get_datetime("2021-09-21 00:00:00")
		is_paywalled_bench = is_private_bench and release_group.creation > paywall_date and not is_system_user

		site_server = frappe.db.get_value("Site", site_name, "server") if site_name else None
		on_dedicated_server = is_dedicated_server(site_server) if site_server else None

	else:
		on_dedicated_server = None
		is_paywalled_bench = False

	out = []
	for plan in plans:
		if is_paywalled_bench and plan.price_usd == 10:
			continue
		if not plan.allow_downgrading_from_other_plan and plan.price_usd == 5:
			continue
		if not on_dedicated_server and plan.dedicated_server_plan:
			continue
		if on_dedicated_server and not plan.dedicated_server_plan:
			continue
		out.append(plan)

	return out


def sites_with_recent_activity(sites, limit=3):
	site_activity = frappe.qb.DocType("Site Activity")

	query = (
		frappe.qb.from_(site_activity)
		.select(site_activity.site)
		.where(site_activity.site.isin(sites))
		.where(site_activity.action != "Backup")
		.orderby(site_activity.creation, order=frappe.qb.desc)
		.limit(limit)
		.distinct()
	)

	return query.run(pluck="site")


@frappe.whitelist()
def all(site_filter=None):
	if site_filter is None:
		site_filter = {"status": "", "tag": ""}

	benches_with_updates = tuple(benches_with_available_update())

	sites = get_sites_query(site_filter, benches_with_updates).run(as_dict=True)

	for site in sites:
		site.server_region_info = get_server_region_info(site)
		site_plan_name = frappe.get_value("Site", site.name, "plan")
		site.plan = frappe.get_doc("Site Plan", site_plan_name) if site_plan_name else None
		site.tags = frappe.get_all(
			"Resource Tag",
			{"parent": site.name},
			pluck="tag_name",
		)
		if site.bench in benches_with_updates:
			site.update_available = True

	return sites


def get_sites_query(site_filter, benches_with_updates):
	Site = frappe.qb.DocType("Site")
	ReleaseGroup = frappe.qb.DocType("Release Group")

	from press.press.doctype.team.team import get_child_team_members

	team = get_current_team()
	child_teams = [x.name for x in get_child_team_members(team)]

	sites_query = (
		frappe.qb.from_(Site)
		.select(
			Site.name,
			Site.host_name,
			Site.status,
			Site.creation,
			Site.bench,
			Site.current_cpu_usage,
			Site.current_database_usage,
			Site.current_disk_usage,
			Site.trial_end_date,
			Site.team,
			Site.cluster,
			Site.group,
			ReleaseGroup.title,
			ReleaseGroup.version,
			ReleaseGroup.public,
		)
		.left_join(ReleaseGroup)
		.on(Site.group == ReleaseGroup.name)
		.orderby(Site.creation, order=frappe.qb.desc)
	)
	if child_teams:
		sites_query = sites_query.where(Site.team.isin([team, *child_teams]))
	else:
		sites_query = sites_query.where(Site.team == team)

	if site_filter["status"] == "Active":
		sites_query = sites_query.where(Site.status == "Active")
	elif site_filter["status"] == "Broken":
		sites_query = sites_query.where(Site.status == "Broken")
	elif site_filter["status"] == "Inactive":
		sites_query = sites_query.where(Site.status == "Inactive")
	elif site_filter["status"] == "Trial":
		sites_query = sites_query.where((Site.trial_end_date != "") & (Site.status != "Archived"))
	elif site_filter["status"] == "Update Available":
		sites_query = sites_query.where(Site.bench.isin(benches_with_updates) & (Site.status != "Archived"))
	else:
		sites_query = sites_query.where(Site.status != "Archived")

	if site_filter["tag"]:
		Tag = frappe.qb.DocType("Resource Tag")
		sites_with_tag = frappe.qb.from_(Tag).select(Tag.parent).where(Tag.tag_name == site_filter["tag"])
		sites_query = sites_query.where(Site.name.isin(sites_with_tag))
	return sites_query


@frappe.whitelist()
def site_tags():
	team = get_current_team()
	return frappe.get_all("Press Tag", {"team": team, "doctype_name": "Site"}, pluck="tag")


@frappe.whitelist()
@protected("Site")
def get(name):
	from frappe.utils.data import time_diff

	team = get_current_team()
	try:
		site: "Site" = frappe.get_doc("Site", name)
	except frappe.DoesNotExistError:
		# If name is a custom domain then redirect to the site name
		site_name = frappe.db.get_value("Site Domain", name, "site")
		if site_name:
			frappe.local.response["type"] = "redirect"
			frappe.local.response["location"] = f"/api/method/press.api.site.get?name={site_name}"
			return None
		raise
	rg_info = frappe.db.get_value("Release Group", site.group, ["team", "version", "public"], as_dict=True)
	group_team = rg_info.team
	frappe_version = rg_info.version
	group_name = site.group if group_team == team or is_system_user(frappe.session.user) else None

	server = frappe.db.get_value(
		"Server",
		site.server,
		["name", "ip", "is_standalone", "proxy_server", "team"],
		as_dict=True,
	)
	if server.is_standalone:
		ip = server.ip
	else:
		ip = frappe.db.get_value("Proxy Server", server.proxy_server, "ip")

	site_migration = get_last_doc("Site Migration", {"site": site.name})
	if (
		site_migration
		and site_migration.status not in ["Failure", "Success"]
		and -1 <= time_diff(site_migration.scheduled_time, frappe.utils.now_datetime()).days <= 1
	):
		job = find(site_migration.steps, lambda x: x.status == "Running")
		site_migration = {
			"status": site_migration.status,
			"scheduled_time": site_migration.scheduled_time,
			"job_id": job.step_job if job else None,
		}
	else:
		site_migration = None

	version_upgrade = get_last_doc("Version Upgrade", {"site": site.name})
	if (
		version_upgrade
		and version_upgrade.status not in ["Failure", "Success"]
		and -1 <= time_diff(version_upgrade.scheduled_time, frappe.utils.now_datetime()).days <= 1
	):
		version_upgrade = {
			"status": version_upgrade.status,
			"scheduled_time": version_upgrade.scheduled_time,
			"job_id": frappe.get_value("Site Update", version_upgrade.site_update, "update_job"),
		}
	else:
		version_upgrade = None

	on_dedicated_server = is_dedicated_server(server.name)

	return {
		"name": site.name,
		"host_name": site.host_name,
		"status": site.status,
		"archive_failed": bool(site.archive_failed),
		"trial_end_date": site.trial_end_date,
		"setup_wizard_complete": site.setup_wizard_complete,
		"group": group_name,
		"team": site.team,
		"group_public": rg_info.public,
		"latest_frappe_version": frappe.db.get_value(
			"Frappe Version", {"status": "Stable", "public": True}, order_by="name desc"
		),
		"frappe_version": frappe_version,
		"server": site.server,
		"server_region_info": get_server_region_info(site),
		"can_change_plan": server.team != team or (on_dedicated_server and server.team == team),
		"hide_config": site.hide_config,
		"communication_infos": [
			{"channel": c.channel, "type": c.type, "value": c.value} for c in site.communication_infos
		],
		"ip": ip,
		"site_tags": [{"name": x.tag, "tag": x.tag_name} for x in site.tags],
		"tags": frappe.get_all("Press Tag", {"team": team, "doctype_name": "Site"}, ["name", "tag"]),
		"info": {
			"owner": frappe.db.get_value(
				"User",
				frappe.get_cached_doc("Team", site.team).user,
				["first_name", "last_name", "user_image"],
				as_dict=True,
			),
			"created_on": site.creation,
			"last_deployed": (
				frappe.db.get_all(
					"Site Activity",
					filters={"site": name, "action": "Update"},
					order_by="creation desc",
					limit=1,
					pluck="creation",
				)
				or [None]
			)[0],
			"auto_updates_enabled": not site.skip_auto_updates,
		},
		"pending_for_long": site.pending_for_long,
		"site_migration": site_migration,
		"version_upgrade": version_upgrade,
	}


@frappe.whitelist()
@protected("Site")
def check_for_updates(name):
	site = frappe.get_doc("Site", name)
	out = frappe._dict()
	out.update_available = site.bench in benches_with_available_update(site=name)
	if not out.update_available:
		return out

	bench: "Bench" = frappe.get_doc("Bench", site.bench)
	source = bench.candidate
	destinations = frappe.get_all(
		"Deploy Candidate Difference",
		filters={"source": source},
		limit=1,
		pluck="destination",
	)
	if not destinations:
		out.update_available = False
		return out

	destination = destinations[0]

	destination_candidate: "DeployCandidate" = frappe.get_doc("Deploy Candidate", destination)

	out.installed_apps = site.apps

	current_apps = bench.apps
	next_apps = destination_candidate.apps
	out.apps = get_updates_between_current_and_next_apps(
		current_apps,
		next_apps,
	)
	out.update_available = any([app["update_available"] for app in out.apps])
	return out


@frappe.whitelist()
@protected("Site")
def installed_apps(name):
	site = frappe.get_cached_doc("Site", name)
	return get_installed_apps(site)


def get_installed_apps(site, query_filters: dict | None = None):
	if query_filters is None:
		query_filters = {}

	installed_apps = [app.app for app in site.apps]
	bench = frappe.get_doc("Bench", site.bench)
	installed_bench_apps = [app for app in bench.apps if app.app in installed_apps]

	AppSource = frappe.qb.DocType("App Source")
	MarketplaceApp = frappe.qb.DocType("Marketplace App")

	query = (
		frappe.qb.from_(AppSource)
		.left_join(MarketplaceApp)
		.on(AppSource.app == MarketplaceApp.app)
		.select(
			AppSource.name,
			AppSource.app,
			AppSource.repository,
			AppSource.repository_url,
			AppSource.repository_owner,
			AppSource.branch,
			AppSource.team,
			AppSource.public,
			AppSource.app_title,
			MarketplaceApp.title,
			MarketplaceApp.collect_feedback,
		)
		.where(AppSource.name.isin([d.source for d in installed_bench_apps]))
	)

	if owner := query_filters.get("repository_owner"):
		query = query.where(AppSource.repository_owner == owner)

	if branch := query_filters.get("branch"):
		query = query.where(AppSource.branch == branch)

	sources = query.run(as_dict=True)

	installed_apps = []
	for app in installed_bench_apps:
		app_source = find(sources, lambda x: x.name == app.source)
		if not app_source:
			continue
		app_source.hash = app.hash
		app_source.commit_message = frappe.db.get_value("App Release", {"hash": app_source.hash}, "message")
		app_tags = frappe.db.get_value(
			"App Tag",
			{
				"repository": app_source.repository,
				"repository_owner": app_source.repository_owner,
				"hash": app_source.hash,
			},
			["tag", "timestamp"],
			as_dict=True,
		)
		app_source.update(app_tags if app_tags else {})
		app_source.subscription_available = bool(
			frappe.db.exists(
				"Marketplace App Plan",
				{"price_usd": (">", 0), "app": app.app, "enabled": 1},
			)
		)
		app_source.billing_type = is_prepaid_marketplace_app(app.app)
		if frappe.db.exists(
			"Subscription",
			{
				"site": site.name,
				"document_type": "Marketplace App",
				"document_name": app.app,
				"enabled": 1,
			},
		):
			subscription = frappe.get_value(
				"Subscription",
				{
					"site": site.name,
					"document_type": "Marketplace App",
					"document_name": app.app,
					"enabled": 1,
				},
				["document_name as app", "plan", "name"],
				as_dict=True,
			)
			app_source.subscription = subscription

			app_source.plan_info = frappe.db.get_value(
				"Marketplace App Plan",
				subscription.plan,
				["price_usd", "price_inr", "name", "plan"],
				as_dict=True,
			)

			app_source.plans = get_plans_for_app(app.app)

			app_source.is_free = app_source.plan_info.price_usd <= 0
		else:
			app_source.subscription = {}

		installed_apps.append(app_source)

	return installed_apps


def get_server_region_info(site) -> dict:
	"""Return a Dict with `title` and `image`"""
	return frappe.db.get_value("Cluster", site.cluster, ["title", "image"], as_dict=True)


@frappe.whitelist()
@protected("Site")
def available_apps(name):
	site = frappe.get_doc("Site", name)

	installed_apps = [app.app for app in site.apps]

	bench = frappe.get_doc("Bench", site.bench)
	bench_sources = [app.source for app in bench.apps]

	available_sources = []

	AppSource = frappe.qb.DocType("App Source")
	MarketplaceApp = frappe.qb.DocType("Marketplace App")

	sources = (
		frappe.qb.from_(AppSource)
		.left_join(MarketplaceApp)
		.on(AppSource.app == MarketplaceApp.app)
		.select(
			AppSource.name,
			AppSource.app,
			AppSource.repository_url,
			AppSource.repository_owner,
			AppSource.branch,
			AppSource.team,
			AppSource.public,
			AppSource.app_title,
			MarketplaceApp.title,
		)
		.where(AppSource.name.isin(bench_sources))
		.run(as_dict=True)
	)

	for source in sources:
		frappe_version = frappe.db.get_value("Release Group", bench.group, "version")

		if is_marketplace_app_source(source.name):
			app_plans = get_plans_for_app(source.app, frappe_version)
			source.billing_type = is_prepaid_marketplace_app(source.app)
		else:
			app_plans = []

		if len(app_plans) > 0:
			source.has_plans_available = True
			source.plans = app_plans

		if source.app not in installed_apps:
			available_sources.append(source)

	return sorted(available_sources, key=lambda x: bench_sources.index(x.name))


def is_marketplace_app_source(app_source_name):
	return frappe.db.exists("Marketplace App Version", {"source": app_source_name})


def is_prepaid_marketplace_app(app):
	return (
		frappe.db.get_value("Saas Settings", app, "billing_type")
		if frappe.db.exists("Saas Settings", app)
		else "postpaid"
	)


@mcp_whitelist()
@frappe.whitelist()
@protected("Site")
def current_plan(name):
	"""Site: its plan, and how much of the plan's limits it uses: database size, file storage and CPU time today.

	Sizes are in MiB, as the plan's limits. usage_in_percent gives each as a share of its limit. Use it for
	questions about storage, a full database, or a site near its plan's limits.

	Args:
		name: The site's name, such as "example.frappe.cloud".
	"""
	from press.api.analytics import get_current_cpu_usage

	site = frappe.get_doc("Site", name)
	plan = frappe.get_doc("Site Plan", site.plan) if site.plan else None

	result = get_current_cpu_usage(name)
	total_cpu_usage_hours = flt(result / (3.6 * (10**9)), 5)

	usage = frappe.get_all(
		"Site Usage",
		fields=["database", "public", "private"],
		filters={"site": name},
		order_by="creation desc",
		limit=1,
	)
	if usage:
		usage = usage[0]
		total_database_usage = usage.database
		total_storage_usage = usage.public + usage.private
	else:
		total_database_usage = 0
		total_storage_usage = 0

	# number of hours until cpu usage resets
	now = frappe.utils.now_datetime()
	today_end = now.replace(hour=23, minute=59, second=59)
	hours_left_today = flt(time_diff_in_hours(today_end, now), 2)

	return {
		# The fields the dashboard shows; the rest, such as the groups a plan is kept for, stay out
		"current_plan": {field: plan.get(field) for field in ("name", *plan.dashboard_fields)}
		if plan
		else None,
		"total_cpu_usage_hours": total_cpu_usage_hours,
		"hours_until_reset": hours_left_today,
		"max_database_usage": plan.max_database_usage if plan else None,
		"max_storage_usage": plan.max_storage_usage if plan else None,
		"total_database_usage": total_database_usage,
		"total_storage_usage": total_storage_usage,
		"database_access": plan.database_access if plan else None,
		"monitor_access": (is_system_user(frappe.session.user) or (plan.monitor_access if plan else None)),
		"usage_in_percent": {
			"cpu": site.current_cpu_usage,
			"disk": site.current_disk_usage,
			"database": site.current_database_usage,
		},
	}


@frappe.whitelist()
@protected("Site")
def change_plan(name, plan):
	frappe.get_doc("Site", name).set_plan(plan)


@frappe.whitelist()
@protected("Site")
def change_auto_update(name, auto_update_enabled):
	# Not so good, it should have been "enable_auto_updates"
	# TODO: Make just one checkbox to track auto updates
	return frappe.db.set_value("Site", name, "skip_auto_updates", not auto_update_enabled)


@frappe.whitelist()
@protected("Site")
def deactivate(name):
	frappe.get_doc("Site", name).deactivate()


@frappe.whitelist()
@protected("Site")
def activate(name):
	frappe.get_doc("Site", name).activate()


@frappe.whitelist()
@protected("Site")
def login(name, reason=None):
	return {"sid": frappe.get_doc("Site", name).login(reason), "site": name}


@frappe.whitelist()
@protected("Site")
def update(name, skip_failing_patches=False, skip_backups=False):
	return frappe.get_doc("Site", name).schedule_update(
		skip_failing_patches=skip_failing_patches, skip_backups=skip_backups
	)


@frappe.whitelist()
@protected("Site")
def last_migrate_failed(name):
	return frappe.get_doc("Site", name).last_migrate_failed()


@frappe.whitelist()
@protected("Site")
def backup(name, with_files=False):
	frappe.get_doc("Site", name).backup(with_files)


@frappe.whitelist()
@protected("Site")
def archive(name, force):
	frappe.get_doc("Site", name).archive(force=force)


@frappe.whitelist()
@protected("Site")
def reinstall(name):
	return frappe.get_doc("Site", name).reinstall()


@frappe.whitelist()
@protected("Site")
def migrate(name, skip_failing_patches=False):
	frappe.get_doc("Site", name).migrate(skip_failing_patches=skip_failing_patches)


@frappe.whitelist()
@protected("Site")
def clear_cache(name):
	frappe.get_doc("Site", name).clear_site_cache()


@frappe.whitelist()
@protected("Site")
def restore(name, files, skip_failing_patches=False):
	if not files.get("database") and not files.get("public") and not files.get("private"):
		frappe.throw(
			"At least one file must be provided for restoration. Please provide either of database, public or private file to begin restoration of the site {name}."
		)

	validate_files_belong_to_team(files, frappe.db.get_value("Site", name, "team"))
	frappe.db.set_value(
		"Site",
		name,
		{
			"remote_database_file": files.get("database", ""),
			"remote_public_file": files.get("public", ""),
			"remote_private_file": files.get("private", ""),
			"remote_config_file": files.get("config", ""),
		},
	)
	site: Site = frappe.get_doc("Site", name)
	return site.restore_site(skip_failing_patches=skip_failing_patches)


@frappe.whitelist()
@protected("Site")
def validate_restoration_space_requirements(
	name: str, db_file_size: int, public_file_size: int, private_file_size: int
):
	site: Site = frappe.get_cached_doc("Site", name)
	server: Server = frappe.get_cached_doc("Server", site.server)
	database_server: DatabaseServer = frappe.get_cached_doc("Database Server", server.database_server)

	required_space_on_app_server = site.get_restore_space_required_on_app(
		db_file_size=db_file_size,
		public_file_size=public_file_size,
		private_file_size=private_file_size,
	)
	required_space_on_db_server = site.db_server_restore_space(
		server,
		database_server,
		site.get_restore_space_required_on_db(db_file_size=db_file_size),
		required_space_on_app_server,
	)

	free_space_on_app_server = server.free_space(server.guess_data_disk_mountpoint())
	free_space_on_db_server = database_server.free_space(database_server.guess_data_disk_mountpoint())

	allowed_to_upload = False

	if server.public:
		"""
        If it's a public server, Frappe Cloud will auto extend the disk space
        to accommodate the restoration.
        """
		allowed_to_upload = True
	else:
		if (
			free_space_on_app_server >= required_space_on_app_server
			and free_space_on_db_server >= required_space_on_db_server
		):
			allowed_to_upload = True

	return {
		"allowed_to_upload": allowed_to_upload,
		"free_space_on_app_server": (
			free_space_on_app_server if not server.public else -1
		),  # -1 indicates unlimited space, no need to expose public server space
		"free_space_on_db_server": (free_space_on_db_server if not database_server.public else -1),
		"is_insufficient_space_on_app_server": free_space_on_app_server < required_space_on_app_server,
		"is_insufficient_space_on_db_server": free_space_on_db_server < required_space_on_db_server,
		"required_space_on_app_server": required_space_on_app_server,
		"required_space_on_db_server": required_space_on_db_server,
	}


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=10, seconds=60)
def exists(subdomain, domain):
	from press.press.doctype.site.site import Site

	return Site.exists(subdomain, domain)


@frappe.whitelist()
@protected("Site")
def setup_wizard_complete(name):
	return frappe.get_doc("Site", name).is_setup_wizard_complete()


@frappe.whitelist()
@protected("Site")
def check_dns(name, domain):
	domain = domain.lower().strip(".")
	if d := get_matching_domain(domain):
		frappe.throw(
			f"Cannot add {d} domain as it is a system reserved domain. Please use a different domain for your site."
		)
	return check_dns_cname_a(name, domain)


@frappe.whitelist()
def domain_exists(domain):
	return frappe.db.get_value("Site Domain", domain.lower(), "site")


@frappe.whitelist()
@protected("Site")
def add_domain(name, domain):
	frappe.get_doc("Site", name).add_domain(domain)


@frappe.whitelist()
@protected("Site")
def remove_domain(name, domain):
	frappe.get_doc("Site", name).remove_domain(domain)


@frappe.whitelist()
@protected("Site")
def retry_add_domain(name, domain):
	frappe.get_doc("Site", name).retry_add_domain(domain)


@frappe.whitelist()
@protected("Site")
def set_host_name(name, domain):
	frappe.get_doc("Site", name).set_host_name(domain)


@frappe.whitelist()
@protected("Site")
def set_redirect(name, domain):
	frappe.get_doc("Site", name).set_redirect(domain)


@frappe.whitelist()
@protected("Site")
def unset_redirect(name, domain):
	frappe.get_doc("Site", name).unset_redirect(domain)


@frappe.whitelist()
@protected("Site")
def install_app(name, app, plan=None):
	frappe.get_doc("Site", name).install_app(app, plan)


@frappe.whitelist()
@protected("Site")
def uninstall_app(name, app):
	frappe.get_doc("Site", name).uninstall_app(app)


@frappe.whitelist()
@protected("Site")
def logs(name: str):
	check_action("Site", name, SiteActions.DevTools)
	return frappe.get_doc("Site", name).server_logs


@frappe.whitelist()
@protected("Site")
def log(name: str, log: str):
	check_action("Site", name, SiteActions.DevTools)
	return frappe.get_doc("Site", name).get_server_log(log)


@frappe.whitelist()
@protected("Site")
def site_config(name):
	site = frappe.get_doc("Site", name)
	config = list(filter(lambda x: not x.internal, site.configuration))

	secret_keys = frappe.get_all("Site Config Key", filters={"type": "Password"}, pluck="key")
	for c in config:
		if c.key in secret_keys:
			c.type = "Password"
			c.value = "*******"

	return config


@frappe.whitelist()
@protected("Site")
def update_config(name, config):
	config = frappe.parse_json(config)
	config = [frappe._dict(c) for c in config]

	sanitized_config = []
	for c in config:
		if c.key in get_client_blacklisted_keys():
			continue
		if frappe.db.exists("Site Config Key", c.key):
			c.type = frappe.db.get_value("Site Config Key", c.key, "type")
		if c.type == "Number":
			c.value = flt(c.value)
		elif c.type == "Boolean":
			c.value = bool(sbool(c.value))
		elif c.type == "JSON":
			c.value = parse_json_config_value(c.key, c.value)
		elif c.type == "Password" and c.value == "*******":
			c.value = frappe.get_value("Site Config", {"key": c.key, "parent": name}, "value")
		sanitized_config.append(c)

	site = frappe.get_doc("Site", name)
	site.update_site_config(sanitized_config)
	return site_config(name)


@frappe.whitelist()
def get_trial_plan():
	return frappe.db.get_value("Press Settings", None, "press_trial_plan")


@frappe.whitelist()
def get_upload_link(file, parts=1):
	upload_bucket_details = frappe.db.get_values(
		"Press Settings",
		"Press Settings",
		["remote_uploads_bucket", "region_name", "remote_access_key_id", "remote_link_expiry"],
		as_dict=True,
	)[0]

	bucket_name = upload_bucket_details.remote_uploads_bucket
	expiration = cint(upload_bucket_details.remote_link_expiry) or 3600
	object_name = get_remote_key(file)
	parts = int(parts)

	s3_client = client(
		"s3",
		aws_access_key_id=upload_bucket_details.remote_access_key_id,
		aws_secret_access_key=get_decrypted_password(
			"Press Settings", "Press Settings", "remote_secret_access_key"
		),
		region_name=upload_bucket_details.region_name or "ap-south-1",
	)
	try:
		# The response contains the presigned URL and required fields
		if parts > 1:
			signed_urls = []
			response = s3_client.create_multipart_upload(Bucket=bucket_name, Key=object_name)

			for count in range(parts):
				signed_url = s3_client.generate_presigned_url(
					ClientMethod="upload_part",
					Params={
						"Bucket": bucket_name,
						"Key": object_name,
						"UploadId": response.get("UploadId"),
						"PartNumber": count + 1,
					},
				)
				signed_urls.append(signed_url)

			payload = response
			payload["signed_urls"] = signed_urls
			return payload

		return s3_client.generate_presigned_post(bucket_name, object_name, ExpiresIn=expiration)

	except ClientError as e:
		log_error("Failed to Generate Presigned URL", content=e)


@frappe.whitelist()
def multipart_exit(file, id, action, parts=None):
	bucket_name = frappe.db.get_single_value("Press Settings", "remote_uploads_bucket")
	s3_client = client(
		"s3",
		aws_access_key_id=frappe.db.get_single_value("Press Settings", "remote_access_key_id"),
		aws_secret_access_key=get_decrypted_password(
			"Press Settings",
			"Press Settings",
			"remote_secret_access_key",
			raise_exception=False,
		),
		region_name="ap-south-1",
	)
	if action == "abort":
		response = s3_client.abort_multipart_upload(Bucket=bucket_name, Key=file, UploadId=id)
	elif action == "complete":
		parts = json.loads(parts)
		# After completing for all parts, you will use complete_multipart_upload api which requires that parts list
		response = s3_client.complete_multipart_upload(
			Bucket=bucket_name,
			Key=file,
			UploadId=id,
			MultipartUpload={"Parts": parts},
		)
	return response


@frappe.whitelist()
def uploaded_backup_info(file=None, path=None, type=None, size=None, url=None):
	doc = frappe.get_doc(
		{
			"doctype": "Remote File",
			"file_name": file,
			"file_type": type,
			"file_size": size,
			"file_path": path,
			"url": url,
			"bucket": frappe.db.get_single_value("Press Settings", "remote_uploads_bucket"),
		}
	).insert()
	add_tag("Site Upload", doc.doctype, doc.name)
	return doc.name


@frappe.whitelist()
def get_backup_links(url, email, password):
	try:
		files = get_frappe_backups(url, email, password)
	except (requests.RequestException, ssrf.SSRFError):
		log_error("Backups Retrieval Error - Magic Migration", url=url)
		frappe.throw("Could not fetch backups from the site. Please check the site URL and try again.")
	remote_files = []
	for file_type, file_url in files.items():
		file_name = file_url.split("backups/")[1].split("?sid=")[0]
		remote_files.append(
			{
				"type": file_type,
				"remote_file": uploaded_backup_info(file=file_name, url=file_url, type=file_type),
				"file_name": file_name,
				"url": file_url,
			}
		)

	return remote_files


@frappe.whitelist()
@protected("Site")
def enable_auto_update(name):
	site_doc = frappe.get_doc("Site", name)
	if not site_doc.auto_updates_scheduled:
		site_doc.auto_updates_scheduled = True
		site_doc.save()


@frappe.whitelist()
@protected("Site")
def disable_auto_update(name):
	site_doc = frappe.get_doc("Site", name)
	if site_doc.auto_updates_scheduled:
		site_doc.auto_updates_scheduled = False
		site_doc.save()


@frappe.whitelist()
@protected("Site")
def get_auto_update_info(name):
	return frappe.get_doc("Site", name).get_auto_update_info()


AUTO_UPDATE_SETTINGS = {
	"skip_auto_updates",
	"auto_updates_scheduled",
	"update_trigger_frequency",
	"update_trigger_time",
	"update_on_weekday",
	"update_end_of_month",
	"update_on_day_of_month",
}


@frappe.whitelist()
@protected("Site")
def update_auto_update_info(name, info=None):
	info = info or {}
	if set(info) - AUTO_UPDATE_SETTINGS:
		frappe.throw("Only the auto update settings can be changed here", frappe.PermissionError)

	site_doc = frappe.get_doc("Site", name, for_update=True)
	site_doc.update(info)
	site_doc.save()


@frappe.whitelist()
def get_job_status(job_name):
	return {"status": frappe.db.get_value("Agent Job", job_name, "status")}


@frappe.whitelist()
@protected("Site")
def send_change_team_request(name, team_mail_id, reason):
	frappe.get_doc("Site", name).send_change_team_request(team_mail_id, reason)


@frappe.whitelist(allow_guest=True)
def confirm_site_transfer(key: str):
	return confirm_transfer(key, "Site")


@frappe.whitelist()
@protected("Site")
def add_server_to_release_group(name, group_name, server=None):
	site_server = frappe.db.get_value("Site", name, "server")
	if server and server != site_server:
		validate_own_server(server)
	server = server or site_server

	rg: ReleaseGroup = frappe.get_doc("Release Group", group_name)

	if not frappe.db.exists("Deploy Candidate Build", {"status": "Success", "group": group_name}):
		frappe.throw(
			f"There should be atleast one deploy in the bench {frappe.bold(rg.title)} to do a site migration or a site version upgrade. Please <a href='https://docs.frappe.io/cloud/handbook/how-bench-deploy-works'>create a deploy</a> to proceed further."
		)
	try:
		deploy = rg.add_server(server, deploy=True)
	except PermissionError as e:
		if f"does not have access to this document: Release Group - {group_name}" in str(e):
			frappe.throw(
				f"Bench is owned by a team you (<strong>{frappe.session.user}</strong>) are not a member of. Please contact the team owner or transfer the bench to your team.",
			)
		else:
			frappe.throw(str(e), type(e))  # nosemgrep

	if isinstance(deploy, str):
		return None

	bench = find(deploy.benches, lambda bench: bench.server == server).bench
	return frappe.get_value("Agent Job", {"bench": bench, "job_type": "New Bench"}, "name")


@frappe.whitelist()
def validate_group_for_upgrade(name, group_name):
	server = frappe.db.get_value("Site", name, "server")
	rg = frappe.get_doc("Release Group", group_name)
	if server not in [server.server for server in rg.servers]:
		return False
	return True


@frappe.whitelist()
@protected("Site")
def get_private_groups_for_upgrade(name, version, release_groups=None):
	team = get_current_team()
	version_number = frappe.db.get_value("Frappe Version", version, "number")
	next_version = frappe.db.get_value(
		"Frappe Version",
		{
			"number": version_number + 1,
			"status": ("in", ("Stable", "End of Life")),
			"public": True,
		},
		"name",
	)

	ReleaseGroup = frappe.qb.DocType("Release Group")
	ReleaseGroupServer = frappe.qb.DocType("Release Group Server")

	query = (
		frappe.qb.from_(ReleaseGroup)
		.select(ReleaseGroup.name, ReleaseGroup.title)
		.join(ReleaseGroupServer)
		.on(ReleaseGroupServer.parent == ReleaseGroup.name)
		.where(ReleaseGroup.enabled == 1)
		.where(ReleaseGroup.team == team)
		.where(ReleaseGroup.public == 0)
		.where(ReleaseGroup.version == next_version)
		.distinct()
	)

	if role_guard.is_restricted():
		release_groups = role_guard.permitted_documents("Release Group")
		if not release_groups:
			query = query.where(ValueWrapper(1) == 0)  # Hack!
		else:
			query = query.where(ReleaseGroup.name.isin(release_groups))

	return query.run(as_dict=True)


@frappe.whitelist()
@protected("Site")
def version_upgrade(
	name,
	destination_group,
	scheduled_datetime=None,
	skip_failing_patches=False,
	skip_backups=False,
):
	site = frappe.get_doc("Site", name)
	current_version, shared_site, central_site = frappe.db.get_value(
		"Release Group", site.group, ["version", "public", "central_bench"]
	)
	next_version = f"Version {int(current_version.split(' ')[1]) + 1}"

	if shared_site or central_site:
		ReleaseGroup = frappe.qb.DocType("Release Group")
		ReleaseGroupServer = frappe.qb.DocType("Release Group Server")

		destination_group = (
			frappe.qb.from_(ReleaseGroup)
			.select(ReleaseGroup.name)
			.join(ReleaseGroupServer)
			.on(ReleaseGroupServer.parent == ReleaseGroup.name)
			.where(ReleaseGroup.version == next_version)
			.where(ReleaseGroup.public == shared_site)
			.where(ReleaseGroup.central_bench == central_site)
			.where(ReleaseGroup.enabled == 1)
			.where(ReleaseGroupServer.server == site.server)
			.run(as_dict=True, pluck="name")
		)

		if destination_group:
			destination_group = destination_group[0]
		else:
			frappe.throw(
				f"There are no public benches with the version {frappe.bold(next_version)}. Please try with another public bench or reach out to us at<a href='https://support.frappe.io'> support.frappe.io </a>."
			)  # nosemgrep
	else:
		validate_group_for_new_site(destination_group)

	version_upgrade = frappe.get_doc(
		{
			"doctype": "Version Upgrade",
			"site": name,
			"destination_group": destination_group,
			"scheduled_time": scheduled_datetime,
			"skip_failing_patches": skip_failing_patches,
			"skip_backups": skip_backups,
		}
	).insert()

	if not scheduled_datetime:
		version_upgrade.start()


@frappe.whitelist()
@protected("Site")
def check_existing_upgrade_bench(name, version):
	"""
	Check if an existing next-version bench exists on the same server
	which includes all the apps installed on the site.

	Returns: {
		"exists": bool,
		"bench_name": str or None,
		"release_group": str or None,
	}
	"""
	site_server = frappe.db.get_value("Site", name, "server")
	current_team = get_current_team()
	site_apps = set(frappe.db.get_all("Site App", filters={"parent": name}, pluck="app"))

	version_number = frappe.db.get_value("Frappe Version", version, "number")
	next_version = frappe.db.get_value(
		"Frappe Version",
		{
			"number": version_number + 1,
			"status": ("in", ("Stable", "End of Life")),
			"public": True,
		},
		"name",
	)

	if not next_version:
		return {"exists": False, "bench_name": None, "release_group": None}

	# Find private benches on same server with next version
	Bench = frappe.qb.DocType("Bench")
	ReleaseGroup = frappe.qb.DocType("Release Group")

	benches = (
		frappe.qb.from_(Bench)
		.join(ReleaseGroup)
		.on(Bench.group == ReleaseGroup.name)
		.select(Bench.name, Bench.group, ReleaseGroup.title)
		.where(Bench.status == "Active")
		.where(Bench.server == site_server)
		.where(Bench.team == current_team)
		.where(ReleaseGroup.version == next_version)
	).run(as_dict=True)

	if not benches:
		return {
			"exists": False,
			"bench_name": None,
			"release_group": None,
			"release_group_title": None,
		}

	bench_groups = [bench.group for bench in benches]
	all_bench_apps = frappe.db.get_all(
		"Release Group App",
		filters={"parent": ("in", bench_groups)},
		fields=["parent", "app"],
	)
	bench_apps_map = {}
	for row in all_bench_apps:
		if row.parent not in bench_apps_map:
			bench_apps_map[row.parent] = []
		bench_apps_map[row.parent].append(row.app)

	for bench in benches:
		bench_app_list = bench_apps_map.get(bench.group, [])
		if site_apps.issubset(bench_app_list):
			return {
				"exists": True,
				"bench_name": bench.name,
				"release_group": bench.group,
				"release_group_title": bench.title,
			}

	return {
		"exists": False,
		"bench_name": None,
		"release_group": None,
		"release_group_title": None,
	}


@frappe.whitelist()
@protected("Site")
def check_app_compatibility_for_upgrade(name, version):
	"""
	Check which apps in the current site are compatible with the next Frappe version.
	Returns list of custom apps installed on the site, if any and other custom apps in the release group for selecting a compatible branch.
	"""
	next_version = get_next_version(version)
	site_group = frappe.db.get_value("Site", name, "group")

	site_app_names = frappe.db.get_all("Site App", filters={"parent": name}, pluck="app")
	release_group_apps = frappe.db.get_all(
		"Release Group App",
		filters={"parent": site_group},
		fields=["app", "source"],
	)

	source_names = list({a.source for a in release_group_apps})
	app_sources = frappe.db.get_all(
		"App Source",
		filters={"name": ("in", source_names)},
		fields=[
			"name",
			"app_title",
			"app",
			"public",
			"enabled",
			"repository",
			"repository_url",
			"repository_owner",
			"github_installation_id",
			"branch",
		],
	)
	source_map = {s.app: s for s in app_sources}
	public_apps = []
	public_source_map = {}
	for app in site_app_names:
		source = source_map.get(app)
		if not source or not source.enabled:
			frappe.throw(f"Could not find a valid source for app {app}.")  # nosemgrep
		# Treat frappe-owned apps as public apps requiring compatibility checks
		if source.public or source.repository_owner == "frappe":
			public_apps.append(app)
			public_source_map[app] = source

	incompatible_apps = _check_public_apps_compatibility(
		public_apps,
		public_source_map,
		next_version,
	)
	if incompatible_apps:
		return {
			"incompatible": incompatible_apps,
			"site_custom_apps": [],
			"other_custom_apps_on_rg": [],
			"can_upgrade": False,
		}

	site_custom_apps = []
	other_custom_apps_on_rg = []  # Custom apps in the release group which aren't installed on the site
	for row in release_group_apps:
		source = source_map.get(row.app)
		if not source or source.public or source.repository_owner == "frappe" or not source.enabled:
			continue

		app_data = {
			"app": row.app,
			"source": source.name,
			"title": source.app_title or row.app,
			"repository": source.repository,
			"repository_url": source.repository_url,
			"repository_owner": source.repository_owner,
			"branch": source.branch,
		}

		if row.app in site_app_names:
			site_custom_apps.append(app_data)
		else:
			other_custom_apps_on_rg.append(app_data)

	return {
		"incompatible": [],
		"site_custom_apps": site_custom_apps,
		"other_custom_apps_on_rg": other_custom_apps_on_rg,
		"can_upgrade": True,
	}


@frappe.whitelist()
@protected("Site")
def create_private_bench_for_site_upgrade(
	name,
	version,
	release_group_title,
	custom_app_sources=None,
	scheduled_time=None,
	skip_failing_patches=False,
	skip_backups=False,
):
	"""
	Deploy private release group and schedule version upgrade.
	"""
	from press.press.doctype.release_group.release_group import new_release_group

	next_version = get_next_version(version)
	site_group, site_server = frappe.db.get_value("Site", name, ["group", "server"])
	team = get_current_team()
	custom_app_sources = custom_app_sources or []
	custom_source_map = {c.get("app"): c for c in custom_app_sources}

	current_rg_apps = frappe.db.get_all(
		"Release Group App",
		filters={"parent": site_group},
		fields=["app", "source"],
		order_by="idx",  # the new group builds apps in this order
	)
	current_site_apps = frappe.db.get_all(
		"Site App",
		filters={"parent": name},
		pluck="app",
	)

	if not current_rg_apps:
		frappe.throw(
			"No apps found in current bench group. Please <a class='underline' href='https://docs.frappe.io/cloud/installing-an-app#bench-group'> add apps </a> to the bench group."
		)

	app_names = [a.app for a in current_rg_apps]
	source_names = [a.source for a in current_rg_apps]

	app_sources = frappe.db.get_all(
		"App Source",
		filters={"name": ("in", source_names)},
		fields=[
			"name",
			"repository_owner",
			"app",
			"public",
			"enabled",
			"repository",
			"repository_url",
			"github_installation_id",
		],
	)

	source_map = {s.name: s for s in app_sources}
	_, compatible_apps_map = get_compatible_public_apps_and_sources(
		app_names,
		next_version,
	)

	apps_for_new_group = _get_apps_for_version_upgrade(
		current_site_apps,
		current_rg_apps,
		source_map,
		compatible_apps_map,
		custom_source_map,
		next_version,
		team,
	)
	apps_payload = [{"app": app, "source": source} for app, source in apps_for_new_group]

	# Validate all site apps are covered before creating bench
	new_bench_app_names = {a["app"] for a in apps_payload}
	missing_site_apps = set(current_site_apps) - new_bench_app_names
	if missing_site_apps:
		frappe.throw(
			f"Cannot upgrade site: the following apps are installed on {name} but no compatible source for {next_version} could be resolved — "
			f"{', '.join(sorted(missing_site_apps))}"
		)  # nosemgrep

	try:
		release_group_doc = new_release_group(
			title=release_group_title,
			version=next_version,
			apps=apps_payload,
			team=team,
			server=site_server,
		)
		version_upgrade = frappe.get_doc(
			{
				"doctype": "Version Upgrade",
				"site": name,
				"deploy_private_bench": 1,
				"destination_group": release_group_doc.name,
				"scheduled_time": scheduled_time,
				"skip_failing_patches": skip_failing_patches,
				"skip_backups": skip_backups,
				"status": "Pending",
			}
		)
		version_upgrade.insert()
		return release_group_doc.name
	except Exception as e:
		frappe.throw(f"Failed to create and deploy bench: {e!s}")  # nosemgrep


@frappe.whitelist()
@protected("Site")
def change_server_options(name):
	site = Site("Site", name)
	return {
		"servers": frappe.db.get_all(
			"Server",
			{
				"team": get_current_team(),
				"status": "Active",
				"name": ("!=", site.server),
			},
			["name", "title"],
		),
		"estimated_duration": site.get_estimated_duration_for_server_change(),
	}


@frappe.whitelist()
@protected("Site")
def is_server_added_in_group(name, server):
	site_group = frappe.get_value("Site", name, "group")
	rg = frappe.get_doc("Release Group", site_group)
	if server not in [s.server for s in rg.servers]:
		return False
	return True


@frappe.whitelist()
@protected("Site")
def change_server(name, server, scheduled_datetime=None, skip_failing_patches=False):
	group = frappe.db.get_value("Site", name, "group")
	bench = frappe.db.get_value("Bench", {"group": group, "status": "Active", "server": server}, "name")

	if not bench:
		if frappe.db.exists(
			"Agent Job",
			{
				"job_type": "New Bench",
				"status": ("in", ("Pending", "Running")),
				"server": server,
			},
		):
			frappe.throw(
				f"Please wait for the new deploy to be created in the server {frappe.bold(server)} if you have just added a new server to the bench."
			)
		else:
			frappe.throw(
				f"A deploy does not exist in the server {frappe.bold(server)}. Please schedule a new deploy on your bench and try again."
			)

	site_migration = frappe.get_doc(
		{
			"doctype": "Site Migration",
			"site": name,
			"destination_bench": bench,
			"scheduled_time": scheduled_datetime,
			"skip_failing_patches": skip_failing_patches,
		}
	).insert()

	if not scheduled_datetime:
		site_migration.start()


@frappe.whitelist()
def get_site_config_standard_keys():
	return frappe.get_all(
		"Site Config Key",
		{"internal": 0},
		["name", "key", "title", "description", "type"],
		order_by="title asc",
	)


@frappe.whitelist()
def fetch_sites_data_for_export():
	from press.api.client import get_list

	sites = get_list(
		"Site",
		[
			"name",
			"host_name",
			"plan.plan_title as plan_title",
			"cluster.title as cluster_title",
			"group.title as group_title",
			"group.version as version",
			"creation",
		],
		start=0,
		limit=99999,
	)

	tags = frappe.db.get_all(
		"Resource Tag",
		filters={"parenttype": "Site", "parent": ["in", [site.name for site in sites]]},
		fields=["name", "tag_name", "parent"],
	)

	for site in sites:
		site.tags = [tag.tag_name for tag in tags if tag.parent == site.name]

	return sites


def get_next_version(version):
	version_number = frappe.db.get_value("Frappe Version", version, "number")
	if not version_number:
		frappe.throw(f"Invalid Frappe version: {version}")  # nosemgrep

	next_version = frappe.db.get_value(
		"Frappe Version",
		{
			"number": version_number + 1,
			"status": ("in", ("Stable", "End of Life")),
			"public": True,
		},
		"name",
	)
	if not next_version:
		frappe.throw(f"Next version not found for {version}")  # nosemgrep

	return next_version


def _check_public_apps_compatibility(public_apps, source_map, next_version):
	compatible_set, _ = get_compatible_public_apps_and_sources(
		public_apps,
		next_version,
	)
	incompatible = []

	for app in public_apps:
		if app in compatible_set:
			continue

		source = source_map.get(app)
		incompatible.append(source.app_title if source else app)

	return incompatible


def _get_apps_for_version_upgrade(  # noqa: C901
	site_apps,
	release_group_apps,
	source_map,
	compatible_map,
	custom_source_map,
	next_version,
	team,
):
	apps = []
	frappe_app = None

	for row in release_group_apps:
		app_name = row.app
		source = source_map.get(row.source)
		is_site_app = app_name in site_apps

		if not source or not source.enabled:
			if not is_site_app:
				continue
			frappe.throw(f"Invalid source for {app_name}")

		# Public / Frappe app
		if source.public or source.repository_owner == "frappe":
			compatible_source = compatible_map.get(app_name)

			if not compatible_source:
				if not is_site_app:
					continue
				frappe.throw(
					f"No compatible source for app {app_name} for {next_version}. Please reach out to <a href='https://support.frappe.io'>support.frappe.io</a>"
				)

			app_entry = (app_name, compatible_source)

			if app_name == "frappe":
				frappe_app = app_entry
			else:
				apps.append(app_entry)
			continue

		# Custom app
		custom_source = custom_source_map.get(app_name)
		if not custom_source:
			if not is_site_app:
				continue
			frappe.throw(f"Custom app source not provided for {app_name}")

		custom_source_name = _get_custom_app_upgrade_source(
			app_name=app_name,
			app_source=source,
			custom_source=custom_source,
			next_version=next_version,
			team=team,
		)
		apps.append((app_name, custom_source_name))

	return [frappe_app, *apps]


def _get_custom_app_upgrade_source(
	app_name,
	app_source,
	custom_source,
	next_version,
	team,
):
	from press.press.doctype.marketplace_app.marketplace_app import (
		validate_frappe_version_for_branch,
	)

	branch = custom_source.get("branch")
	repository_url = app_source.repository_url
	github_installation_id = app_source.github_installation_id
	if not branch:
		frappe.throw(f"Branch not provided for {app_name}")  # nosemgrep
	if not repository_url:
		frappe.throw(f"Repository URL not provided for {app_name}")  # nosemgrep

	validate_frappe_version_for_branch(
		app_name=app_name,
		owner=app_source.repository_owner,
		repository=app_source.repository,
		branch=branch,
		version=next_version,
		github_installation_id=github_installation_id,
		ease_versioning_constrains=True,
	)

	existing_source = frappe.db.get_value(
		"App Source",
		{
			"app": app_name,
			"repository_url": repository_url.removesuffix(".git"),
			"branch": branch,
			"team": team,
			"enabled": True,
		},
		"name",
	)
	if existing_source:
		source_doc = frappe.get_doc("App Source", existing_source)
		if next_version not in [v.version for v in source_doc.versions]:
			source_doc.add_version(next_version)
		return source_doc.name

	app_doc = frappe.get_cached_doc("App", app_name)
	custom_source = app_doc.add_source(
		repository_url=repository_url,
		branch=branch,
		frappe_version=next_version,
		team=team,
		github_installation_id=github_installation_id,
	)
	return custom_source.name


def get_compatible_public_apps_and_sources(app_names, next_version):
	if not app_names:
		return set(), {}

	AppSource = frappe.qb.DocType("App Source")
	AppSourceVersion = frappe.qb.DocType("App Source Version")
	rows = (
		frappe.qb.from_(AppSourceVersion)
		.join(AppSource)
		.on(AppSourceVersion.parent == AppSource.name)
		.select(
			AppSource.app,
			AppSource.name.as_("source"),
		)
		.where(AppSourceVersion.version == next_version)
		.where(AppSource.app.isin(app_names))
		.where(AppSource.public == 1)
		.where(AppSource.enabled == 1)
	).run(as_dict=True)

	compatible_apps = set()
	compatible_sources = {}
	for r in rows:
		compatible_apps.add(r.app)
		compatible_sources[r.app] = r.source

	return compatible_apps, compatible_sources
