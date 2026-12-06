# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Delete Agent Jobs that nobody reads any more, so that the Agent Job tables stop growing.

These jobs replace three Server Scripts on frappe.cloud. Frappe 16 does not give
frappe.db.delete to Server Scripts, so the scripts cannot run there.
"""

from __future__ import annotations

import frappe
from frappe.utils import add_to_date, now_datetime

CLEANUP_UNUSED_FILES_DAYS = 5
CLEANUP_UNUSED_FILES_BATCH = 5000
ARCHIVED_BENCH_MONTHS = 3
ARCHIVED_BENCH_BATCH = 10000
ARCHIVED_SITE_MONTHS = 3
ARCHIVED_SITE_UPDATE_BATCH = 4000


def delete_old_cleanup_unused_files_jobs():
	"""Every server runs Cleanup Unused Files often. Its jobs are of no use after a few days."""
	cutoff = add_to_date(now_datetime(), days=-CLEANUP_UNUSED_FILES_DAYS)
	jobs = frappe.get_all(
		"Agent Job",
		{"job_type": "Cleanup Unused Files", "creation": ("<", cutoff)},
		pluck="name",
		limit=CLEANUP_UNUSED_FILES_BATCH,
	)
	delete_agent_jobs(jobs)
	frappe.db.commit()


def delete_agent_jobs_for_archived_benches():
	"""Delete the bench jobs of benches archived some months ago. Site jobs have their own cleanup."""
	cutoff = add_to_date(now_datetime(), months=-ARCHIVED_BENCH_MONTHS)
	Bench = frappe.qb.DocType("Bench")
	AgentJob = frappe.qb.DocType("Agent Job")
	jobs = (
		frappe.qb.from_(AgentJob)
		.join(Bench)
		.on(Bench.name == AgentJob.bench)
		.select(AgentJob.name)
		.where(Bench.status == "Archived")
		.where(Bench.modified < cutoff)
		.where(AgentJob.site.isnull())
		.limit(ARCHIVED_BENCH_BATCH)
	).run(pluck=True)
	delete_agent_jobs(jobs)
	frappe.db.commit()


def delete_site_updates_for_archived_sites():
	"""Delete the Site Updates of sites archived some months ago, with their update and recover jobs."""
	cutoff = add_to_date(now_datetime(), months=-ARCHIVED_SITE_MONTHS)
	Site = frappe.qb.DocType("Site")
	SiteUpdate = frappe.qb.DocType("Site Update")
	updates = (
		frappe.qb.from_(SiteUpdate)
		.join(Site)
		.on(Site.name == SiteUpdate.site)
		.select(SiteUpdate.name, SiteUpdate.update_job, SiteUpdate.recover_job)
		.where(Site.status == "Archived")
		.where(Site.modified < cutoff)
		.limit(ARCHIVED_SITE_UPDATE_BATCH)
	).run(as_dict=True)
	if not updates:
		return

	jobs = [job for update in updates for job in (update.update_job, update.recover_job) if job]
	frappe.db.delete("Site Update", {"name": ("in", [update.name for update in updates])})
	delete_agent_jobs(jobs)
	frappe.db.commit()


def delete_agent_jobs(jobs: list[str]):
	if not jobs:
		return
	frappe.db.delete("Agent Job Step", {"agent_job": ("in", jobs)})
	frappe.db.delete("Agent Job", {"name": ("in", jobs)})
