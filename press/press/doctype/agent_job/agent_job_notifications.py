# Copyright (c) 2024, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

import json
import re
import typing
from enum import Enum, auto
from typing import Protocol, TypedDict

import frappe
from frappe.utils import escape_html

"""
Used to create notifications if the Agent Job error is something that can
be handled by the user.

Based on https://github.com/frappe/press/pull/1544

To handle an error:
1. Create a doc page that helps the user get out of it under: docs.frappe.io/cloud/common-issues
2. Check if the error is the known/expected one in `get_details`.
3. Update the details object with the correct values.
"""


class Details(TypedDict):
	title: str | None
	message: str
	traceback: str | None
	is_actionable: bool
	assistance_url: str | None


# These strings are checked against the traceback or output of the job
MatchStrings = str | list[str]

# Bench app directory in a traceback frame, app names are python module names
APP_FRAME = re.compile(r"/apps/([a-z_][a-z0-9_]*)/")

# `cp -LR sites/.` follows the sites/assets/<app> symlink into the app's public folder
NODE_MODULES_SYMLINK = re.compile(r"cannot stat 'sites/\./assets/([a-z_][a-z0-9_]*)/node_modules'")

# Job name to count that the agent adds when the site still has jobs at "Wait for Enqueued Jobs"
QUEUED_JOBS = re.compile(r"Queued jobs: (\{.*\})$", re.MULTILINE)

# Path in the error that Frappe raises when it tries to delete a folder as an old backup file
BACKUP_FOLDER_PATH = re.compile(r"IsADirectoryError: .*?'([^']*/private/backups/[^']+)'")

if typing.TYPE_CHECKING:
	# TYPE_CHECKING guard for code below cause DeployCandidate
	# might cause circular import.

	from press.press.doctype.agent_job.agent_job import AgentJob

	class UserAddressableHandler(Protocol):
		def __call__(
			self,
			details: Details,
			job: AgentJob,
		) -> bool:  # Return True if is_actionable
			...

	UserAddressableHandlerTuple = tuple[
		MatchStrings,
		UserAddressableHandler,
	]


class JobErr(Enum):
	OOM = auto()
	ROW_SIZE_TOO_LARGE = auto()
	DATA_TRUNCATED_FOR_COLUMN = auto()
	BROKEN_PIPE_ERR = auto()
	CANT_CONNECT_TO_MYSQL = auto()
	LOST_CONN_TO_MYSQL = auto()
	GZIP_TAR_ERR = auto()
	UNKNOWN_COMMAND_HYPHEN = auto()
	RQ_JOBS_IN_QUEUE = auto()
	APP_UPDATE = auto()
	APP_DEBUG = auto()
	PKG_RESOURCES = auto()
	DISK_FULL = auto()
	SHARED_SERVER_DISK_FULL = auto()
	NODE_MODULES_SYMLINK = auto()


DOC_URLS = {
	JobErr.OOM: "https://docs.frappe.io/cloud/common-issues/oom-issues",
	JobErr.ROW_SIZE_TOO_LARGE: "https://docs.frappe.io/cloud/faq/site#row-size-too-large-error-on-migrate",
	JobErr.DATA_TRUNCATED_FOR_COLUMN: "https://docs.frappe.io/cloud/faq/site#data-truncated-for-column",
	JobErr.BROKEN_PIPE_ERR: None,
	JobErr.CANT_CONNECT_TO_MYSQL: "https://docs.frappe.io/cloud/cant-connect-to-mysql-server",
	JobErr.LOST_CONN_TO_MYSQL: "https://docs.frappe.io/cloud/site/common-issues/lost-connection-to-mysql-server",
	JobErr.GZIP_TAR_ERR: "https://docs.frappe.io/cloud/sites/migrate-an-existing-site#targzip-command-fails-with-unexpected-eof",
	JobErr.UNKNOWN_COMMAND_HYPHEN: "https://docs.frappe.io/cloud/unknown-command-",
	JobErr.RQ_JOBS_IN_QUEUE: "https://docs.frappe.io/cloud/faq/site#how-do-i-deactivate-my-site",
	JobErr.APP_UPDATE: "https://docs.frappe.io/cloud/benches/updating_a_bench",
	JobErr.APP_DEBUG: "https://frappecloud.com/docs/benches/debugging",
	JobErr.PKG_RESOURCES: "https://docs.frappe.io/cloud/private-benches/common-issues/pkg-resources-error-when-updating-site",
	JobErr.DISK_FULL: "https://docs.frappe.io/cloud/servers/guidelines-for-choosing-a-server-plan#server-analytics",
	JobErr.SHARED_SERVER_DISK_FULL: "https://docs.frappe.io/cloud/move-site-to-another-shared-server",
	JobErr.NODE_MODULES_SYMLINK: None,
}


