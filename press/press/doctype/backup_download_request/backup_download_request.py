# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_to_date, get_url, now_datetime, time_diff_in_seconds

from press.access.utils import is_outside_employee, refuse_backup_download
from press.agent import Agent
from press.press.doctype.backup_bucket.backup_bucket import get_bucket_client
from press.press.doctype.site_activity.site_activity import log_site_activity
from press.utils import log_error

if TYPE_CHECKING:
	from press.press.doctype.agent_job.agent_job import AgentJob

# A ready archive is kept this long, then expire_requests deletes it
ARCHIVE_LIFETIME_DAYS = 3
# The orphan sweep in remote_file.py skips this prefix
DOWNLOADS_PREFIX = "downloads"
FILE_TYPES = {"Public": "public", "Private": "private"}
ACTIVE_STATUSES = ("Pending", "Preparing", "Ready")
REALTIME_EVENT = "backup_download_request_update"
DASHBOARD_FIELDS = (
	"name",
	"site_backup",
	"file_type",
	"status",
	"file_size",
	"creation",
	"ready_on",
	"expires_on",
)


class BackupDownloadRequest(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		agent_job: DF.Link | None
		bucket: DF.Data | None
		error: DF.SmallText | None
		expires_on: DF.Datetime | None
		file_path: DF.SmallText | None
		file_size: DF.Data | None
		file_type: DF.Literal["Public", "Private"]
		ready_on: DF.Datetime | None
		requested_by: DF.Link | None
		server: DF.Link | None
		site: DF.Link
		site_backup: DF.Link
		status: DF.Literal["Pending", "Preparing", "Ready", "Failed", "Expired"]
		team: DF.Link | None
	# end: auto-generated types

	def before_insert(self):
		self.requested_by = frappe.session.user
		self.team, self.server = frappe.db.get_value("Site", self.site, ["team", "server"])

	def validate(self):
		if self.is_new():
			self.validate_backup()

	def validate_backup(self):
		backup = frappe.db.get_value(
			"Site Backup", self.site_backup, ["site", "status", self.manifest_field], as_dict=True
		)
		if not backup or backup.site != self.site:
			frappe.throw(_("Backup {0} is not a backup of {1}").format(self.site_backup, self.site))
		if backup.status != "Success" or not backup[self.manifest_field]:
			frappe.throw(_("This backup has no {0} files to prepare").format(self.file_type.lower()))

	def after_insert(self):
		self.start()

	@property
	def manifest_field(self) -> str:
		return f"remote_{FILE_TYPES[self.file_type]}_manifest"

	def start(self):
		"""Hand the request to the site's server. A server builds one archive at a time."""
		if self.status != "Pending" or self.server_is_busy():
			return

		manifest = frappe.db.get_value(
			"Remote File",
			frappe.db.get_value("Site Backup", self.site_backup, self.manifest_field),
			["bucket", "file_path"],
			as_dict=True,
		)
		self.bucket = manifest.bucket
		self.file_path = f"{DOWNLOADS_PREFIX}/{self.site}/{self.name}-{FILE_TYPES[self.file_type]}-files.tar"
		self.agent_job = Agent(self.server).prepare_backup_download(self, manifest.file_path).name
		self.status = "Preparing"
		self.save(ignore_permissions=True)

	def server_is_busy(self) -> bool:
		return bool(
			frappe.db.exists(
				"Backup Download Request",
				{"server": self.server, "status": "Preparing", "name": ("!=", self.name)},
			)
		)

	def process_job_update(self, job: AgentJob):
		if self.status != "Preparing" or job.name != self.agent_job:
			return
		if job.status == "Success":
			self.mark_ready(json.loads(job.data or "{}"))
		elif job.status in ("Failure", "Delivery Failure"):
			self.mark_failed(job.traceback or job.status)
		else:
			return
		start_next_request(self.server)

	def mark_ready(self, result: dict):
		self.status = "Ready"
		self.file_size = str(result.get("size") or 0)
		self.ready_on = now_datetime()
		self.expires_on = add_to_date(self.ready_on, days=ARCHIVE_LIFETIME_DAYS)
		self.save(ignore_permissions=True)
		self.send_ready_email()

	def mark_failed(self, error: str):
		self.status = "Failed"
		# For staff: the dashboard only says that it failed
		self.error = error[-2000:]
		self.save(ignore_permissions=True)

	def send_ready_email(self):
		if not self.requested_by or self.requested_by == "Administrator":
			return
		frappe.sendmail(
			subject=f"Your {self.file_type.lower()} files download for {self.site} is ready",
			recipients=[self.requested_by],
			template="backup_download_ready",
			args={
				"site": self.site,
				"file_type": self.file_type.lower(),
				"expires_on": frappe.utils.format_datetime(self.expires_on, "d MMM yyyy, h:mm a"),
				"link": get_url(f"/dashboard/sites/{self.site}/backups"),
			},
		)

	def on_update(self):
		frappe.publish_realtime(
			event=REALTIME_EVENT,
			doctype="Site",
			docname=self.site,
			message={"site": self.site, "name": self.name, "status": self.status},
		)

	def get_download_link(self) -> str:
		if is_outside_employee(self.team):
			refuse_backup_download()
		if self.status != "Ready" or now_datetime() >= self.expires_on:
			frappe.throw(_("This download is not ready or has expired"))

		log_site_activity(site=self.site, action="Access Offsite Backups")
		frappe.db.commit()
		# A link must not outlive the archive it points to
		seconds_left = int(time_diff_in_seconds(self.expires_on, now_datetime()))
		link_expiry = frappe.db.get_single_value("Press Settings", "remote_link_expiry") or 3600
		return get_bucket_client(self.bucket).generate_presigned_url(
			"get_object",
			Params={"Bucket": self.bucket, "Key": self.file_path},
			ExpiresIn=min(int(link_expiry), seconds_left),
		)

	def expire(self):
		self.status = "Expired"
		self.save(ignore_permissions=True)
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"delete_archive",
			queue="default",
			enqueue_after_commit=True,
		)

	def delete_archive(self):
		if not (self.bucket and self.file_path):
			return
		try:
			get_bucket_client(self.bucket).delete_object(Bucket=self.bucket, Key=self.file_path)
		except Exception:
			log_error("Backup Download Archive Delete Error", doc=self)


