# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import json
from typing import TYPE_CHECKING, cast

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_to_date, get_url, now_datetime, time_diff_in_seconds

from press.access.utils import is_outside_employee, refuse_backup_download
from press.agent import Agent
from press.press.doctype.backup_bucket.backup_bucket import get_read_client, get_read_location
from press.press.doctype.site_activity.site_activity import log_site_activity
from press.utils import log_error

if TYPE_CHECKING:
	from press.press.doctype.agent_job.agent_job import AgentJob

# A ready archive is kept this long, then expire_requests deletes it
ARCHIVE_LIFETIME_DAYS = 3
# The orphan sweep in remote_file.py skips this prefix
DOWNLOADS_PREFIX = "downloads"
# The agent names manifests "<backup>-files.manifest.jsonl.gz" and puts them in the backup's
# public and private file fields, so a backup in the shared store is plain to see
MANIFEST_SUFFIX = ".manifest.jsonl.gz"
ARCHIVES = ("public", "private")
ACTIVE_STATUSES = ("Pending", "Preparing", "Ready")
REALTIME_EVENT = "site_backup_download_request_update"


class SiteBackupDownloadRequest(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		agent_job: DF.Link | None
		bucket: DF.Data | None
		error: DF.SmallText | None
		expires_on: DF.Datetime | None
		private_file_path: DF.SmallText | None
		private_file_size: DF.Data | None
		public_file_path: DF.SmallText | None
		public_file_size: DF.Data | None
		ready_on: DF.Datetime | None
		requested_by: DF.Link | None
		server: DF.Link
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
			self.validate_enabled()
			self.validate_backup()

	def validate_enabled(self):
		if not frappe.db.get_value("Server", self.server, "enable_backup_download_requests"):
			frappe.throw(_("Backup downloads can't be prepared for sites on this server yet"))

	def validate_backup(self):
		backup = frappe.db.get_value("Site Backup", self.site_backup, ["site", "status"], as_dict=True)
		if not backup or backup.site != self.site:
			frappe.throw(_("Backup {0} is not a backup of {1}").format(self.site_backup, self.site))
		if backup.status != "Success" or not get_manifests(self.site_backup):
			frappe.throw(_("This backup's files are not in the shared store, download them directly"))

	def after_insert(self):
		self.start()

	def start(self):
		"""Hand the request to the site's server. A server builds one request at a time."""
		if self.status != "Pending" or self.server_is_busy():
			return

		manifests = get_manifests(self.site_backup)
		bucket = self.bucket = next(iter(manifests.values())).bucket
		# Read and write where downloads already read from: the replica, if the bucket has one
		read_bucket = get_read_location(bucket).name
		archives = []
		for archive, manifest in manifests.items():
			path = f"{DOWNLOADS_PREFIX}/{self.site}/{self.name}/{archive_file_name(manifest.file_path)}"
			self.set(f"{archive}_file_path", path)
			archives.append(
				{
					"name": archive,
					"manifest": {"bucket": read_bucket, "key": manifest.file_path},
					"destination": {"bucket": read_bucket, "key": path},
				}
			)
		self.agent_job = Agent(self.server).prepare_backup_download(self, bucket, archives).name
		self.status = "Preparing"
		self.save(ignore_permissions=True)

	def server_is_busy(self) -> bool:
		return bool(
			frappe.db.exists(
				self.doctype, {"server": self.server, "status": "Preparing", "name": ("!=", self.name)}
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
		for archive in ARCHIVES:
			if archive in result:
				self.set(f"{archive}_file_size", str(result[archive].get("size") or 0))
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
			subject=f"Your backup download for {self.site} is ready",
			recipients=[self.requested_by],
			template="backup_download_ready",
			args={
				"site": self.site,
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

	def get_download_link(self, archive: str) -> str:
		if is_outside_employee(self.team):
			refuse_backup_download()
		path = self.get(f"{archive}_file_path") if archive in ARCHIVES else None
		if not (path and self.bucket) or self.status != "Ready" or now_datetime() >= self.expires_on:
			frappe.throw(_("This download is not ready or has expired"))

		log_site_activity(site=self.site, action="Access Offsite Backups")
		frappe.db.commit()
		# A link must not outlive the archive it points to
		seconds_left = int(time_diff_in_seconds(self.expires_on, now_datetime()))
		link_expiry = frappe.db.get_single_value("Press Settings", "remote_link_expiry") or 3600
		bucket = cast("str", self.bucket)  # checked above
		return get_read_client(bucket).generate_presigned_url(
			"get_object",
			Params={"Bucket": get_read_location(bucket).name, "Key": path},
			ExpiresIn=min(int(link_expiry), seconds_left),
		)

	def expire(self):
		self.status = "Expired"
		self.save(ignore_permissions=True)
		frappe.enqueue_doc(
			self.doctype, self.name, "delete_archives", queue="default", enqueue_after_commit=True
		)

	def delete_archives(self):
		paths = [self.get(f"{archive}_file_path") for archive in ARCHIVES]
		paths = [path for path in paths if path]
		if not (self.bucket and paths):
			return
		try:
			get_read_client(self.bucket).delete_objects(
				Bucket=get_read_location(self.bucket).name,
				Delete={"Objects": [{"Key": path} for path in paths]},
			)
		except Exception:
			log_error("Site Backup Download Archive Delete Error", doc=self)


def get_manifests(site_backup: str) -> dict[str, frappe._dict]:
	"""The backup's manifests by archive, read from its remote public and private files."""
	backup = frappe.db.get_value(
		"Site Backup", site_backup, ["remote_public_file", "remote_private_file"], as_dict=True
	)
	manifests = {}
	for archive in ARCHIVES:
		remote_file = backup and backup.get(f"remote_{archive}_file")
		if not remote_file:
			continue
		row = frappe.db.get_value("Remote File", remote_file, ["bucket", "file_path"], as_dict=True)
		if row and (row.file_path or "").endswith(MANIFEST_SUFFIX):
			manifests[archive] = row
	return manifests


def archive_file_name(manifest_path: str) -> str:
	"""Name the tar like a backup's own: "<backup>-files.tar" for "<backup>-files.manifest.jsonl.gz"."""
	return manifest_path.rsplit("/", 1)[-1].removesuffix(MANIFEST_SUFFIX) + ".tar"


def process_prepare_backup_download_job_update(job: AgentJob):
	if job.reference_doctype != "Site Backup Download Request" or not job.reference_name:
		return
	request: SiteBackupDownloadRequest = frappe.get_doc(
		"Site Backup Download Request", job.reference_name, for_update=True
	)
	request.process_job_update(job)


def start_next_request(server: str):
	pending = frappe.get_all(
		"Site Backup Download Request",
		{"server": server, "status": "Pending"},
		pluck="name",
		order_by="creation asc",
		limit=1,
	)
	if pending:
		frappe.get_doc("Site Backup Download Request", pending[0]).start()


def start_pending_requests():
	"""Pick up requests whose server was busy when they came in."""
	servers = frappe.get_all(
		"Site Backup Download Request", {"status": "Pending"}, pluck="server", distinct=True
	)
	for server in servers:
		try:
			start_next_request(server)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			log_error("Site Backup Download Request Start Error", server=server)


def expire_requests():
	"""Mark ready archives past their expiry as Expired, and delete them in the background."""
	names = frappe.get_all(
		"Site Backup Download Request",
		{"status": "Ready", "expires_on": ("<=", now_datetime())},
		pluck="name",
	)
	for name in names:
		try:
			frappe.get_doc("Site Backup Download Request", name).expire()
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			log_error("Site Backup Download Request Expiry Error", request=name)