def handlers() -> list[UserAddressableHandlerTuple]:
	"""
	Before adding anything here, view the type:
	`UserAddressableHandlerTuple`

	The first value of the tuple is `MatchStrings` which
	a list of strings (or a single string) which if they
	are present in the `traceback` or the `output`
	then then second value i.e. `UserAddressableHandler`
	is called.

	`UserAddressableHandler` is used to update the details
	used to create the Press Notification

	`UserAddressableHandler` can return False if it isn't
	user addressable, in this case the remaining handler
	tuple will be checked.

	Due to this order of the tuples matter.
	"""
	return [
		("returned non-zero exit status 137", update_with_oom_err),
		("returned non-zero exit status 143", update_with_oom_err),
		("b'Terminated\\n'", update_with_oom_err),
		# Before the tar/gzip handlers: a full disk also truncates extracted backups
		("No space left on device", update_with_disk_full_err),
		# Docker prints the error in lowercase
		("no space left on device", update_with_disk_full_err),
		("Row size too large", update_with_row_size_too_large_err),
		("Data truncated for column", update_with_data_truncated_for_column_err),
		("BrokenPipeError", update_with_broken_pipe_err),
		("ERROR 2002 (HY000)", update_with_cant_connect_to_mysql_err),
		("Lost connection to server during query", update_with_lost_conn_to_mysql_err),
		("Lost connection to MySQL server during query", update_with_lost_conn_to_mysql_err),
		("gzip: stdin: unexpected end of file", update_with_gzip_tar_err),
		("tar: Unexpected EOF in archive", update_with_gzip_tar_err),
		("Unknown command '\\-'.", update_with_unknown_command_hyphen_err),
		('redis_host, redis_port = redis_url.split(":")', update_with_redis_unpack_error),
		("Site might have lot of jobs in queue.", update_with_rq_jobs_in_queue_err),
		("/node_modules': No such file or directory", update_with_node_modules_symlink_err),
		(["IsADirectoryError", "/private/backups/"], update_with_folder_in_backups_err),
		# Keep last: matches any traceback, only actionable if the failing app is identifiable
		("/apps/", update_with_app_failure_err),
	]


def create_job_failed_notification(
	job: AgentJob,
	team: str,
	notification_type: str = "Agent Job Failure",
	title: str = "",
	message: str = "",
) -> bool:
	"""
	Used to create press notifications on Job failures. If the notification
	is actionable then it will be displayed on the dashboard.

	Returns True if job failure is_actionable
	"""

	details = get_details(job, title, message)
	doc_dict = {
		"doctype": "Press Notification",
		"team": team,
		"type": notification_type,
		"document_type": job.doctype,
		"document_name": job.name,
		"class": "Error",
		**details,
	}
	doc = frappe.get_doc(doc_dict)
	doc.insert()
	frappe.db.commit()

	frappe.publish_realtime("press_notification", doctype="Press Notification", message={"team": team})

	return details["is_actionable"]


