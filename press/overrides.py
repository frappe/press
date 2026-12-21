# Copyright (c) 2019, Frappe and contributors
# For license information, please see license.txt


import os
from functools import partial

import frappe
from frappe.core.doctype.scheduled_job_type.scheduled_job_type import ScheduledJobType
from frappe.core.doctype.user.user import User
from frappe.handler import is_whitelisted
from frappe.integrations import oauth2_logins
from frappe.query_builder import Table
from frappe.utils import cint
from frappe.utils.background_jobs import enqueue

from press.access.support_access import has_support_access
from press.auth import validate_path
from press.runner import constants
from press.utils import _get_current_team, _system_user
from press.utils.deleted_user import validate_deleted_user, validate_deleted_user_trash


@frappe.whitelist()
def upload_file():
	files = frappe.request.files
	is_private = frappe.form_dict.is_private
	doctype = frappe.form_dict.doctype
	docname = frappe.form_dict.docname
	fieldname = frappe.form_dict.fieldname
	file_url = frappe.form_dict.file_url
	folder = frappe.form_dict.folder or "Home"
	method = frappe.form_dict.method
	content = None
	filename = None

	if "file" in files:
		file = files["file"]
		content = file.stream.read()
		filename = file.filename

	frappe.local.uploaded_file = content
	frappe.local.uploaded_filename = filename

	if method:
		# auth.hook checked only the path of upload_file, not this method
		validate_path(f"/api/method/{method}")
		method = frappe.get_attr(method)
		is_whitelisted(method)
		return method()
	ret = frappe.get_doc(
		{
			"doctype": "File",
			"attached_to_doctype": doctype,
			"attached_to_name": docname,
			"attached_to_field": fieldname,
			"folder": folder,
			"file_name": filename,
			"file_url": file_url,
			"is_private": cint(is_private),
			"content": content,
		}
	)
	ret.save()
	return ret


FRAPPE_EMPLOYEE_EMAIL_DOMAINS = ("@frappe.io", "@erpnext.com")
FRAPPE_IO_LOGIN_ROUTE = "/f-login"
FRAPPE_IO_LOGIN_REQUIRED = (
	"Frappe employees must log in with frappe.io. Double-click the "
	'<img src="/assets/press/images/frappecloud-logo.png" alt="cloud" '
	'style="display: inline; height: 1.25em; vertical-align: text-bottom"> icon above.'
)


def on_login(login_manager):
	if frappe.flags.login_via_frappe:
		return
	user = login_manager.user
	if must_login_via_frappe(user):
		frappe.throw(FRAPPE_IO_LOGIN_REQUIRED, frappe.AuthenticationError)
	if frappe.session.user and frappe.session.data and frappe.session.data.user_type == "System User":
		return
	has_2fa = frappe.db.get_value(
		"User 2FA", {"user": user, "enabled": 1}, ["last_verified_at"], as_dict=True
	)
	if has_2fa and (
		not has_2fa.get("last_verified_at")
		or has_2fa.get("last_verified_at") < frappe.utils.add_to_date(None, seconds=-10)
	):
		frappe.throw("Please re-login to verify your identity.")


def must_login_via_frappe(user: str) -> bool:
	"""Frappe employees can log in only with frappe.io when Press Settings requires it."""
	return user.lower().endswith(FRAPPE_EMPLOYEE_EMAIL_DOMAINS) and bool(
		frappe.db.get_single_value("Press Settings", "enforce_frappe_io_login_for_employees")
	)


def login_after_signup(user: str) -> str | None:
	"""Log in a new account, or return the frappe.io login route for an employee."""
	if must_login_via_frappe(user):
		return FRAPPE_IO_LOGIN_ROUTE
	frappe.local.login_manager.login_as(user)
	return None


@frappe.whitelist(allow_guest=True)
def login_via_frappe(code: str, state: str):
	"""Skip Press 2FA: frappe.io asks for its own 2FA code at login."""
	frappe.flags.login_via_frappe = True
	try:
		oauth2_logins.login_via_frappe(code, state)
	finally:
		frappe.flags.login_via_frappe = False


def before_job():
	frappe.local._current_team = None
	frappe.local.team = _get_current_team
	frappe.local.system_user = _system_user


def before_request():
	frappe.local._current_team = None
	frappe.local.team = _get_current_team
	frappe.local.system_user = _system_user