def process_prepare_backup_download_job_update(job: AgentJob):
	if job.reference_doctype != "Backup Download Request" or not job.reference_name:
		return
	request: BackupDownloadRequest = frappe.get_doc(
		"Backup Download Request", job.reference_name, for_update=True
	)
	request.process_job_update(job)


def start_next_request(server: str):
	pending = frappe.get_all(
		"Backup Download Request",
		{"server": server, "status": "Pending"},
		pluck="name",
		order_by="creation asc",
		limit=1,
	)
	if pending:
		frappe.get_doc("Backup Download Request", pending[0]).start()


def start_pending_requests():
	"""Pick up requests whose server was busy when they came in."""
	servers = frappe.get_all("Backup Download Request", {"status": "Pending"}, pluck="server", distinct=True)
	for server in servers:
		try:
			start_next_request(server)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			log_error("Backup Download Request Start Error", server=server)


def expire_requests():
	"""Mark ready archives past their expiry as Expired, and delete them in the background."""
	names = frappe.get_all(
		"Backup Download Request",
		{"status": "Ready", "expires_on": ("<=", now_datetime())},
		pluck="name",
	)
	for name in names:
		try:
			frappe.get_doc("Backup Download Request", name).expire()
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			log_error("Backup Download Request Expiry Error", request=name)


def get_requests_for_dashboard(site: str) -> list[dict]:
	"""Active requests, and the ones that failed in the last day, newest first."""
	Request = frappe.qb.DocType("Backup Download Request")
	Backup = frappe.qb.DocType("Site Backup")
	recent = Request.status.isin(ACTIVE_STATUSES) | (
		(Request.status == "Failed") & (Request.modified >= add_to_date(now_datetime(), days=-1))
	)
	return (
		frappe.qb.from_(Request)
		.join(Backup)
		.on(Backup.name == Request.site_backup)
		.select(*[Request[field] for field in DASHBOARD_FIELDS], Backup.creation.as_("backup_on"))
		.where((Request.site == site) & recent)
		.orderby(Request.creation, order=frappe.qb.desc)
		.limit(20)
		.run(as_dict=True)
	)


def create_request(site: str, backup: str, file_type: str) -> str:
	"""A new request, or the active one already open for the same backup and files."""
	if file_type not in FILE_TYPES:
		frappe.throw(_("Invalid file type"))
	existing = frappe.db.get_value(
		"Backup Download Request",
		{"site": site, "site_backup": backup, "file_type": file_type, "status": ("in", ACTIVE_STATUSES)},
	)
	if existing:
		return existing
	request = frappe.get_doc(
		{"doctype": "Backup Download Request", "site": site, "site_backup": backup, "file_type": file_type}
	)
	return request.insert(ignore_permissions=True).name


def get_download_link(site: str, request: str) -> str:
	name = frappe.db.get_value("Backup Download Request", {"name": request, "site": site})
	if not name:
		frappe.throw(_("Download request {0} not found").format(request), frappe.DoesNotExistError)
	return frappe.get_doc("Backup Download Request", name).get_download_link()