def get_details(job: AgentJob, title: str, message: str) -> Details:
	tb = job.traceback or ""
	output = job.output or ""
	title = title or get_default_title(job)
	message = message or get_default_message(job)

	details = Details(
		title=title,
		message=message,
		traceback=tb,
		is_actionable=False,
		assistance_url=None,
	)

	# Not a string match against the traceback/output, so it is checked separately.
	if update_with_skipped_backups_update_failure(details, job):
		details["is_actionable"] = True
		return details

	for strs, handler in handlers():
		if isinstance(strs, str):
			strs = [strs]

		if not (is_match := all(s in tb for s in strs)):
			is_match = all(s in output for s in strs)

		if not is_match:
			continue

		if handler(details, job):
			details["is_actionable"] = True
			break
		details["title"] = title
		details["message"] = message
		details["traceback"] = tb
		details["is_actionable"] = False
		details["assistance_url"] = None

	return details


def update_with_skipped_backups_update_failure(details: Details, job: AgentJob) -> bool:
	"""A site update run with backups skipped can fail mid-migration and leave the
	site's database in a partially migrated state. There is no backup to roll back
	to, so the site cannot be recovered automatically and the user has to fix it
	manually over SSH."""
	if job.job_type not in ("Update Site Migrate", "Update Site Pull"):
		return False

	if not frappe.db.exists("Site Update", {"update_job": job.name, "skipped_backups": 1}):
		return False

	details["title"] = "Site update failed and cannot be recovered automatically"
	details["message"] = (
		f"<p>The update for site <b>{job.site}</b> failed.</p>"
		"<p>Because this update was run with backups skipped, there is no backup to restore from and"
		" the site cannot be recovered automatically. The database may be left in a partially"
		" migrated state.</p>"
		'<p>Please <a class="underline" href="https://docs.frappe.io/cloud/benches/ssh">connect to the'
		" bench over SSH</a> and fix the site manually.</p>"
	)

	return True


def update_with_oom_err(
	details: Details,
	job: AgentJob,
):
	details["title"] = "Server out of memory error"

	details["message"] = (
		f"<p>The server ran out of memory while {job.job_type} job was running and was killed by the system.</p>"
		f'<p>It is recommended to increase the memory available for the server <a class="underline" href="/dashboard/servers/{job.server}">{job.server}</a>.</p>'
		"<p>To rectify this issue, please follow the steps mentioned in <i>Help</i>.</p>"
	)

	details["assistance_url"] = DOC_URLS[JobErr.OOM]

	# user addressable if the server is a dedicated server
	if not frappe.db.get_value(job.server_type, job.server, "public"):
		return True
	return False


def update_with_disk_full_err(details: Details, job: AgentJob):
	# Users can't add storage to a public server, but they can move off it
	if job.on_public_server:
		return update_with_shared_server_disk_full_err(details, job)

	details["title"] = "Server disk full"

	details["message"] = (
		f"<p>The server ran out of disk space while the {job.job_type} job was running.</p>"
		f'<p>Check the <i>Disk Space</i> chart in the <a class="underline" href="{get_disk_chart_url(job)}">server analytics</a>.'
		" Free up space or increase the storage of the server, then retry the job.</p>"
	)

	details["assistance_url"] = DOC_URLS[JobErr.DISK_FULL]

	return True


def update_with_shared_server_disk_full_err(details: Details, job: AgentJob) -> bool:
	"""A deploy to a full shared server fails. The team can move its sites to another shared server.

	AWS shared servers extend their storage automatically, so a full disk there is ours to fix."""
	if job.job_type != "New Bench" or not job.bench:
		return False

	if frappe.db.get_value(job.server_type, job.server, "provider") == "AWS EC2":
		return False

	group = frappe.db.get_value("Bench", job.bench, "group")
	details["title"] = "Deploy failed because the shared server is out of disk space"

	details["message"] = (
		"<p>The shared server ran out of disk space during the deploy, so your sites on this server"
		" did not get the update.</p>"
		"<p>Move your sites to another shared server, then deploy again."
		f' Open each site from the <a class="underline" href="/dashboard/groups/{group}/sites">bench group</a>,'
		" go to <i>Migrations</i>, click <i>Trigger Migration</i> and select"
		" <i>Move Site To Another Shared Server</i>.</p>"
	)

	details["assistance_url"] = DOC_URLS[JobErr.SHARED_SERVER_DISK_FULL]

	return True