def cleanup_ansible_tmp_files():
	import pathlib
	import shutil
	import time

	if not hasattr(constants, "DEFAULT_LOCAL_TMP"):
		return

	threshold = time.time() - 60 * 60  # >One hour old

	if os.environ.get("FRAPPE_BACKGROUND_WORKERS_NOFORK"):
		# Long running processes, don't cleanup
		threshold = time.time() - 2 * 24 * 60 * 60  # >2 days old

	temp_dir = pathlib.Path(constants.DEFAULT_LOCAL_TMP).parent
	ansible_dir = pathlib.Path.home() / ".ansible"
	# Avoid clearing unknown directories
	assert temp_dir.is_relative_to(ansible_dir) and temp_dir != ansible_dir

	for folder in temp_dir.iterdir():
		if folder.is_dir() and folder.stat().st_mtime < threshold:
			shutil.rmtree(folder)


def update_website_context(context):
	if (frappe.request and frappe.request.path.startswith("/docs")) and not frappe.db.get_single_value(
		"Press Settings", "publish_docs"
	):
		raise frappe.DoesNotExistError


def has_permission(doc, ptype, user):
	from press.utils import get_current_team

	if not user:
		user = frappe.session.user

	user_type = frappe.db.get_value("User", user, "user_type", cache=True)
	if user_type == "System User":
		return True

	if ptype == "create":
		return True

	team = get_current_team()
	child_team_members = [d.name for d in frappe.db.get_all("Team", {"parent_team": team}, ["name"])]
	if doc.team == team or doc.team in child_team_members:
		return True

	if has_support_access(doc.doctype, doc.name):
		return True

	return False


def get_permission_query_conditions_for_doctype_and_user(doctype, user):
	from press.utils import get_current_team

	if not user:
		user = frappe.session.user

	user_type = frappe.db.get_value("User", user, "user_type", cache=True)
	if user_type == "System User":
		return ""

	team = get_current_team()

	return f"(`tab{doctype}`.`team` = {frappe.db.escape(team)})"


def get_permission_query_conditions_for_doctype(doctype):
	return partial(get_permission_query_conditions_for_doctype_and_user, doctype)


# A backlog of long jobs must not delay these jobs
PRIORITY_SCHEDULED_JOBS = ("press.press.doctype.agent_job.agent_job.poll_pending_jobs",)


class PressScheduledJobType(ScheduledJobType):
	def enqueue(self, force=False) -> bool:
		"""ScheduledJobType.enqueue of Frappe 16, with `at_front` for priority jobs. Keep the two in step."""
		if self.method not in PRIORITY_SCHEDULED_JOBS:
			return super().enqueue(force)
		if not (self.is_event_due() or force):
			return False
		if self.is_job_in_queue():
			frappe.logger("scheduler").error(
				f"Skipped queueing {self.method} because it was found in queue for {frappe.local.site}"
			)
			return False
		enqueue(
			"frappe.core.doctype.scheduled_job_type.scheduled_job_type.run_scheduled_job",
			queue=self.get_queue_name(),
			job_type=self.method,
			job_id=self.rq_job_id,
			scheduled_job_type=self.name,
			at_front=True,
		)
		return True


class CustomUser(User):
	dashboard_fields = ("full_name", "email", "user_image", "enabled", "user_type")

	@staticmethod
	def get_list_query(query):
		team = frappe.local.team()
		allowed_users = [d.user for d in team.team_members]
		User = frappe.qb.DocType("User")
		return query.where(User.name.isin(allowed_users))

	def validate(self):
		super().validate()
		validate_deleted_user(self)

	def on_trash(self):
		validate_deleted_user_trash(self)
		super().on_trash()

	def after_rename(self, old_name, new_name, merge=False):
		"""
		Changes:
		- Excluding update operations on MyISAM tables
		"""
		myisam_tables = get_myisam_tables()
		tables = [x for x in frappe.db.get_tables() if x not in myisam_tables]

		for tab in tables:
			desc = frappe.db.get_table_columns_description(tab)
			has_fields = []
			for d in desc:
				if d.get("name") in ["owner", "modified_by"]:
					has_fields.append(d.get("name"))
			for field in has_fields:
				table = Table(tab)
				frappe.qb.update(table).set(table[field], new_name).where(table[field] == old_name).run()

		for dt in ["Chat Profile", "Notification Settings"]:
			if frappe.db.exists(dt, old_name):
				frappe.rename_doc(dt, old_name, new_name, force=True, show_alert=False)

		# set email
		frappe.db.set_value("User", new_name, "email", new_name, update_modified=False)


def get_myisam_tables() -> list[str]:
	tables = Table("TABLES", schema="information_schema")
	return (
		frappe.qb.from_(tables)
		.select(tables.TABLE_NAME)
		.where(tables.ENGINE == "MyISAM")
		.where(tables.TABLE_SCHEMA.notin(["mysql", "information_schema", "performance_schema"]))
		.run(pluck=True)
	)


def before_after_migrate():
	# frappe.clear_cache() on press doesn't clear everything. See hooks.py
	frappe.cache.flushall()
