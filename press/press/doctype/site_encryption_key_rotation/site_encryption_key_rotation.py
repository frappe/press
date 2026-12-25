# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

from typing import TYPE_CHECKING

import frappe
from frappe.model.document import Document

from press.agent import Agent

if TYPE_CHECKING:
	from press.press.doctype.agent_job.agent_job import AgentJob
	from press.press.doctype.site.site import Site

ROTATE_ENCRYPTION_KEY_JOB_TYPE = "Rotate Encryption Key"
CHECKLIST_DAYS = 30
FINISHED_JOB_STATUSES = ("Success", "Failure", "Delivery Failure")


class SiteEncryptionKeyRotation(Document):
	"""One rotation of a site's encryption key. It keeps the old keys, because old backups need them."""

	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		agent_job: DF.Link | None
		old_backup_encryption_key: DF.Password | None
		old_encryption_key: DF.Password | None
		site: DF.Data
		status: DF.Literal["Running", "Success", "Failure"]
	# end: auto-generated types

	def before_insert(self):
		self.validate_no_running_job()
		self.save_old_keys()

	def after_insert(self):
		job = Agent(self.site_doc.server).rotate_encryption_key(self.site_doc)
		self.db_set("agent_job", job.name)

	@property
	def site_doc(self) -> Site:
		return frappe.get_doc("Site", self.site)

	def validate_no_running_job(self):
		"""A backup taken halfway would have the wrong key, and a queued config update has the old one."""
		job_type = frappe.db.get_value(
			"Agent Job",
			{
				"site": self.site,
				"status": ("not in", FINISHED_JOB_STATUSES),
				# It only reads the table structure, so it can run during a rotation
				"job_type": ("!=", "Fetch Database Table Schema"),
			},
			"job_type",
		)
		if job_type:
			frappe.throw(
				f"The job <b>{job_type}</b> is still running on this site. Please try again after it finishes."
			)

	def save_old_keys(self):
		config = self.fetch_server_config()
		if config.get("db_type", "mariadb") != "mariadb":
			frappe.throw("The encryption key can only be changed on sites that use MariaDB.")
		if not config.get("encryption_key"):
			frappe.throw(
				"This site has no encryption key yet, so there is nothing to change. "
				"The site creates one when you first save a password in it."
			)
		self.old_encryption_key = config["encryption_key"]
		self.old_backup_encryption_key = config.get("backup_encryption_key")

	def fetch_server_config(self) -> dict:
		info = self.site_doc.fetch_info(database_only=True)
		if not info:
			frappe.throw("Couldn't read the site's config from its server. Please try again.")
		return info["config"]

	def finish(self, job: AgentJob):
		self.db_set("status", "Success" if job.status == "Success" else "Failure")
		site = self.site_doc
		if job.status != "Success":
			# Login secrets are reset before the job is sent, and stay in use until the cache is cleared
			Agent(site.server).clear_site_cache(site)
		# A failed job can still have changed the key. A job without an ID never reached the server.
		if job.job_id:
			config = self.fetch_server_config()
			site.set_encryption_keys(config, save=False)
			if site.status_before_update == "Active" and config.get("maintenance_mode"):
				# The agent keeps a site down when its key may not match its database
				site.status_before_update = "Broken"
		self.release_site(site)

	def release_site(self, site: Site):
		if site.status in ("Pending", "Updating"):
			site.reset_previous_status()
			return
		site.status_before_update = None
		site.save()
		if site.status == "Suspended":
			# The job turned maintenance mode off when it ended
			site.update_site_config({"maintenance_mode": 1})


def rename_site(old: str, new: str):
	"""Reads first: Frappe's own update of a Link field locks other sites' rotations until the rename ends."""
	for name in frappe.get_all("Site Encryption Key Rotation", {"site": old}, pluck="name"):
		frappe.db.set_value("Site Encryption Key Rotation", name, "site", new, update_modified=False)


def has_running_rotation(site: str) -> bool:
	return bool(frappe.db.exists("Site Encryption Key Rotation", {"site": site, "status": "Running"}))


def delete_old_checklists():
	"""The names of saved secrets help an attacker too, so don't keep them longer than needed."""
	filters = {
		"attached_to_doctype": "Site Encryption Key Rotation",
		"creation": ("<", frappe.utils.add_days(None, -CHECKLIST_DAYS)),
	}
	for file in frappe.get_all("File", filters, pluck="name"):
		frappe.delete_doc("File", file, ignore_permissions=True)


def validate_retry(job: AgentJob):
	"""Refuse to send a job again if that would put an old encryption key back on the site."""
	if job.job_type == ROTATE_ENCRYPTION_KEY_JOB_TYPE and job.status in FINISHED_JOB_STATUSES:
		frappe.throw("This job can't be retried. Change the key again from the site's actions instead.")
	if job.job_type != "Update Site Configuration" or '"encryption_key"' not in (job.request_data or ""):
		return
	# A failed rotation counts too, because it can fail after the key has changed
	if frappe.db.exists("Site Encryption Key Rotation", {"site": job.site, "creation": (">", job.creation)}):
		frappe.throw(
			"The site's encryption key was changed after this job. Save the site config again instead."
		)


def process_rotate_encryption_key_job_update(job: AgentJob):
	from press.press.doctype.site.site import create_site_status_update_webhook_event

	name = frappe.db.exists("Site Encryption Key Rotation", {"agent_job": job.name, "status": "Running"})
	if not name:
		return
	if job.status in FINISHED_JOB_STATUSES:
		SiteEncryptionKeyRotation("Site Encryption Key Rotation", name).finish(job)
	elif (
		job.site and job.status == "Running" and frappe.db.get_value("Site", job.site, "status") == "Pending"
	):
		frappe.db.set_value("Site", job.site, "status", "Updating")
		create_site_status_update_webhook_event(job.site)