def get_disk_chart_url(job: AgentJob) -> str:
	"""Database server charts are a tab of the app server's analytics page"""
	if job.server_type != "Database Server":
		return f"/dashboard/servers/{job.server}/analytics"

	app_server = frappe.db.get_value("Server", {"database_server": job.server}, "name")
	return f"/dashboard/servers/{app_server}/analytics?server={job.server}"


def update_with_row_size_too_large_err(details: Details, job: AgentJob):
	details["title"] = "Row size too large error"

	details["message"] = (
		f"<p>The server encountered a row size too large error while migrating the site <b>{job.site}</b>.</p>"
		"<p>This tends to happen on doctypes with many custom fields</p>"
		"<p>To rectify this issue, please follow the steps mentioned in <i>Help</i>.</p>"
	)

	details["assistance_url"] = DOC_URLS[JobErr.ROW_SIZE_TOO_LARGE]

	return True


def update_with_data_truncated_for_column_err(details: Details, job: AgentJob):
	details["title"] = "Data truncated for column error"

	details["message"] = (
		f"<p>The server encountered a data truncated for column error while migrating the site <b>{job.site}</b>.</p>"
		"<p>This tends to happen when the datatype of a field changes, but there is existing data in the doctype that don't fit to the new datatype</p>"
		"<p>To rectify this issue, please follow the steps mentioned in <i>Help</i>.</p>"
	)

	details["assistance_url"] = DOC_URLS[JobErr.DATA_TRUNCATED_FOR_COLUMN]

	return True


def update_with_redis_unpack_error(details: Details, job: AgentJob):
	"""Add this message for every job that faces redis unpack issue"""
	details["title"] = "Framework version bump required"

	details["message"] = (
		"<p>This job failed because the current framework version is outdated.</p>"
		"<p>To maintain security and compatibility, please update your framework:</p>"
		"<p><strong>v14 benches:</strong> upgrade to <strong>v14.99.4</strong> or newer.<br>"
		"<strong>v13 benches:</strong> upgrade to <strong>v13.58.22</strong> or newer.</p>"
	)

	return True


def update_with_broken_pipe_err(details: Details, job: AgentJob):
	if not job.failed_because_of_agent_update:
		return False

	details["title"] = "Job failed due to maintenance activity on the server"

	details["message"] = (
		f"<p>The ongoing job coincided with a maintenance activity on the server <b>{job.server}</b> and hence failed.</p>"
		"<p>Please try again in a few minutes.</p>"
	)

	return True


def update_with_cant_connect_to_mysql_err(details: Details, job: AgentJob):
	details["title"] = "Can't connect to MySQL server"

	suggestion = "To rectify this issue, please follow the steps mentioned in <i>Help</i>."
	if job.on_public_server:
		suggestion = "Please raise a support ticket if the issue persists."

	details["message"] = (
		"<p>The server couldn't connect to MySQL server during the job. This likely happened as the mysql server restarted as it didn't have sufficient memory for the operation. Please retry.</p>"
		f"<p>{suggestion}</p>"
	)

	details["assistance_url"] = DOC_URLS[JobErr.CANT_CONNECT_TO_MYSQL]

	return True


def update_with_lost_conn_to_mysql_err(details: Details, job: AgentJob):
	details["title"] = "Lost connection to MySQL server during query"

	suggestion = "If the issue persists, please consider upgrading the Database server for more memory. Please follow the steps mentioned in <i>Help</i> for instructions on how to upgrade the database server."
	if job.on_public_server:
		suggestion = "Please raise a support ticket if the issue persists."

	details["message"] = (
		"<p>The server lost connection to MySQL server during the job. This likely happened as the mysql server restarted as it didn't have sufficient memory for the operation. Please retry.</p>"
		f"<p>{suggestion}</p>"
	)

	details["assistance_url"] = DOC_URLS[JobErr.LOST_CONN_TO_MYSQL]

	return True


