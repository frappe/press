# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import frappe
from frappe import _
from frappe.utils import cint

from press.agent import Agent

if TYPE_CHECKING:
	from press.press.doctype.agent_job.agent_job import AgentJob
	from press.press.doctype.site.site import Site

# Same list as PRUNABLE_DOCTYPES in the agent's log_pruner.py, which refuses any other DocType
PRUNABLE_LOG_DOCTYPES = (
	"Version",
	"Deleted Document",
	"Error Log",
	"Activity Log",
	"Access Log",
	"View Log",
	"Route History",
	"Scheduled Job Log",
	"Notification Log",
	"Email Queue",
	"Integration Request",
	"Webhook Request Log",
	"Unhandled Email",
	"API Request Log",
	"Submission Queue",
)

PRUNE_LOGS_JOB_TYPE = "Prune Logs"
MAX_OLDER_THAN_DAYS = 3650
STATS_CACHE_SECONDS = 60 * 60

# A site suspended for going over its database limit must be able to prune its way back
PRUNABLE_SITE_STATUSES = ("Active", "Inactive", "Suspended", "Broken")


def stats_cache_key(site_name: str) -> str:
	return f"prunable_logs:{site_name}"


def get_prunable_logs(site: Site, reload: bool = False) -> dict:
	doctypes = _fetch_stats(site, reload)
	return {
		"doctypes": sorted(doctypes, key=lambda d: d["size"], reverse=True),
		"total_size": sum(d["size"] for d in doctypes),
		"running_job": running_prune_job(site.name),
	}


def _fetch_stats(site: Site, reload: bool) -> list[dict]:
	if site.status not in PRUNABLE_SITE_STATUSES:
		return []

	key = stats_cache_key(site.name)
	if not reload and (cached := frappe.cache.get_value(key)):
		return json.loads(cached)

	try:
		doctypes = Agent(site.server).fetch_prunable_logs(site)
	except Exception:
		# Sizes are only a hint, so a slow or old agent must not break the page
		return []

	frappe.cache.set_value(key, json.dumps(doctypes), expires_in_sec=STATS_CACHE_SECONDS)
	return doctypes


def running_prune_job(site_name: str) -> str | None:
	return frappe.db.exists(
		"Agent Job",
		{
			"site": site_name,
			"job_type": PRUNE_LOGS_JOB_TYPE,
			"status": ("in", ("Undelivered", "Pending", "Running")),
		},
	)


def prune_logs(site: Site, doctypes: list[str], older_than_days: int) -> str:
	doctypes = validate_prune_request(doctypes, older_than_days)
	if running_prune_job(site.name):
		frappe.throw(_("Logs are already being pruned on this site. Wait for that job to finish."))

	job = Agent(site.server).prune_logs(site, doctypes, cint(older_than_days))
	return job.name


def validate_prune_request(doctypes: list[str], older_than_days: int) -> list[str]:
	if isinstance(doctypes, str):
		doctypes = json.loads(doctypes)
	if not doctypes:
		frappe.throw(_("Select at least one log to prune."))
	if unknown := set(doctypes) - set(PRUNABLE_LOG_DOCTYPES):
		frappe.throw(_("These DocTypes cannot be pruned: {0}").format(", ".join(sorted(unknown))))

	days = cint(older_than_days)
	if str(older_than_days).strip() != str(days) or not 1 <= days <= MAX_OLDER_THAN_DAYS:
		frappe.throw(
			_("Older than must be a whole number of days from 1 to {0}.").format(MAX_OLDER_THAN_DAYS)
		)
	return list(dict.fromkeys(doctypes))


def process_prune_logs_job_update(job: AgentJob):
	if job.status not in ("Success", "Failure") or not job.site:
		return

	frappe.cache.delete_value(stats_cache_key(job.site))
	if job.status == "Success":
		_refresh_database_usage(job.site)


def _refresh_database_usage(site_name: str):
	# Refresh now, not through Site.refresh_database_usage, which skips a refresh made in the last 15 minutes
	site: Site = frappe.get_doc("Site", site_name)
	try:
		if frappe.db.get_value("Database Server", site.database_server_name, "enable_schema_size_parser"):
			site.database_server_agent.refresh_database_schema_size(site)
		else:
			site.sync_info(database_only=True)
	except Exception:
		frappe.log_error("Failed to refresh database usage after pruning logs", reference_doctype="Site")
