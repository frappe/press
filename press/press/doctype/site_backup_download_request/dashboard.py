# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""What the site's Backups tab reads and does with download requests."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.query_builder.functions import Count
from frappe.utils import add_to_date, now_datetime

from press.press.doctype.site_backup_download_request.site_backup_download_request import (
	ACTIVE_STATUSES,
	ARCHIVES,
)

# The dialog of past requests shows at most this many
HISTORY_LIMIT = 50


def get_requests(site: str, history: bool = False) -> dict:
	"""The request to show on the tab, or every past one for the dialog, with the total."""
	Request = frappe.qb.DocType("Site Backup Download Request")
	Backup = frappe.qb.DocType("Site Backup")
	# The database and config download straight away, while their files are still in the bucket
	Database = frappe.qb.DocType("Remote File").as_("database_file")
	Config = frappe.qb.DocType("Remote File").as_("config_file")
	query = (
		frappe.qb.from_(Request)
		.join(Backup)
		.on(Backup.name == Request.site_backup)
		.left_join(Database)
		.on(Database.name == Backup.remote_database_file)
		.left_join(Config)
		.on(Config.name == Backup.remote_config_file)
		.select(
			Request.name,
			Request.site_backup,
			Request.status,
			Request.creation,
			Request.ready_on,
			Request.expires_on,
			Request.public_file_size,
			Request.private_file_size,
			Request.public_file_path.isnotnull().as_("has_public"),
			Request.private_file_path.isnotnull().as_("has_private"),
			Backup.creation.as_("backup_on"),
			Backup.database_size,
			Backup.config_file_size,
			(Database.status == "Available").as_("has_database"),
			(Config.status == "Available").as_("has_config"),
		)
		.where(Request.site == site)
		.orderby(Request.creation, order=frappe.qb.desc)
	)
	if history:
		query = query.limit(HISTORY_LIMIT)
	else:
		# The tab shows one request: the newest that is still useful to look at
		recent_failure = (Request.status == "Failed") & (
			Request.modified >= add_to_date(now_datetime(), days=-1)
		)
		query = query.where(Request.status.isin(ACTIVE_STATUSES) | recent_failure).limit(1)

	total = frappe.qb.from_(Request).select(Count(Request.name)).where(Request.site == site).run()[0][0]
	return {"requests": query.run(as_dict=True), "total": total}


def create_request(site: str, backup: str) -> str:
	"""A new request, or the one already open for the same backup."""
	existing = frappe.db.get_value(
		"Site Backup Download Request",
		{"site": site, "site_backup": backup, "status": ("in", ACTIVE_STATUSES)},
	)
	if existing:
		return existing
	request = frappe.get_doc({"doctype": "Site Backup Download Request", "site": site, "site_backup": backup})
	return request.insert(ignore_permissions=True).name


def get_download_link(site: str, request: str, archive: str) -> str:
	if archive not in ARCHIVES:
		frappe.throw(_("Invalid file type"))
	name = frappe.db.get_value("Site Backup Download Request", {"name": request, "site": site})
	if not name:
		frappe.throw(_("Download request {0} not found").format(request), frappe.DoesNotExistError)
	return frappe.get_doc("Site Backup Download Request", name).get_download_link(archive)