def update_with_gzip_tar_err(details: Details, job: AgentJob):
	details["title"] = "Corrupt backup file"

	details["message"] = (
		f"<p>An error occurred when extracting the backup to {job.site}.</p>"
		"<p>To rectify this issue, please follow the steps mentioned in <i>Help</i>.</p>"
	)

	details["assistance_url"] = DOC_URLS[JobErr.GZIP_TAR_ERR]

	return True


def update_with_unknown_command_hyphen_err(details: Details, job: AgentJob):
	details["title"] = "Incompatible site backup"

	details["message"] = (
		f"<p>An error occurred when extracting the backup to {job.site}.</p>"
		"<p>This happens when the backup is taken from a later version of MariaDB and restored on a older version.</p>"
		"<p>To rectify this issue, please follow the steps mentioned in <i>Help</i>.</p>"
	)

	details["assistance_url"] = DOC_URLS[JobErr.UNKNOWN_COMMAND_HYPHEN]

	return True


def update_with_rq_jobs_in_queue_err(details: Details, job: AgentJob):
	if job.job_type not in ["Update Site Pull", "Update Site Migrate", "Deactivate Site"]:
		return False

	details["title"] = "High number of queued jobs"

	details["message"] = (
		"<p>The job could not be processed because there are too many jobs getting queued.</p>"
		f"{get_queued_jobs_message(job)}"
		"<p>If this continues to happen upon retry, please <b>deactivate</b> your site, wait for some time (5-10 minutes) and try again. You may activate it again once the update is finished</p>"
		"<p>Click <i>help</i> for instructions on how to deactivate your site.</p>"
		"<p><b>NOTE</b>: This will cause downtime for that duration</p>"
	)

	details["assistance_url"] = DOC_URLS[JobErr.RQ_JOBS_IN_QUEUE]

	return True


def get_queued_jobs_message(job: AgentJob) -> str:
	jobs = get_queued_jobs(job)
	if not jobs:
		return ""

	items = "".join(
		f'<li><code class="break-all">{escape_html(name)}</code>{f" ({count} jobs)" if count > 1 else ""}</li>'
		for name, count in jobs.items()
	)
	return (
		"<p>These background jobs were queued or running on the site when the job stopped:</p>"
		f'<ul class="list-disc pl-5">{items}</ul>'
		"<p>Look at these jobs first. A job that runs for a long time, or a job that is added to the queue again and again, stops the update.</p>"
	)


def get_queued_jobs(job: AgentJob) -> dict[str, int]:
	"""Job name to count, from the error of agents that list the jobs"""
	match = QUEUED_JOBS.search(f"{job.traceback or ''}\n{job.output or ''}")
	if not match:
		return {}
	try:
		return json.loads(match.group(1))
	except json.JSONDecodeError:  # a cut-off traceback
		return {}


def update_with_node_modules_symlink_err(details: Details, job: AgentJob):
	"""`bench build` symlinks <app>/public/node_modules to the app's node_modules.
	If the app commits that symlink, it points to a path that does not exist on
	the server and copying the sites folder out of the image fails."""
	if job.job_type != "New Bench":
		return False

	match = NODE_MODULES_SYMLINK.search(f"{job.traceback or ''}\n{job.output or ''}")
	if not match:
		return False

	app = match.group(1)
	details["title"] = f"New Bench failed because of the {app} app"

	details["message"] = (
		f"<p>The <b>New Bench</b> job failed in the <b>Initialize Bench</b> step, because of an issue in the <b>{app}</b> app."
		" Your sites continue to run on the old bench.</p>"
		f"<p><b>Cause:</b> the {app} repository contains the symlink <code>{app}/public/node_modules</code>."
		" The command <code>bench build</code> makes this symlink on a developer's computer, and it was committed by mistake."
		" It points to a folder that does not exist on the server, so the bench can't be set up.</p>"
		"<p><b>Fix:</b> remove the symlink from the app repository, then push the commit:</p>"
		'<pre class="rounded-sm bg-surface-gray-2 p-3 text-xs">'
		f"git rm --cached {app}/public/node_modules\n"
		f"echo '{app}/public/node_modules' >> .gitignore\n"
		"git commit -am 'chore: Remove node_modules symlink'</pre>"
		"<p>Then deploy the bench group again with the new release of the app."
		" If you don't own the app, ask its maintainer to make this change.</p>"
	)

	details["assistance_url"] = DOC_URLS[JobErr.NODE_MODULES_SYMLINK]

	return True


