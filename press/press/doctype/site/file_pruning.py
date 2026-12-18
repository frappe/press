# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import frappe
from frappe import _
from frappe.utils import add_days, cint, now_datetime

from press.agent import Agent
from press.press.doctype.site.log_pruning import MAX_OLDER_THAN_DAYS

if TYPE_CHECKING:
	from press.press.doctype.agent_job.agent_job import AgentJob
	from press.press.doctype.site.site import Site

PUBLIC_FILES = "Public Files"
PRIVATE_FILES = "Private Files"
BACKUPS = "Backups"

# Same list as PRUNABLE_FILE_TYPES in the agent's file_pruner.py, which refuses any other kind
PRUNABLE_FILE_TYPES = (PUBLIC_FILES, PRIVATE_FILES, BACKUPS)

# Site Usage field that holds the size of each kind, in MiB
USAGE_FIELDS = {PUBLIC_FILES: "public", PRIVATE_FILES: "private", BACKUPS: "backups"}

PRUNE_FILES_JOB_TYPE = "Prune Files"


def get_prunable_files(site: Site) -> dict:
	# Sizes come from the last Site Usage, so the dialog does not wait for the agent to walk the disk
	usage = site.get_disk_usages()
	file_types = [
		{"file_type": file_type, "size": cint(usage.get(field)) * 1024 * 1024}
		for file_type, field in USAGE_FIELDS.items()
	]
	return {
		"file_types": file_types,
		"total_size": sum(d["size"] for d in file_types),
		"measured_on": usage.get("creation"),
		"running_job": running_prune_job(site.name),
	}


def running_prune_job(site_name: str) -> str | None:
	return frappe.db.exists(
		"Agent Job",
		{
			"site": site_name,
			"job_type": PRUNE_FILES_JOB_TYPE,
			"status": ("in", ("Undelivered", "Pending", "Running")),
		},
	)


def prune_files(site: Site, file_types: list[str], older_than_days: int) -> str:
	file_types = validate_prune_request(file_types, older_than_days)
	if running_prune_job(site.name):
		frappe.throw(_("Files are already being pruned on this site. Wait for that job to finish."))

	job = Agent(site.server).prune_files(site, file_types, cint(older_than_days))
	return job.name


def validate_prune_request(file_types: list[str], older_than_days: int) -> list[str]:
	if isinstance(file_types, str):
		file_types = json.loads(file_types)
	if not file_types:
		frappe.throw(_("Select at least one kind of file to prune."))
	if unknown := set(file_types) - set(PRUNABLE_FILE_TYPES):
		frappe.throw(_("These files cannot be pruned: {0}").format(", ".join(sorted(unknown))))

	days = cint(older_than_days)
	if str(older_than_days).strip() != str(days) or not 1 <= days <= MAX_OLDER_THAN_DAYS:
		frappe.throw(
			_("Older than must be a whole number of days from 1 to {0}.").format(MAX_OLDER_THAN_DAYS)
		)
	return list(dict.fromkeys(file_types))


def process_prune_files_job_update(job: AgentJob):
	if job.status != "Success" or not job.site:
		return

	request = json.loads(job.request_data or "{}")
	if BACKUPS in (request.get("file_types") or []):
		_expire_onsite_backups(job.site, cint(request.get("older_than_days")))
	_refresh_disk_usage(job.site)


def _expire_onsite_backups(site_name: str, older_than_days: int):
	"""Mark the onsite backups that the job deleted as unavailable, so nobody tries to restore them."""
	if older_than_days < 1:
		return
	frappe.db.set_value(
		"Site Backup",
		{
			"site": site_name,
			"offsite": False,
			"physical": False,
			"files_availability": "Available",
			"creation": ("<", add_days(now_datetime(), -older_than_days)),
		},
		"files_availability",
		"Unavailable",
	)


def _refresh_disk_usage(site_name: str):
	from press.press.doctype.site.site import Site

	site = Site("Site", site_name)
	# Log a failed refresh, so it does not roll back the backups marked unavailable above
	try:
		site.sync_info()
	except Exception:
		frappe.log_error("Failed to refresh disk usage after pruning files", reference_doctype="Site")