def update_with_folder_in_backups_err(details: Details, job: AgentJob):
	"""Frappe deletes old files in private/backups before a backup, and fails on a folder"""
	details["title"] = "Backup failed because of a folder in the backups folder"

	details["message"] = (
		f"<p>The backup of site <b>{job.site}</b> failed because of the folder <code>{get_backup_folder_path(job)}</code>.</p>"
		"<p>Before each backup, Frappe deletes old files in the <code>private/backups</code> folder of the site."
		" It cannot delete a folder, so the backup stops.</p>"
		"<p>Delete all folders in <code>private/backups</code>, or move them to a different location. Then take the backup again."
		" If an app or a script makes these folders, change it to use a different location.</p>"
	)

	return True


def get_backup_folder_path(job: AgentJob) -> str:
	match = BACKUP_FOLDER_PATH.search(f"{job.traceback or ''}\n{job.output or ''}")
	return match.group(1) if match else "private/backups"


def has_newer_release(bench: str | None, app: str) -> bool:
	"""False only if we know the bench is on the newest release of the app"""
	deployed = frappe.db.get_value(
		"Bench App", {"parent": bench, "app": app}, ["source", "release"], as_dict=True
	)
	if not deployed:
		return True

	latest = frappe.db.get_value(
		"App Release", {"source": deployed.source, "status": "Approved"}, "name", order_by="creation desc"
	)
	return latest != deployed.release


def update_with_app_failure_err(details: Details, job: AgentJob):
	if job.job_type not in ["Update Site Migrate", "Update Site Pull"]:
		return False

	# The output of a stopped command can name an app that did not raise an error
	if "rq.timeouts.JobTimeoutException" in (job.traceback or ""):
		return False

	app_and_source = get_failing_app_and_source(job)
	if not app_and_source:
		return False

	app, source = app_and_source
	details["title"] = f"Update failed because of the {app} app"

	if is_missing_pkg_resources(job):
		return update_with_missing_pkg_resources_message(details, job, app)
	if is_owned_by_site_team(source, job):
		return update_with_debug_your_app_message(details, job, app)
	return update_with_check_for_update_message(details, job, app)


def is_missing_pkg_resources(job: AgentJob) -> bool:
	return "No module named 'pkg_resources'" in f"{job.traceback or ''}\n{job.output or ''}"


def update_with_missing_pkg_resources_message(details: Details, job: AgentJob, app: str) -> bool:
	"""Documented cause with documented workarounds, so it beats the generic advice"""
	details[
		"message"
	] = f"""<p>The update of site <b>{job.site}</b> failed because <b>{app}</b> (or one of its dependencies) imports <code>pkg_resources</code>, which newer versions of <b>setuptools</b> no longer ship.</p>
	<p>Updating <b>{app}</b> on your bench group usually fixes this. If you can't update it, there are two other ways out.</p>
	<p>Click <i>Help</i> for all three.</p>
	"""

	details["assistance_url"] = DOC_URLS[JobErr.PKG_RESOURCES]

	return True


def update_with_debug_your_app_message(details: Details, job: AgentJob, app: str) -> bool:
	details[
		"message"
	] = f"""<p>The update of site <b>{job.site}</b> failed inside your app <b>{app}</b>, so it can't be fixed from our end.</p>
	<p>Please go through the traceback, fix the app and deploy again.</p>
	<p>Click <i>Help</i> for instructions on how to debug a bench.</p>
	"""

	details["assistance_url"] = DOC_URLS[JobErr.APP_DEBUG]

	return True


def update_with_check_for_update_message(details: Details, job: AgentJob, app: str) -> bool:
	if not has_newer_release(job.bench, app):
		return False

	details["message"] = f"""<p>The update of site <b>{job.site}</b> failed inside the <b>{app}</b> app.</p>
	<p>A newer release of <b>{app}</b> is available. Update it on your bench group and deploy — the fix may already be in.</p>
	<p>Click <i>Help</i> for instructions on how to update a bench.</p>
	"""

	details["assistance_url"] = DOC_URLS[JobErr.APP_UPDATE]

	return True


def get_failing_app_and_source(job: AgentJob) -> tuple[str, str] | None:
	"""Innermost app in the traceback that is installed on the bench, with its app source

	Frappe is never the failing app. Every error passes through framework frames
	(patch handler, database layer). So the innermost frame is frappe even when
	another app raised the error. Frappe always has a newer release, so the banner
	showed on every failed update."""
	text = f"{job.traceback or ''}\n{job.output or ''}"
	group = frappe.db.get_value("Bench", job.bench, "group")
	if not group:
		return None

	for app in reversed(APP_FRAME.findall(text)):
		if app == "frappe":
			continue
		source = frappe.db.get_value("Release Group App", {"parent": group, "app": app}, "source")
		if source:
			return app, source

	return None


def is_owned_by_site_team(source: str, job: AgentJob) -> bool:
	"""Only the team that owns the app can fix it"""
	return frappe.db.get_value("App Source", source, "team") == frappe.db.get_value("Site", job.site, "team")


def get_default_title(job: AgentJob) -> str:
	if job.job_type == "Update Site Migrate":
		return "Site Migrate"
	if job.job_type == "Update Site Pull":
		return "Site Update"
	if job.job_type.startswith("Recover Failed"):
		return "Site Recovery"
	return "Job Failure"


def get_default_message(job: AgentJob) -> str:
	if job.job_type == "Update Site Migrate":
		return f"Site <b>{job.site}</b> failed to migrate"
	if job.job_type == "Update Site Pull":
		return f"Site <b>{job.site}</b> failed to update"
	if job.job_type.startswith("Recover Failed"):
		return f"Site <b>{job.site}</b> failed to recover after a failed update/migration"
	if job.site:
		return f"<b>{job.job_type}</b> job failed on site <b>{job.site}</b>."
	return f"<b>{job.job_type}</b> job failed on server <b>{job.server}</b>."


# Customers cannot act on these failures. Each job type alerts the Frappe Cloud team instead
JOBS_WITHOUT_FAILURE_NOTIFICATION = ("Purge Binlogs By Size Limit",)


def send_job_failure_notification(job: AgentJob):
	from press.press.doctype.site_migration.site_migration import (
		get_ongoing_migration,
		job_matches_site_migration,
	)

	# site migration has its own notification handling
	site_migration = get_ongoing_migration(job.site) if job.site else None
	if site_migration and job_matches_site_migration(job, site_migration):
		return

	notification_type = get_notification_type(job)
	team = None

	if job.reference_doctype == "Site Database User" or job.job_type in JOBS_WITHOUT_FAILURE_NOTIFICATION:
		return

	if job.site:
		team = frappe.get_value("Site", job.site, "team")
	elif job.job_type == "New Bench" and job.bench:
		team = get_new_bench_team(job)
	else:
		if job.server_type not in ["Server", "Database Server"]:
			return

		server = frappe.db.get_value(job.server_type, job.server, ["team", "public"], as_dict=True)
		if server["public"]:
			return

		team = server["team"]

	if not team:
		return

	create_job_failed_notification(job, team, notification_type)


def get_new_bench_team(job: AgentJob) -> str | None:
	"""The bench group owner fixes a broken app, even on a public server.

	Public servers only notify on actionable errors, the rest are ours to fix."""
	if (
		frappe.db.get_value(job.server_type, job.server, "public")
		and not get_details(job, "", "")["is_actionable"]
	):
		return None
	return frappe.db.get_value("Bench", job.bench, "team")


def get_notification_type(job: AgentJob) -> str:
	if job.job_type == "Update Site Migrate":
		return "Site Migrate"
	if job.job_type == "Update Site Pull":
		return "Site Update"
	if job.job_type.startswith("Recover Failed"):
		return "Site Recovery"
	return "Agent Job Failure"
