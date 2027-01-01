# Copyright (c) 2021, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import contextlib
import json
import math
import re
from collections import defaultdict
from contextlib import suppress
from datetime import datetime, timedelta
from functools import cached_property, wraps
from typing import Any, Literal

import dateutil.parser
import frappe
import frappe.utils
import pytz
import requests
import rq
from frappe import _, has_permission
from frappe.core.utils import find
from frappe.frappeclient import FrappeClient
from frappe.model.document import Document
from frappe.model.naming import append_number_if_name_exists
from frappe.utils import (
	add_to_date,
	cint,
	cstr,
	flt,
	format_datetime,
	get_datetime,
	get_system_timezone,
	now_datetime,
	sbool,
	time_diff_in_hours,
)
from frappe.utils.caching import redis_cache

from press.access.actions import SiteActions
from press.access.decorators import action_guard
from press.access.staff_roles import safe_for_readers
from press.access.support_access import has_support_access
from press.access.utils import is_outside_employee
from press.exceptions import (
	CannotChangePlan,
	InsufficientSpaceOnServer,
	SiteAlreadyArchived,
	SiteUnderMaintenance,
	VolumeResizeLimitError,
)
from press.guards import role_guard, team_guard
from press.marketplace.doctype.marketplace_app_plan.marketplace_app_plan import (
	MarketplaceAppPlan,
)
from press.press.doctype.communication_info.communication_info import get_communication_info
from press.press.doctype.root_domain.root_domain import get_matching_domain
from press.press.doctype.server.server import (
	Server,
	find_recent_notice_dispatch,
	is_dedicated_server,
	notice_message_id,
)
from press.press.doctype.site.saved_secrets import SavedSecrets
from press.press.doctype.site.site_plan_utils import (
	get_available_warranty_quota_for_server,
	get_next_allowed_dedicated_product_warranty_change_date,
)
from press.press.doctype.site.two_factor_login import TwoFactorLogin
from press.press.doctype.team_change.pending_request import cancel_transfer_requests, transfer_action
from press.press.doctype.team_change.team_change import request_transfer
from press.saas.doctype.product_trial.product_trial import create_free_app_subscription
from press.utils.jobs import has_job_timeout_exceeded
from press.utils.resource_deletion import is_resource_deletion_blocked
from press.utils.webhook import create_webhook_event

try:
	from frappe.utils import convert_utc_to_user_timezone
except ImportError:
	from frappe.utils import (
		convert_utc_to_system_timezone as convert_utc_to_user_timezone,
	)

from typing import TYPE_CHECKING

from frappe.permissions import is_system_user
from frappe.utils.password import get_decrypted_password

from press.agent import Agent, AgentRequestSkippedException, check_log_name
from press.api.client import dashboard_whitelist
from press.overrides import get_permission_query_conditions_for_doctype
from press.press.doctype.marketplace_app.marketplace_app import (
	get_plans_for_app,
	marketplace_app_hook,
)
from press.press.doctype.resource_tag.tag_helpers import TagHelpers
from press.press.doctype.site_activity.site_activity import log_site_activity
from press.press.doctype.site_config.site_config import (
	decode_json_config_value,
	decode_number_config_value,
	parse_json_config_value,
)
from press.press.doctype.site_plan.site_plan import get_cheapest_private_bench_plan, get_plan_config
from press.press.report.mariadb_slow_queries.mariadb_slow_queries import (
	get_doctype_name,
)
from press.runner import Ansible
from press.utils import (
	convert,
	fmt_timedelta,
	get_client_blacklisted_keys,
	get_current_team,
	get_last_doc,
	guess_type,
	human_readable,
	is_list,
	log_error,
	mariadb_password_hash,
	unique,
	validate_subdomain,
)
from press.utils.confirmation_code import ConfirmationCode
from press.utils.dns import _change_dns_record, check_dns_cname_a, create_dns_record

if TYPE_CHECKING:
	from frappe.types import DF
	from frappe.types.DF import Table

	from press.press.doctype.agent_job.agent_job import AgentJob
	from press.press.doctype.bench.bench import Bench
	from press.press.doctype.bench_app.bench_app import BenchApp
	from press.press.doctype.database_server.database_server import DatabaseServer
	from press.press.doctype.deploy_candidate.deploy_candidate import DeployCandidate
	from press.press.doctype.deploy_candidate_app.deploy_candidate_app import DeployCandidateApp
	from press.press.doctype.release_group.release_group import ReleaseGroup
	from press.press.doctype.server.server import BaseServer, Server
	from press.press.doctype.site_backup.site_backup import SiteBackup
	from press.press.doctype.site_domain.site_domain import SiteDomain
	from press.press.doctype.tls_certificate.tls_certificate import TLSCertificate

DOCTYPE_SERVER_TYPE_MAP = {
	"Server": "Application",
	"Database Server": "Database",
	"Proxy Server": "Proxy",
}

ARCHIVE_AFTER_SUSPEND_DAYS = 21
# Disk and database usage are percentages of the plan limit. A site above this value exceeds its plan.
SITE_USAGE_LIMIT_PERCENT = 100
SUSPEND_AFTER_USAGE_EXCEEDED_DAYS = 5
# Sites at or above this percentage of a plan limit get an early warning before they exceed it
STORAGE_LIMIT_EARLY_WARNING_PERCENT = 80
STORAGE_LIMIT_EARLY_WARNING_REPEAT_DAYS = 7
# A move between shared servers costs the site downtime, so it is rationed
SHARED_SERVER_MOVE_COOLDOWN_DAYS = 60
NOTIFY_BEFORE_ARCHIVAL_DAYS = 2
CREATION_FAILURE_RETENTION_DAYS = 14
PRIVATE_BENCH_DOC = "https://docs.frappe.io/cloud/sites/move-site-to-private-bench"
SERVER_SCRIPT_DISABLED_VERSION = (
	15  # version from which server scripts were disabled on public benches. No longer set in site
)
TRANSITORY_STATES = ["Updating", "Recovering", "Pending", "Installing"]
# A site can't read its saved passwords or encrypted backups without these, so press never removes them
ENCRYPTION_KEYS = ("encryption_key", "backup_encryption_key")
# Staff who can rotate any site's database password or encryption key. Everyone else must be an admin of the site's team.
SECRET_ROTATION_ROLES = {"System Manager", "Press Support L1", "Press Support Engineer"}

# Fallback when max_statement_time isn't explicitly set on the database server.
# Ref: press/fixtures/mariadb_variable.json
DEFAULT_MAX_STATEMENT_TIME = 3600
# How much to bump max_statement_time by (in seconds) each time — one hour.
STATEMENT_TIME_INCREMENT = 3600

# Picking a backup time is for plans from this price up. Ref: USD 25.
MINIMUM_BACKUP_SCHEDULE_PLAN_PRICE_USD = 25

# A caller that leaves the backup time out keeps the schedule the site has. No
# JSON value can reach this, so it cannot collide with a time the caller sends.
KEEP_BACKUP_TIME: Any = object()

# Conditions a site must satisfy for the agent to stream offsite backup
# artifacts straight to S3 instead of uploading them after the dump finishes.
STREAMING_BACKUP_REQUIREMENTS = {
	"minimum_frappe_version": 13,
}


class Site(Document, TagHelpers):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from press.press.doctype.communication_info.communication_info import CommunicationInfo
		from press.press.doctype.resource_tag.resource_tag import ResourceTag
		from press.press.doctype.site_app.site_app import SiteApp
		from press.press.doctype.site_backup_time.site_backup_time import SiteBackupTime
		from press.press.doctype.site_config.site_config import SiteConfig

		_keys_removed_in_last_update: DF.Data | None
		_site_usages: DF.Data | None
		account_request: DF.Link | None
		additional_system_user_created: DF.Check
		admin_password: DF.Password | None
		allow_physical_backup_by_user: DF.Check
		apps: DF.Table[SiteApp]
		archive_failed: DF.Check
		auto_update_last_triggered_on: DF.Datetime | None
		backup_timeout: DF.Int
		bench: DF.Link
		cluster: DF.Link
		communication_infos: DF.Table[CommunicationInfo]
		config: DF.Code | None
		configuration: DF.Table[SiteConfig]
		creation_failed: DF.Datetime | None
		current_cpu_usage: DF.Int
		current_database_usage: DF.Int
		current_disk_usage: DF.Int
		database_access_connection_limit: DF.Int
		database_name: DF.Data | None
		disable_site_usage_exceed_check: DF.Check
		disable_streaming_backups: DF.Check
		domain: DF.Link | None
		erpnext_consultant: DF.Link | None
		fatal_site_update: DF.Link | None
		free: DF.Check
		group: DF.Link
		hide_config: DF.Check
		host_name: DF.Data | None
		hybrid_for: DF.Link | None
		hybrid_saas_pool: DF.Link | None
		is_erpnext_setup: DF.Check
		is_monitoring_disabled: DF.Check
		is_standby: DF.Check
		last_site_usage_warning_mail_sent_on: DF.Datetime | None
		logical_backup_times: DF.Table[SiteBackupTime]
		only_update_at_specified_time: DF.Check
		physical_backup_times: DF.Table[SiteBackupTime]
		plan: DF.Link | None
		reason_for_disabling_monitoring: DF.Data | None
		remote_config_file: DF.Link | None
		remote_database_file: DF.Link | None
		remote_private_file: DF.Link | None
		remote_public_file: DF.Link | None
		saas_communication_secret: DF.Data | None
		schedule_logical_backup_at_custom_time: DF.Check
		schedule_physical_backup_at_custom_time: DF.Check
		server: DF.Link
		setup_wizard_complete: DF.Check
		setup_wizard_status_check_next_retry_on: DF.Datetime | None
		setup_wizard_status_check_retries: DF.Int
		signup_time: DF.Datetime | None
		site_usage_exceeded: DF.Check
		site_usage_exceeded_last_checked_on: DF.Datetime | None
		site_usage_exceeded_on: DF.Datetime | None
		skip_auto_updates: DF.Check
		skip_failing_patches: DF.Check
		skip_offsite_backups: DF.Check
		skip_scheduled_logical_backups: DF.Check
		skip_scheduled_physical_backups: DF.Check
		staging: DF.Check
		standby_for: DF.Link | None
		standby_for_product: DF.Link | None
		status: DF.Literal[
			"Pending",
			"Installing",
			"Updating",
			"Recovering",
			"Active",
			"Inactive",
			"Broken",
			"Archived",
			"Suspended",
		]
		status_before_update: DF.Data | None
		subdomain: DF.Data
		suspended_at: DF.Datetime | None
		tags: DF.Table[ResourceTag]
		team: DF.Link
		timezone: DF.Data | None
		trial_end_date: DF.Date | None
		update_end_of_month: DF.Check
		update_on_day_of_month: DF.Int
		update_on_weekday: DF.Literal[
			"Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"
		]
		update_trigger_frequency: DF.Literal["Daily", "Weekly", "Monthly"]
		update_trigger_time: DF.Time | None
	# end: auto-generated types

	DOCTYPE = "Site"

	dashboard_fields = (
		"ip",
		"status",
		"group",
		"team",
		"plan",
		"setup_wizard_complete",
		"archive_failed",
		"cluster",
		"bench",
		"group",
		"database_access_connection_limit",
		"trial_end_date",
		"tags",
		"server",
		"host_name",
		"skip_auto_updates",
		"additional_system_user_created",
		"label",
		"signup_time",
		"account_request",
		"allow_physical_backup_by_user",
		"site_usage_exceeded",
		"is_monitoring_disabled",
		"is_dedicated_server",
		"reason_for_disabling_monitoring",
		"creation_failed",
		"fatal_site_update",
		"standby_for_product",
	)

	dashboard_insert_fields = (
		"subdomain",
		"apps",
		"app_plans",
		"cluster",
		"group",
		"domain",
		"subscription_plan",
		"share_details_consent",
		"server",
	)
	# A site shows its plan, bench, server and team so the dashboard can render
	# them. Every one of those moves through a flow that bills, schedules or
	# migrates something — none of them through `set_value`.
	dashboard_editable_fields = ("skip_auto_updates",)

	@staticmethod
	def get_list_query(query, filters=None, **list_args):
		from frappe.query_builder.functions import Coalesce

		from press.press.doctype.cluster.cluster import archived_clusters
		from press.press.doctype.site_update.site_update import (
			benches_with_available_update,
		)

		Site = frappe.qb.DocType("Site")

		# A site in an archived region cannot be managed, updated or dropped.
		# Listing it only gives the customer a broken row they can do nothing about.
		query = query.where(Site.cluster.notin(archived_clusters()))

		# not a real field, so validate_filters strips it before it reaches the
		# base query; host_name is only set once a site first reaches Active, so
		# sites that broke or are still pending before that never get one — search
		# against whichever one the UI actually displays (host_name || name)
		search_term = filters.get("_search")
		if search_term:
			like_term = f"%{search_term}%"
			query = query.where(Coalesce(Site.host_name, Site.name).like(like_term))

		status = filters.get("status")
		if isinstance(status, (list, tuple)) and len(status) == 2 and str(status[0]).lower() == "in":
			statuses = list(status[1])
		elif status:
			statuses = [status]
		else:
			statuses = []

		if statuses:
			# explicit status filter: respect it as-is, don't force-hide archived
			sites = query.where(Site.status.isin(statuses)).run(as_dict=1)
		else:
			benches_with_available_update = benches_with_available_update()
			sites = query.where(Site.status != "Archived").select(Site.bench).run(as_dict=1)

			for site in sites:
				if site.bench in benches_with_available_update:
					site.status = "Update Available"

		return sites

	@staticmethod
	def on_not_found(name):
		# If name is a custom domain then redirect to the site name
		site_name = frappe.db.get_value("Site Domain", name, "site")
		if site_name:
			frappe.response.message = {
				"redirect": f"/dashboard/sites/{site_name}",
			}
		raise

	@property
	def database_server_name(self) -> str:
		return frappe.get_value("Server", self.server, "database_server")

	@property
	def app_server_agent(self) -> Agent:
		return Agent(self.server)

	@property
	def database_server_agent(self) -> Agent:
		return Agent(self.database_server_name, server_type="Database Server")

	@dashboard_whitelist()
	@safe_for_readers
	def is_replica_server_available(self) -> bool:
		return bool(
			frappe.db.exists(
				"Database Server",
				{
					"status": ["!=", "Archived"],
					"is_primary": False,
					"primary": self.database_server_name,
					"is_replication_setup": 1,
				},
			)
		)

	def get_doc(self, doc):
		from press.api.client import get
		from press.press.doctype.alertmanager_webhook_log.alertmanager_webhook_log import disk_full_servers
		from press.press.doctype.bench.bench import get_frappe_release_timestamp

		group = frappe.db.get_value(
			"Release Group",
			self.group,
			["title", "public", "team", "central_bench", "version"],
			as_dict=1,
		)
		doc.group_title = group.title
		doc.version = group.version
		doc.group_team = group.team
		doc.group_public = group.public or group.central_bench
		doc.latest_frappe_version = frappe.db.get_value(
			"Frappe Version", {"status": "Stable", "public": True}, order_by="name desc"
		)
		doc.eol_versions = frappe.db.get_all(
			"Frappe Version",
			filters={"status": "End of Life"},
			fields=["name"],
			order_by="name desc",
			pluck="name",
		)
		doc.frappe_updated_on = get_frappe_release_timestamp(self.bench)
		doc.owner_email = frappe.db.get_value("Team", self.team, "user")
		doc.current_plan = get("Site Plan", self.plan) if self.plan else None
		doc.can_manage_backup_schedule = (
			self.offsite_backups_available() or self.plan_allows_backup_schedule()
		)
		doc.last_updated = self.last_updated
		doc.creation_failure_retention_days = CREATION_FAILURE_RETENTION_DAYS
		doc.has_scheduled_updates = bool(
			frappe.db.exists("Site Update", {"site": self.name, "status": "Scheduled"})
		)
		doc.scheduled_version_upgrade = self.get_scheduled_version_upgrade()
		doc.update_information = self.get_update_information()
		doc.fatal_update = (
			frappe.db.get_value(
				"Site Update",
				self.fatal_site_update,
				["update_start", "update_job", "recover_job", "backup_type", "deploy_type"],
				as_dict=True,
			)
			if self.fatal_site_update
			else None
		)
		doc.actions = self.get_actions()
		doc.usage_suspension_days_left = (
			get_days_left_before_usage_suspension(self.site_usage_exceeded_on)
			if self.site_usage_exceeded
			and frappe.db.get_single_value("Press Settings", "enforce_storage_limits")
			else None
		)
		server = frappe.get_value(
			"Server",
			self.server,
			["ip", "nat_server", "proxy_server", "team", "title", "provider"],
			as_dict=1,
		)
		doc.cluster = frappe.db.get_value("Cluster", self.cluster, ["title", "image"], as_dict=1)
		doc.outbound_ip = server.ip or (
			server.nat_server
			and frappe.db.get_value(
				"NAT Server",
				server.nat_server,
				"ip",
			)
		)
		doc.server_team = server.team
		doc.server_title = server.title
		doc.server_provider = server.provider
		doc.inbound_ip = self.inbound_ip
		doc.is_dedicated_server = is_dedicated_server(self.server)
		# on shared hosting the disk is ours to free up, not the site owner's
		doc.is_server_disk_full = doc.is_dedicated_server and self.server in disk_full_servers()

		if doc.is_dedicated_server:
			doc.next_allowed_dedicated_product_warranty_change_date = (
				get_next_allowed_dedicated_product_warranty_change_date(self.name)
			)
			doc.dedicated_server_warranty_limit = get_available_warranty_quota_for_server(self.server)
			doc.dedicated_server_price_usd = self.get_dedicated_server_price()

		doc.suspension_reason = (
			frappe.db.get_value("Site Activity", {"site": self.name, "action": "Suspend Site"}, "reason")
			if self.status == "Suspended"
			else None
		)
		doc.archival_details = self.get_archival_details() if self.status == "Archived" else None
		doc.communication_infos = self.get_communication_infos()
		if doc.owner == "Administrator":
			doc.signup_by = frappe.db.get_value("Account Request", doc.account_request, "email")

		if broken_domain_tls_certificate := frappe.db.get_value(
			"Site Domain", {"site": self.name, "status": "Broken"}, "tls_certificate"
		):
			doc.broken_domain_error, doc.tls_cert_retry_count = frappe.db.get_values(
				"TLS Certificate", broken_domain_tls_certificate, ("error", "retry_count")
			)[0]

		return doc

	def get_archival_details(self) -> dict | None:
		"""Who dropped the site, when, and why."""
		activity = frappe.db.get_value(
			"Site Activity",
			{"site": self.name, "action": "Archive"},
			["owner", "creation", "reason"],
			order_by="creation asc",  # a retried archive logs again; the first one holds the reason
			as_dict=True,
		)
		if not activity:
			return None

		return {
			# every scheduled archival runs as Administrator, which means nothing to a customer
			"archived_by": "Frappe Cloud" if activity.owner == "Administrator" else activity.owner,
			"archived_on": activity.creation,
			"reason": activity.reason,
		}

	def site_action(allowed_status: list[str], disallowed_message: str | dict[str, str] | None = None):
		def outer_wrapper(func):
			@wraps(func)
			def wrapper(inst, *args, **kwargs):
				user_type = frappe.session.data.user_type or frappe.get_cached_value(
					"User", frappe.session.user, "user_type"
				)
				if user_type == "System User":
					return func(inst, *args, **kwargs)
				if has_support_access(inst.doctype, inst.name):
					return func(inst, *args, **kwargs)

				status, creation_failed = frappe.get_value(
					inst.doctype, inst.name, ["status", "creation_failed"], for_update=True
				)
				action_name_refined = func.__name__.replace("_", " ")

				if status not in allowed_status:
					if disallowed_message and isinstance(disallowed_message, str):
						frappe.throw(disallowed_message)
					elif disallowed_message and status in disallowed_message:
						custom_message = disallowed_message[status]
						frappe.throw(custom_message)
					else:
						frappe.throw(
							f"Site is in {frappe.bold(status.lower())} state. Your site have to be active to {frappe.bold(action_name_refined)}."
						)

				check_allowed_actions(creation_failed, func.__name__, action_name_refined)

				return func(inst, *args, **kwargs)

			return wrapper

		return outer_wrapper

	def _get_site_name(self, subdomain: str):
		"""Get full site domain name given subdomain."""
		if not self.domain:
			self.domain = frappe.db.get_single_value("Press Settings", "domain")
		return f"{subdomain}.{self.domain}"

	def autoname(self):
		self.name = self._get_site_name(self.subdomain)

	@role_guard.action()
	def validate(self):
		if self.has_value_changed("subdomain"):
			self.validate_site_name()
		self.validate_bench()
		self.set_site_admin_password()
		self.validate_installed_apps()
		self.validate_host_name()
		self.validate_site_config()
		self.validate_auto_update_fields()
		self.validate_site_plan()
		self.validate_backup_times()

	def validate_dashboard_insert(self):
		from press.api.site import validate_group_for_new_site

		if self.group:
			validate_group_for_new_site(self.group)

	def before_insert(self):
		self.validate_remote_files_downloadable()
		if not self.bench and self.group:
			if self.server and not self.is_standby:
				self.set_bench_for_server()
			else:
				self.set_latest_bench()
		# initialize site.config based on plan
		self._update_configuration(self.get_plan_config(), save=False)
		self.sync_fc_team_config()

		if not self.setup_wizard_status_check_next_retry_on:
			self.setup_wizard_status_check_next_retry_on = now_datetime()

		if (
			self.server
			and frappe.get_value("Server", self.server, "enable_logical_replication_during_site_update")
			and frappe.db.count("Site", {"server": self.server, "status": ("!=", "Archived")}) >= 1
		):
			frappe.throw(
				"Logical replication is enabled for this server. You can only deploy a single site on the server."
			)

	def validate_site_name(self):
		validate_subdomain(self.subdomain)

	def set_site_admin_password(self):
		# set site.admin_password if doesn't exist
		if not self.admin_password:
			self.admin_password = frappe.generate_hash(length=16)

	def validate_bench(self):
		if (
			self.status not in ("Broken", "Archived")
			and frappe.db.get_value("Bench", self.bench, "status", for_update=True) == "Archived"
		):
			frappe.throw(
				f"Bench {self.bench} is in an inactive state. Please <a style='text-decoration: underline;' href='https://docs.frappe.io/cloud/benches/create-new'>deploy a new bench</a> to perform these actions or reach out to the support team for help with 'Broken' bench."
			)

		bench_group = frappe.db.get_value("Bench", self.bench, "group")
		if bench_group != self.group:
			frappe.throw(
				f"{self.name} does not seem to belong to Bench release group <b>{bench_group}</b>. Please <a style='text-decoration: underline;' href='https://docs.frappe.io/cloud/sites/creating-a-new-site'>create a site</a> on the bench group <b>{self.group}</b>."
			)

		bench_server = frappe.db.get_value("Bench", self.bench, "server")
		if bench_server != self.server:
			frappe.throw(
				f"{self.name}'s bench group server {bench_server} is not the same as site server {self.server}. Please create a site on the server {self.server} from the Server's dashboard."
			)

	def validate_installed_apps(self):
		# validate apps to be installed on site
		bench_apps: Table[BenchApp] = frappe.get_doc("Bench", self.bench).apps
		for app in self.apps:
			if not find(bench_apps, lambda x: x.app == app.app):
				frappe.throw(
					f"App {app.app} is not available on Bench {self.bench}. Please <a href='https://docs.frappe.io/cloud/installing-an-app#bench-group'> add {app.app} to Bench Group</a> and trigger a new deploy."
				)

		if self.apps[0].app != "frappe":
			frappe.throw("First app to be installed on site must be frappe.")  # nosemgrep

		site_apps = [app.app for app in self.apps]
		if len(site_apps) != len(set(site_apps)):
			duplicates = sorted({app for app in site_apps if site_apps.count(app) > 1})
			frappe.throw(
				f"These apps are listed more than once: {', '.join(duplicates)}. Each app can only be installed once — please remove the duplicates."
			)

		# Install apps in the same order as bench
		if self.is_new():
			self.sort_apps(bench_apps)

	def sort_apps(self, bench_apps: Table[BenchApp]):
		bench_app_names = [app.app for app in bench_apps]
		self.apps.sort(key=lambda x: bench_app_names.index(x.app))
		for idx, app in enumerate(self.apps):
			app.idx = idx + 1

	def validate_host_name(self):
		# set or update site.host_name
		if self.is_new():
			self.host_name = self.name
			self._update_configuration({"host_name": f"https://{self.host_name}"}, save=False)
		elif self.has_value_changed("host_name"):
			self._validate_host_name()

	def validate_site_config(self):
		# update site._keys_removed_in_last_update value
		old_keys = json.loads(self.config)
		new_keys = [x.key for x in self.configuration]
		self._keys_removed_in_last_update = json.dumps([x for x in old_keys if x not in new_keys])

		# generate site.config from site.configuration
		self.update_config_preview()

		# create an agent request if config has been updated
		# if not self.is_new() and self.has_value_changed("config"):
		# Agent(self.server).update_site_config(self)

	def validate_auto_update_fields(self):
		# Validate day of month
		if not (1 <= self.update_on_day_of_month <= 31):
			frappe.throw("Day of the month must be between 1 and 31 (included)!")  # nosemgrep
		# If site is on public bench, don't allow to disable auto updates
		if self.skip_auto_updates and self.is_group_public:
			frappe.throw(
				f"Auto updates can't be disabled for sites on public benches! Please move to a <a class='underline' href='{PRIVATE_BENCH_DOC}'>private bench</a>."
			)

	def validate_site_plan(self):  # noqa: C901
		if self.is_new() and not getattr(self, "subscription_plan", None) and not is_system_user():
			# a site without a plan gets no subscription and is never billed
			frappe.throw("Please select a plan for the site.")  # nosemgrep
		if hasattr(self, "subscription_plan") and self.subscription_plan:
			"""
			If `release_groups` in site plan is empty, then site can be deployed in any release group.
			Otherwise, site can only be deployed in the clusters mentioned in the release groups.
			"""
			release_groups = frappe.db.get_all(
				"Site Plan Release Group",
				pluck="release_group",
				filters={
					"parenttype": "Site Plan",
					"parentfield": "release_groups",
					"parent": self.subscription_plan,
				},
			)
			clusters = frappe.db.get_all("Bench", pluck="cluster", filters={"group": ("in", release_groups)})
			is_valid = len(clusters) == 0 or self.cluster in clusters
			if not is_valid:
				frappe.throw(
					f"In {self.subscription_plan}, you can't deploy site in {self.cluster} cluster. Please choose another plan or a cluster available within your plan {self.subscription_plan} for server creation."
				)

			"""
			If `allowed_apps` in site plan is empty, then site can be deployed with any apps.
			Otherwise, site can only be deployed with the apps mentioned in the site plan.
			"""
			allowed_apps = frappe.db.get_all(
				"Site Plan Allowed App",
				pluck="app",
				filters={
					"parenttype": "Site Plan",
					"parentfield": "allowed_apps",
					"parent": self.subscription_plan,
				},
			)
			if allowed_apps:
				selected_apps = [app.app for app in self.apps]

				for app in selected_apps:
					if app not in allowed_apps:
						frappe.throw(
							f"In {self.subscription_plan}, you can't deploy site with {app} app. Please upgrade your plan accordingly."
						)

			plan = frappe.db.get_value(
				"Site Plan",
				self.subscription_plan,
				["dedicated_server_plan", "price_inr", "price_usd", "is_trial_plan"],
				as_dict=True,
			)
			is_site_on_public_server = frappe.db.get_value("Server", self.server, "public")

			# Don't allow free plan for non-system users
			if not is_system_user():
				is_plan_free = (plan.price_inr == 0 or plan.price_usd == 0) and not (
					plan.dedicated_server_plan or plan.is_trial_plan
				)
				if is_plan_free:
					frappe.throw("You can't select a free plan!")  # nosemgrep

			chosen_plan = self.subscription_plan
			# If site is on public server, don't allow unlimited plans
			if is_site_on_public_server and plan.dedicated_server_plan:
				self.subscription_plan = get_cheapest_private_bench_plan(self.cluster)

			# If site is on dedicated server, set unlimited plan
			elif not plan.dedicated_server_plan and not is_site_on_public_server:
				self.subscription_plan = frappe.db.get_value(
					"Site Plan",
					{
						"dedicated_server_plan": 1,
						"document_type": "Site",
						"support_included": 0,
					},
				)

			if self.subscription_plan != chosen_plan:
				# before_insert wrote the config from the chosen plan
				self._update_configuration(self.get_plan_config(), save=False)
				self.update_config_preview()

	def validate_backup_times(self):
		if self.schedule_logical_backup_at_custom_time and len(self.logical_backup_times) == 0:
			frappe.throw(
				"You are trying to enable logical backup schedule at custom time, but you have not set any backup times for it."  # nosemgrep
			)

		if self.schedule_physical_backup_at_custom_time and len(self.physical_backup_times) == 0:
			frappe.throw(
				"You are trying to enable physical backup schedule at custom time, but you have not set any backup times for it."  # nosemgrep
			)

		selected_backup_hours = [
			(frappe.utils.get_time(x.backup_time).hour) for x in self.logical_backup_times
		] + [(frappe.utils.get_time(x.backup_time).hour) for x in self.physical_backup_times]

		backup_hours = set()
		for h in selected_backup_hours:
			if h not in backup_hours:
				backup_hours.add(h)
			else:
				frappe.throw(
					f"Multiple backups have been scheduled at following hour {h}:00:00. Please configure the newer custom backup hours to a different time of the day."
				)

	@dashboard_whitelist()
	@safe_for_readers
	def get_backup_schedule(self) -> dict:
		"""Times are on the server's clock, same as the scheduler reads them."""
		return {
			"custom": bool(self.schedule_logical_backup_at_custom_time),
			"times": self.backup_times(),
			"can_set_time": self.plan_allows_backup_schedule(),
			"can_set_offsite": self.offsite_backups_available(),
			"offsite": not self.skip_offsite_backups,
		}

	def backup_times(self) -> list[str]:
		return sorted(
			frappe.utils.get_time(row.backup_time).strftime("%H:%M") for row in self.logical_backup_times
		)

	@dashboard_whitelist()
	@site_action(["Active"])
	def update_backup_schedule(self, time: str | None = KEEP_BACKUP_TIME, offsite: bool | None = None):
		"""Write both controls of the Backup Schedule dialog in one save.

		One request for each control would race. The save below writes back every
		field it read, and that undoes the change the other request made.

		Leave `time` out to keep the schedule. The dialog leaves it out for a site
		that shows no time control, where `None` would read as "back to default".
		Leave `offsite` out to keep the switch as it is, so that a caller that only
		moves the time cannot turn offsite backups back on.
		"""
		changed = []
		if offsite is not None:
			changed.append(self.set_offsite_backups(offsite))
		if time is not KEEP_BACKUP_TIME:
			changed.append(self.set_backup_time(time))
		if any(changed):
			self.save()

	def set_backup_time(self, time: str | None) -> bool:
		"""Move the site's backups to a time of its own. No time means back to the default schedule.

		One time a day, because each extra time is one more backup we pay for. We
		set up more times than that for a site ourselves. Logical only, because
		physical backups deactivate the site while they run.
		"""
		if self.backup_times() == ([time] if time else []):
			return False

		self.validate_backup_schedule_is_editable()
		self.logical_backup_times = []
		if time:
			self.append("logical_backup_times", {"backup_time": parse_backup_time(time)})
		self.schedule_logical_backup_at_custom_time = bool(time)
		return True

	def set_offsite_backups(self, offsite: bool) -> bool:
		"""Off leaves the backup on the server, where the bench deletes it within a day.

		A backup that runs for an archive or a migration still goes offsite,
		because a restore needs it.
		"""
		skip = not offsite
		if bool(self.skip_offsite_backups) == skip:
			return False

		if offsite and not self.offsite_backups_available():
			frappe.throw(
				"This site takes no offsite backups. Change to a plan that includes them, then turn them on again."
			)
		self.skip_offsite_backups = skip
		return True

	def validate_backup_schedule_is_editable(self):
		if not self.plan_allows_backup_schedule():
			frappe.throw(
				"Your plan does not come with a backup schedule you can set. Change to a plan of USD 25 or more to select a backup time."
			)
		if len(self.logical_backup_times) > 1:
			frappe.throw("We set up the backup times of your site. Write to support to change them.")

	def get_scheduled_version_upgrade(self) -> dict | None:
		"""The next scheduled Version Upgrade, so the dashboard can show it before it starts"""
		upgrade = frappe.db.get_value(
			"Version Upgrade",
			{"site": self.name, "status": "Scheduled"},
			["scheduled_time", "destination_group"],
			as_dict=True,
			order_by="scheduled_time asc",
		)
		if upgrade:
			upgrade.version = frappe.db.get_value("Release Group", upgrade.destination_group, "version")
		return upgrade

	def plan_allows_backup_schedule(self) -> bool:
		"""Entry-level plans stay on the default schedule.

		Enterprise plans are priced at 0 and negotiated off the ladder, so the
		cutoff only rules out the public plans under it. Offsite backups keep the
		trial plans out, which are priced at 0 as well.
		"""
		if not self.plan:
			return False
		plan = frappe.get_cached_doc("Site Plan", self.plan)
		if not plan.offsite_backups:
			return False
		return plan.price_usd == 0 or plan.price_usd >= MINIMUM_BACKUP_SCHEDULE_PLAN_PRICE_USD

	def offsite_backups_available(self) -> bool:
		"""Whether the scheduler would send this site offsite, if it has not turned it off.

		The scheduler drops a site by its subscription plan, not by `plan`, and a
		site with no subscription keeps its offsite backups. Read the same rows,
		or the dashboard hides the switch from sites that do take offsite backups.
		"""
		plans = frappe.get_all(
			"Subscription", {"document_type": "Site", "document_name": self.name}, pluck="plan"
		)
		return all(frappe.get_cached_value("Site Plan", plan, "offsite_backups") for plan in plans if plan)

	def on_update(self):
		if self.status == "Active" and self.has_value_changed("host_name"):
			self.update_site_config({"host_name": f"https://{self.host_name}"})
			self._update_redirects_for_all_site_domains()
			frappe.db.set_value("Site Domain", self.host_name, "redirect_to_primary", False)

		self.update_subscription()

		if self.has_value_changed("team"):
			frappe.db.set_value("Site Domain", {"site": self.name}, "team", self.team)
			# Enqueued, not inline: sync_fc_team_config saves the site, which from within
			# on_update would re-enter it and re-run its unguarded effects.
			frappe.enqueue_doc(
				"Site",
				self.name,
				"sync_fc_team_config",
				create_agent_job=True,
				enqueue_after_commit=True,
				queue="short",
			)

		if self.status not in [
			"Pending",
			"Archived",
			"Suspended",
		] and (self.has_value_changed("subdomain") or self.has_value_changed("domain")):
			self.rename(self._get_site_name(self.subdomain))

		if self.has_value_changed("status"):
			create_site_status_update_webhook_event(self.name)

		if self.has_value_changed("status") and self.status == "Active":
			self.generate_saas_communication_secret(create_agent_job=True)

	def generate_saas_communication_secret(self, create_agent_job=False, save=True):
		if self.saas_communication_secret:
			return None

		# Ensure site isn't owned by Administrator
		if not self.team:
			return None

		if frappe.get_value("Team", self.team, "user") == "Administrator":
			return None

		self.saas_communication_secret = frappe.generate_hash(length=32)
		config = {
			"fc_communication_secret": self.saas_communication_secret,
		}
		if create_agent_job:
			return self.update_site_config(config)

		self._update_configuration(config=config, save=save)
		return None

	def sync_fc_team_config(self, create_agent_job: bool = False):
		"""Keep the fc_team site config in step with the owning team.

		Pulse tags every event with `team` from this key, so it must follow the site
		for its whole life — initial provisioning, a standby site being claimed, and
		ownership transfers — not just be stamped once. Idempotent (skips when already
		current) and skipped for Administrator-owned sites, which have no FC team.

		`create_agent_job` pushes the change to a running site; the creation path leaves
		it False so the key rides along in the new-site payload instead of a second job.
		"""
		if not self.team or frappe.get_value("Team", self.team, "user") == "Administrator":
			return None
		if self.get_config_value_for_key("fc_team") == self.team:
			return None
		if create_agent_job:
			return self.update_site_config({"fc_team": self.team})
		self._update_configuration({"fc_team": self.team}, save=False)
		return None

	def rename_upstream(self, new_name: str):
		proxy_server = frappe.db.get_value("Server", self.server, "proxy_server")
		agent = Agent(proxy_server, server_type="Proxy Server")
		site_domains = frappe.get_all(
			"Site Domain", {"site": self.name, "name": ("!=", self.name)}, pluck="name"
		)
		agent.rename_upstream_site(self.server, self, new_name, site_domains)

	def set_apps(self, apps: list):
		self.apps = []
		bench_apps = frappe.get_doc("Bench", self.bench).apps
		for app in apps:
			if not find(bench_apps, lambda x: x.app == app):
				continue
			self.append("apps", {"app": app})
		self.save()

	@frappe.whitelist()
	def sync_apps(self):
		agent = Agent(self.server)
		apps_list = agent.get_site_apps(site=self)
		self.set_apps(apps_list)

	@frappe.whitelist()
	def retry_rename(self):
		"""Retry rename with current subdomain"""
		if self.name != self._get_site_name(self.subdomain):
			self.rename(self._get_site_name(self.subdomain))
		else:
			frappe.throw("Please choose a different subdomain")  # nosemgrep

	@frappe.whitelist()
	def retry_archive(self):
		"""Retry archive with subdomain+domain name of site"""
		site_name = self.subdomain + "." + self.domain
		if frappe.db.exists("Site", {"name": site_name, "bench": self.bench}):
			frappe.throw(f"Another site already exists in {self.bench} with name: {site_name}.")  # nosemgrep
		self.archive(site_name=site_name, reason="Retry Archive")

	def check_duplicate_site(self):
		if frappe.db.exists(
			"Site",
			{
				"subdomain": self.subdomain,
				"domain": self.domain,
				"status": ("!=", "Archived"),
				"name": ("!=", self.name),
			},
		):
			frappe.throw(
				"Site with same subdomain is taken and unavailable. Please use a different subdomain."
			)

	def rename(self, new_name: str):
		self.check_duplicate_site()
		create_dns_record(doc=self, record_name=self._get_site_name(self.subdomain))
		agent = Agent(self.server)
		agent.rename_site(self, new_name)
		self.rename_upstream(new_name)
		self.status = "Pending"
		self.save()

		try:
			# remove old dns record from route53 after rename
			proxy_server = frappe.get_value("Server", self.server, "proxy_server")
			self.remove_dns_record(proxy_server)
		except Exception:
			log_error("Failed to remove old site from Route53 DNS records.")

	def update_config_preview(self):
		"""Regenerates site.config on each site.validate from the site.configuration child table data"""
		new_config = {}

		# Update from site.configuration
		for row in self.configuration:
			# update internal flag from master
			row.internal = frappe.db.get_value("Site Config Key", row.key, "internal")
			key_type = row.type or row.get_type()
			row.type = key_type

			if key_type == "Number":
				key_value = decode_number_config_value(row.value)
			elif key_type == "Boolean":
				key_value = (
					row.value if isinstance(row.value, bool) else bool(sbool(json.loads(cstr(row.value))))
				)
			elif key_type == "JSON":
				"""
				Handle the old value for the `allow_cors` key
				Previously it was of string type, now it is a JSON object.
				"""
				if row.key == "allow_cors" and not is_list(row.value):
					row.value = json.dumps([row.value])
				key_value = decode_json_config_value(row.key, row.value)
			else:
				key_value = row.value

			new_config[row.key] = key_value

		self.config = json.dumps(new_config, indent=4)

	def install_marketplace_conf(self, app: str, plan: str | None = None):
		if plan:
			subscription = MarketplaceAppPlan.create_marketplace_app_subscription(
				self.name, app, plan, self.team
			)
		else:
			subscription = create_free_app_subscription(app, self.name)

		# Marketplace apps authenticate to the Marketplace Developer API with a per-site
		# secret read from their own site_config as `sk_<app>`. The secret lives on the
		# Subscription doc; push it to the running site so the key reaches the bench.
		# `update_site_config` (not `_update_configuration`) is required because the site
		# is already live and arbitrary config changes are not propagated on save.
		# A free app without a free plan yields no subscription, so there's nothing to push.
		if subscription:
			self.update_site_config({f"sk_{subscription.document_name}": subscription.secret_key})

		marketplace_app_hook(app=app, site=self, op="install")

	def uninstall_marketplace_conf(self, app: str):
		marketplace_app_hook(app=app, site=self, op="uninstall")

		# disable marketplace plan if it exists
		marketplace_app_name = frappe.db.get_value("Marketplace App", {"app": app})
		app_subscription = frappe.db.exists(
			"Subscription",
			{
				"team": self.team,
				"site": self.name,
				"document_type": "Marketplace App",
				"document_name": marketplace_app_name,
			},
		)
		if marketplace_app_name and app_subscription:
			frappe.db.set_value("Subscription", app_subscription, "enabled", 0)

	def check_marketplace_app_installable(self, plan: str | None = None):
		if not plan:
			return
		if (
			not frappe.db.get_value("Marketplace App Plan", plan, "price_usd") <= 0
			and not frappe.local.team().can_install_paid_apps()
		):
			frappe.throw(
				"You cannot install a Paid app on Free Credits. Please buy credits before trying to install again."
			)

			# TODO: check if app is available and can be installed

	@dashboard_whitelist()
	@site_action(["Active"])
	@action_guard(SiteActions.ManageApps)
	def install_app(self, app: str, plan: str | None = None) -> str | None:
		self.check_marketplace_app_installable(plan)

		if find(self.apps, lambda x: x.app == app):
			return None

		bench_apps = frappe.get_doc("Bench", self.bench).apps
		if not find(bench_apps, lambda x: x.app == app):
			frappe.throw(_("App {0} is not available on the bench of this site").format(app))

		agent = Agent(self.server)
		job = agent.install_app_site(self, app)
		log_site_activity(self.name, "Install App", app, job.name)
		self.status = "Pending"
		self.save()
		self.install_marketplace_conf(app, plan)

		return job.name

	@dashboard_whitelist()
	@site_action(["Active"])
	@action_guard(SiteActions.ManageApps)
	def uninstall_app(self, app: str, create_offsite_backup: bool = False, feedback: str = "") -> str:
		from press.marketplace.doctype.marketplace_app_feedback.marketplace_app_feedback import (
			collect_app_uninstall_feedback,
		)

		if not find(self.apps, lambda x: x.app == app):
			frappe.throw(_("App {0} is not installed on this site").format(app))

		collect_app_uninstall_feedback(app, feedback, self.name)
		agent = Agent(self.server)
		job = agent.uninstall_app_site(self, app, create_offsite_backup)

		log_site_activity(self.name, "Uninstall App", app, job.name)

		self.uninstall_marketplace_conf(app)
		self.status = "Pending"
		self.save()

		return job.name

	def _create_default_site_domain(self):
		"""Create Site Domain with Site name."""
		return frappe.get_doc(
			{
				"doctype": "Site Domain",
				"site": self.name,
				"domain": self.name,
				"status": "Active",
				"retry_count": 0,
				"dns_type": "CNAME",
			}
		).insert(ignore_if_duplicate=True)

	def after_insert(self):
		if hasattr(self, "subscription_plan") and self.subscription_plan:
			# create subscription
			self.create_subscription(self.subscription_plan)
			self.reload()

		if hasattr(self, "app_plans") and self.app_plans:
			for app, plan in self.app_plans.items():
				MarketplaceAppPlan.create_marketplace_app_subscription(
					self.name, app, plan["name"], self.team, True
				)

		# log activity
		log_site_activity(self.name, "Create")
		self._create_default_site_domain()
		role_guard.creation.grant(self, frappe.session.user, self.team)
		create_dns_record(self, record_name=self._get_site_name(self.subdomain))
		self.create_agent_request()

		if hasattr(self, "share_details_consent") and self.share_details_consent:
			# create partner lead
			frappe.get_doc(
				doctype="Site Partner Lead",
				team=self.team,
				site=self.name,
				created_on=frappe.utils.now_datetime(),
			).insert(ignore_permissions=True)

		create_site_status_update_webhook_event(self.name)

	def remove_dns_record(self, proxy_server: str):
		"""Remove dns record of site pointing to proxy."""
		if self.status != "Archived":
			self._create_default_site_domain()
		domains = frappe.db.get_all(
			"Site Domain", filters={"site": self.name}, fields=["domain"], pluck="domain"
		)
		for domain in domains:
			root_domain = domain.split(".", 1)[1]
			if bool(frappe.db.exists("Root Domain", root_domain)):
				_change_dns_record(
					method="DELETE",
					domain=frappe.get_doc("Root Domain", root_domain),
					proxy_server=proxy_server,
					record_name=domain,
				)

	def is_this_version_or_above(self, version: int) -> bool:
		group: ReleaseGroup = frappe.get_cached_doc("Release Group", self.group)
		return group.is_this_version_or_above(version)

	def is_streaming_backup_supported(self) -> bool:
		"""Whether the agent may stream this site's offsite backups straight to S3.

		Requires the server to enable streaming, the site to not have opted
		out, and the site's frappe version to be recent enough.
		"""
		if self.disable_streaming_backups:
			return False
		if not frappe.get_cached_value("Server", self.server, "stream_backups"):
			return False
		return self.is_this_version_or_above(STREAMING_BACKUP_REQUIREMENTS["minimum_frappe_version"])

	@property
	def restore_space_required_on_app(self):
		db_size, public_size, private_size = (
			frappe.get_doc("Remote File", file_name).size if file_name else 0
			for file_name in (
				self.remote_database_file,
				self.remote_public_file,
				self.remote_private_file,
			)
		)
		return self.get_restore_space_required_on_app(
			db_file_size=db_size, public_file_size=public_size, private_file_size=private_size
		)

	@property
	def restore_space_required_on_db(self):
		if not self.remote_database_file:
			return 0
		db_size = frappe.get_doc("Remote File", self.remote_database_file).size
		return self.get_restore_space_required_on_db(db_file_size=db_size)

	def get_restore_space_required_on_app(
		self, db_file_size: int = 0, public_file_size: int = 0, private_file_size: int = 0
	) -> int:
		space_for_download = db_file_size + public_file_size + private_file_size
		space_for_extracted_files = (
			(0 if self.is_this_version_or_above(14) else (8 * db_file_size))
			+ public_file_size
			+ private_file_size
		)  # 8 times db size for extraction; estimated
		return space_for_download + space_for_extracted_files

	def get_restore_space_required_on_db(self, db_file_size: int = 0) -> int:
		"""Returns the space required on the database server for restoration."""
		return 8 * db_file_size * 2  # double for binlogs

	def check_and_increase_disk(
		self, server: "BaseServer", space_required: int, no_increase=False, purpose="create site"
	):
		mountpoint = server.guess_data_disk_mountpoint()
		free_space = server.free_space(mountpoint)
		if (diff := free_space - space_required) <= 0:
			msg = f"Insufficient estimated space on {DOCTYPE_SERVER_TYPE_MAP[server.doctype]} server to {purpose}. Required: {human_readable(space_required)}, Available: {human_readable(free_space)} (Need {human_readable(abs(diff))} more)."
			if server.public and not no_increase:
				self.try_increasing_disk(server, mountpoint, diff, msg)
			else:
				frappe.throw(msg, InsufficientSpaceOnServer)  # nosemgrep

	def try_increasing_disk(self, server: "BaseServer", mountpoint: str, diff: int, err_msg: str):
		try:
			diff = abs(diff)
			server.calculated_increase_disk_size(
				mountpoint=mountpoint, additional=math.ceil(diff / 1024 / 1024 / 1024)
			)
		except VolumeResizeLimitError:
			frappe.throw(
				f"{err_msg} Please wait {fmt_timedelta(server.time_to_wait_before_updating_volume)} before trying again.",  # nosemgrep
				InsufficientSpaceOnServer,
			)

	@property
	def backup_space_required_on_app(self) -> int:
		"""Returns the space required on the app server for backup."""
		db_size, public_size, private_size = (
			frappe.get_doc("Remote File", file_name).size if file_name else 0
			for file_name in (
				self.remote_database_file,
				self.remote_public_file,
				self.remote_private_file,
			)
		)
		return db_size + public_size + private_size

	def check_space_on_server_for_backup(self):
		provider = frappe.get_value("Cluster", self.cluster, "cloud_provider")
		app: "Server" = frappe.get_doc("Server", self.server)
		no_increase = True
		if app.auto_increase_storage or (app.public and provider in ["AWS EC2", "OCI"]):
			no_increase = False
		self.check_and_increase_disk(
			app, self.backup_space_required_on_app, no_increase=no_increase, purpose="backup site"
		)

	def db_server_restore_space(
		self, app: Server, db: DatabaseServer, db_required: int, app_required: int
	) -> int:
		"""Disk space the database server needs for a restore.

		On a unified server the app and database share one disk, so the database
		server's disk must also accommodate the app-side restore files.
		"""
		if db.private_ip == app.private_ip:
			return db_required + app_required
		return db_required

	def check_space_on_server_for_restore(self):
		app: Server = frappe.get_doc("Server", self.server)
		self.check_and_increase_disk(app, self.restore_space_required_on_app)

		if app.database_server:
			db: DatabaseServer = frappe.get_doc("Database Server", app.database_server)
			space_required = self.db_server_restore_space(
				app, db, self.restore_space_required_on_db, self.restore_space_required_on_app
			)
			self.check_and_increase_disk(db, space_required)

	def create_agent_request(self):
		agent = Agent(self.server)
		if self.remote_database_file:
			agent.new_site_from_backup(self, skip_failing_patches=self.skip_failing_patches)
		else:
			"""
			If the site is creating for saas / product trial purpose,
			Create a system user with password at the time of site creation.

			If `ignore_additional_system_user_creation` is set, don't create additional system user
			"""
			if (self.standby_for) and not self.is_standby:
				user_details = self.get_user_details()
				if self.flags.get("ignore_additional_system_user_creation", False):
					user_details = None
				self.flags.new_site_agent_job_name = agent.new_site(self, create_user=user_details).name
			else:
				self.flags.new_site_agent_job_name = agent.new_site(self).name

		server = frappe.get_all("Server", filters={"name": self.server}, fields=["proxy_server"], limit=1)[0]

		agent = Agent(server.proxy_server, server_type="Proxy Server")
		agent.new_upstream_file(server=self.server, site=self.name)

	@dashboard_whitelist()
	@site_action(["Active", "Broken", "Inactive"])
	def reinstall(self):
		agent = Agent(self.server)
		job = agent.reinstall_site(self)
		log_site_activity(self.name, "Reinstall", job=job.name)
		self.status = "Pending"
		self.save()
		return job.name

	@dashboard_whitelist()
	@site_action(["Active", "Broken", "Inactive"])
	def migrate(self, skip_failing_patches: bool = False):
		self.check_fatal_site_update()
		agent = Agent(self.server)
		activate = True
		if self.status in ("Inactive", "Suspended"):
			activate = False
			self.status_before_update = self.status
		elif self.status == "Broken" and self.status_before_update in (
			"Inactive",
			"Suspended",
		):
			activate = False
		job = agent.migrate_site(self, skip_failing_patches=skip_failing_patches, activate=activate)
		log_site_activity(self.name, "Migrate", job=job.name)
		self.status = "Pending"
		self.save()
		return job.name

	@frappe.whitelist()
	@safe_for_readers
	def last_migrate_failed(self):
		"""Returns `True` if the last site update's(`Migrate` deploy type) migrate site job step failed, `False` otherwise"""

		site_update = frappe.get_all(
			"Site Update",
			filters={"site": self.name},
			fields=["status", "update_job", "deploy_type"],
			limit=1,
			order_by="creation desc",
		)

		if not (site_update and site_update[0].deploy_type == "Migrate"):
			return False
		site_update = site_update[0]

		if site_update.status == "Recovered":
			migrate_site_step = frappe.get_all(
				"Agent Job Step",
				filters={
					"step_name": "Migrate Site",
					"agent_job": site_update.update_job,
				},
				fields=["status"],
				limit=1,
			)

			if migrate_site_step and migrate_site_step[0].status == "Failure":
				return True

		return False

	def fetch_running_restore_tables_job(self) -> str | None:
		return frappe.db.exists(
			"Agent Job",
			{
				"site": self.name,
				"job_type": "Restore Site Tables",
				"status": ["in", ["Undelivered", "Running", "Pending"]],
			},
		)

	@dashboard_whitelist()
	def restore_tables(self, force: bool = False):
		"""Restore the tables the failed update's recovery could not restore.

		``force`` skips the checks that are judgement calls, for a system user who can
		see more than the checks can. It never skips the concurrent-restore check, nor
		the check that a table dump exists.
		"""
		# Lock the site until this request commits. The dashboard and the desk both reach
		# this method, and two restores against one database would corrupt it.
		frappe.db.get_value("Site", self.name, "name", for_update=True)
		if job := self.fetch_running_restore_tables_job():
			frappe.throw(
				f"Table restore {job} is already running on this site. Wait for it to finish, "
				"then reload the page."
			)
		self.validate_fatal_update_has_a_table_dump()
		if not (force and is_system_user()):
			self.validate_table_restore()
		if not self.status_before_update:
			self.status_before_update = self.status
		agent = Agent(self.server)
		job = agent.restore_site_tables(self)
		self.status = "Pending"
		self.save()
		return job.name

	def validate_fatal_update_has_a_table_dump(self):
		"""Refuse a restore that has no dump to read. Force does not skip this check.

		Only a logical backup of a migrate update makes the table dump that this restore
		reads. A pull update takes no backup at all. A physical update restores from a
		snapshot, and its site stays on the destination bench. The restore finds nothing.
		A success then activates the site and clears the fatal update.
		"""
		fatal_site_update = frappe.db.get_value("Site", self.name, "fatal_site_update")
		if not fatal_site_update:
			return
		update = frappe.db.get_value(
			"Site Update", fatal_site_update, ["backup_type", "deploy_type"], as_dict=True
		)
		if update.deploy_type != "Migrate":
			frappe.throw(
				f"Update {fatal_site_update} did not migrate the site, so it took no backup. "
				"A table restore has nothing to read. Restore this site from a backup instead."
			)
		if update.backup_type != "Logical":
			frappe.throw(
				f"Update {fatal_site_update} used a {update.backup_type} backup. A "
				f"{update.backup_type} backup makes no table dump, so a table restore has "
				"nothing to read. Recover this site from its snapshot instead."
			)

	def validate_table_restore(self):
		fatal_site_update = frappe.db.get_value("Site", self.name, "fatal_site_update")
		if not fatal_site_update:
			frappe.throw(
				"This site has no failed update to recover from. Its tables are already "
				"restored, or it was never broken by an update. Reload the page to see "
				"the current state of the site."
			)
		# A newer update has moved the site on; its tables are not the ones to restore.
		latest_update = frappe.db.get_value(
			"Site Update", {"site": self.name}, "name", order_by="creation desc"
		)
		if latest_update != fatal_site_update:
			frappe.throw(
				f"Site Update {latest_update} ran after the failed one, so the backup no longer "
				"matches this site. Restore the site from a backup instead."
			)
		# The restore only has one shot. Without metrics we cannot tell the database is up,
		# so refuse and let the operator retry once the server reports itself again.
		database_server = frappe.get_doc("Database Server", self.database_server_name)
		if not database_server.is_mariadb_up():
			frappe.throw("The database server is not up. Wait for it to come back, then try again.")
		# Out of maintenance mode means someone activated the site by hand, and it may
		# hold data that a restore would overwrite.
		if not self.is_in_maintenance_mode():
			frappe.throw(
				"This site is out of maintenance mode, so it may already be active. A table "
				"restore would overwrite its current data. If the site is still broken, "
				"contact support."
			)

	def is_in_maintenance_mode(self) -> bool:
		"""Read the live site config. A ping cannot tell: read-only maintenance answers it."""
		config = Agent(self.server).get_site_info(self)["config"]
		return bool(config.get("maintenance_mode"))

	@property
	def database_size(self) -> int:
		"""Latest known database size in MB (not bytes — see Site Usage's README), or 0."""
		return (
			frappe.db.get_value("Site Usage", {"site": self.name}, "database", order_by="creation desc") or 0
		)

	def set_max_statement_time(self, seconds: int, synchronously: bool = True) -> None:
		"""Set ``max_statement_time`` — a dynamic MariaDB variable, so no restart.

		Set ``synchronously`` when the next step depends on the new value being live.
		"""
		database_server = frappe.get_doc("Database Server", self.database_server_name)
		database_server.add_or_update_mariadb_variable(
			"max_statement_time",
			"value_str",
			str(seconds),
			update_variables_synchronously=synchronously,
		)

	def increase_max_statement_time(self, increment: int = STATEMENT_TIME_INCREMENT) -> tuple[int, int]:
		"""Increase ``max_statement_time`` by ``increment``; returns ``(old, new)`` seconds."""
		database_server = frappe.get_doc("Database Server", self.database_server_name)
		current_timeout = database_server.get_mariadb_variable_value("max_statement_time")
		current_timeout = int(float(current_timeout)) if current_timeout else DEFAULT_MAX_STATEMENT_TIME
		if not current_timeout:
			# 0 means no limit — increasing would impose one. Leave the server unlimited.
			return current_timeout, current_timeout
		new_timeout = current_timeout + increment
		self.set_max_statement_time(new_timeout)
		return current_timeout, new_timeout

	@dashboard_whitelist()
	def clear_site_cache(self):
		agent = Agent(self.server)
		job = agent.clear_site_cache(self)

		log_site_activity(self.name, "Clear Cache", job=job.name)

	@dashboard_whitelist()
	@site_action(["Active", "Broken", "Inactive"])
	def rotate_database_password(self):
		if not self.can_rotate_secrets():
			frappe.throw(
				"Only team admins can change the database password. Ask your team owner or an admin to do it.",
				frappe.PermissionError,
			)
		self.validate_no_password_rotation_in_progress()
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"_rotate_database_password",
			queue="long",
			timeout=1200,
			job_id=f"rotate_database_password:{self.name}",
			deduplicate=True,
		)

	def can_rotate_secrets(self) -> bool:
		if SECRET_ROTATION_ROLES.intersection(frappe.get_roles()):
			return True
		# Employees can switch into any team, so the current team alone doesn't make them a member
		if is_outside_employee(self.team) or self.team != get_current_team():
			return False
		return not role_guard.is_restricted()

	@dashboard_whitelist()
	@site_action(["Active", "Broken", "Inactive"])
	def rotate_encryption_key(self, reset_login_secrets: bool = False) -> dict:
		self.check_can_change_encryption_key()
		saved_secrets = SavedSecrets(self)
		# Read once, before anything can wait for a lock, so the list can't expire or change on the way
		checklist = saved_secrets.get_cached_checklist()
		if reset_login_secrets:
			saved_secrets.check_list_is_ready(checklist)
		# Lock the site until this request commits, so only one rotation can start
		status = frappe.db.get_value("Site", self.name, "status", for_update=True)
		if status not in ("Active", "Broken", "Inactive"):
			frappe.throw(f"The encryption key can't be changed while the site is {status.lower()}.")

		rotation = frappe.get_doc({"doctype": "Site Encryption Key Rotation", "site": self.name})
		rotation.insert(ignore_permissions=True)
		checklist_saved = saved_secrets.save_checklist(rotation.name, checklist)
		reason = "Change encryption key"
		if reset_login_secrets:
			reason += ", and reset API secrets and two-factor login"
		self.status_before_update = status
		self.status = "Pending"
		self.save()
		log_site_activity(self.name, "Update Configuration", reason=reason, job=rotation.agent_job)
		if reset_login_secrets:
			# Last, because press can't undo it if a later step fails. The job is sent after the commit,
			# so an error here also stops the key change.
			saved_secrets.reset_login_secrets()
		return {"job": rotation.agent_job, "checklist_saved": checklist_saved}

	@dashboard_whitelist()
	@site_action(["Active", "Broken", "Inactive"])
	def request_password_reset_code(self) -> dict:
		self.check_can_reset_user_passwords()
		return ConfirmationCode(frappe.session.user, self.name).request("reset all user passwords")

	@dashboard_whitelist()
	@site_action(["Active", "Broken", "Inactive"])
	def reset_user_passwords(self, verification_code: str | None = None):
		self.check_can_reset_user_passwords()
		ConfirmationCode(frappe.session.user, self.name).check(verification_code)
		# Sessions are also kept in the cache
		job = Agent(self.server).clear_site_cache(self, clear_sessions=True)
		log_site_activity(self.name, "Update Configuration", reason="Reset all user passwords", job=job.name)
		# Last, because press can't undo it. The job is sent after the commit, so an error here stops it too.
		SavedSecrets(self).reset_user_passwords()

	@dashboard_whitelist()
	@site_action(["Active", "Broken", "Inactive"])
	def require_two_factor_login(self, everyone: bool = False):
		if not self.can_rotate_secrets():
			frappe.throw(
				"Only team admins can turn on two-factor login. Ask your team owner or an admin to do it.",
				frappe.PermissionError,
			)
		# The site keeps its system settings in the cache. The job is sent after the commit.
		job = Agent(self.server).clear_site_cache(self)
		who = "everyone" if everyone else "System Managers"
		log_site_activity(
			self.name, "Update Configuration", reason=f"Require two-factor login for {who}", job=job.name
		)
		TwoFactorLogin(self).turn_on(everyone)

	@dashboard_whitelist()
	def read_saved_secrets(self):
		self.check_can_change_encryption_key()
		SavedSecrets(self).start_reading()

	def _read_saved_secrets(self):
		SavedSecrets(self).read()

	@dashboard_whitelist()
	def get_saved_secrets(self) -> dict:
		self.check_can_change_encryption_key()
		return SavedSecrets(self).get_preview()

	@dashboard_whitelist()
	def download_saved_secrets(self, job: str | None = None) -> dict:
		self.check_can_change_encryption_key()
		return SavedSecrets(self).get_checklist(job)

	def after_rename(self, old: str, new: str, merge: bool = False):
		from press.press.doctype.site_encryption_key_rotation.site_encryption_key_rotation import rename_site

		rename_site(old, new)

	def check_can_reset_user_passwords(self):
		if not self.can_rotate_secrets():
			frappe.throw(
				"Only team admins can reset all user passwords. Ask your team owner or an admin to do it.",
				frappe.PermissionError,
			)

	def check_can_change_encryption_key(self):
		if not self.can_rotate_secrets():
			frappe.throw(
				"Only team admins can change the encryption key. Ask your team owner or an admin to do it.",
				frappe.PermissionError,
			)

	def validate_no_password_rotation_in_progress(self):
		# An older rotation's job delivered after a newer one would set a stale password
		if frappe.db.exists(
			"Agent Job",
			{
				"job_type": "Update Site Configuration",
				"site": self.name,
				"status": ("not in", ("Success", "Failure", "Delivery Failure")),
				"request_data": ("like", '%"db_password"%'),
			},
		):
			frappe.throw(
				"A database password change is still running for this site. Please try again after it finishes."
			)

	def _rotate_database_password(self):
		self.validate_no_password_rotation_in_progress()
		config = self.fetch_info()["config"]
		db_user = config.get("db_user") or config["db_name"]
		# It comes from the site's own config, so allow only a plain name
		if not re.fullmatch(r"[A-Za-z0-9_.-]+", db_user):
			frappe.throw("The database user in the site config isn't valid.")
		password = frappe.generate_hash(length=32)

		# The bench's database server is the one in its db_host, so the one the site connects to
		database_server_name = frappe.db.get_value("Bench", self.bench, "database_server")
		if not database_server_name:
			frappe.throw(
				"This site's bench has no database server that press manages. Change the password on its database service instead."
			)
		database_server = frappe.get_doc("Database Server", database_server_name)
		ansible = Ansible(
			playbook="mariadb_change_site_password.yml",
			server=database_server,
			user=database_server.ssh_user or "root",
			port=database_server.ssh_port or 22,
			variables={
				"db_user": db_user,
				"db_password": password,
				"current_password_hash": mariadb_password_hash(config["db_password"]),
			},
		)
		play = ansible.run()
		if play.status != "Success":
			frappe.throw(f"Couldn't change the database password. See Ansible Play {play.name}")

		job = self.update_site_config_without_deduplication({"db_password": password})
		log_site_activity(self.name, "Update Configuration", reason="Change database password", job=job.name)

	def update_site_config_without_deduplication(self, config: dict) -> AgentJob:
		# Reusing a pending config job would drop a rotated secret
		return Agent(self.server).create_agent_job(
			"Update Site Configuration",
			f"benches/{self.bench}/sites/{self.name}/config",
			{"config": config, "remove": []},
			bench=self.bench,
			site=self.name,
			deduplicate=False,
		)

	@frappe.whitelist()
	def rotate_saas_communication_secret(self):
		frappe.only_for(["System Manager", "Press Support L1", "Press Support Engineer"], message=True)
		self.validate_communication_secret_can_rotate()
		self.saas_communication_secret = frappe.generate_hash(length=32)
		config = {"fc_communication_secret": self.saas_communication_secret}
		self._update_configuration(config)
		job = self.update_site_config_without_deduplication(config)
		# Tokens made with the old secret would keep working until they expire
		frappe.db.delete("Site Access Token", {"site": self.name})
		log_site_activity(
			self.name, "Update Configuration", reason="Rotate communication secret", job=job.name
		)

	def validate_communication_secret_can_rotate(self):
		if self.status not in ("Active", "Inactive", "Broken", "Suspended"):
			frappe.throw(
				f"This site is {self.status.lower()}. Rotate the communication secret after the site is active."
			)
		# Every full config update carries the secret, so a pending one would put the old secret back
		if frappe.db.exists(
			"Agent Job",
			{
				"job_type": "Update Site Configuration",
				"site": self.name,
				"status": ("not in", ("Success", "Failure", "Delivery Failure")),
				"request_data": ("like", '%"fc_communication_secret"%'),
			},
		):
			frappe.throw(
				"A site configuration update is still running for this site. Please try again after it finishes."
			)

	@dashboard_whitelist()
	@site_action(["Active", "Broken", "Inactive"])
	def restore_site(self, skip_failing_patches=False, backup_encryption_key: str | None = None):
		self.validate_restorer()
		if (
			self.remote_database_file
			and not frappe.get_doc("Remote File", self.remote_database_file).exists()
		):
			raise Exception(f"Remote File {self.remote_database_file} is unavailable on S3")

		if self.remote_config_file and not frappe.get_doc("Remote File", self.remote_config_file).exists():
			raise Exception(f"Remote File {self.remote_config_file} is unavailable on S3")

		agent = Agent(self.server)
		job = agent.restore_site(
			self, skip_failing_patches=skip_failing_patches, backup_encryption_key=backup_encryption_key
		)
		log_site_activity(self.name, "Restore", job=job.name)
		self.status = "Pending"
		self.save()
		return job.name

	def validate_restorer(self):
		"""Only those who can download a backup can restore a site from it."""
		self.validate_backup_access()
		self.validate_remote_files_downloadable()

	def validate_remote_files_downloadable(self):
		from press.press.doctype.remote_file.remote_file import validate_files_downloadable

		validate_files_downloadable(
			[
				self.remote_database_file,
				self.remote_public_file,
				self.remote_private_file,
				self.remote_config_file,
			]
		)

	def validate_backup_access(self):
		if is_outside_employee(self.team):
			frappe.throw(
				"Employees cannot restore or copy a site that belongs to another team.",
				frappe.PermissionError,
			)

	@dashboard_whitelist()
	@site_action(["Active", "Broken", "Inactive"])
	def restore_site_from_physical_backup(self, backup: str):
		self.validate_backup_access()
		if frappe.db.get_single_value("Press Settings", "disable_physical_backup"):
			frappe.throw(
				"Currently, Physical Backup & Restoration is disabled system wide. Please try again later."
			)

		frappe.db.set_value("Site", self.name, "status", "Pending")
		# fetch database_name if not available
		if not self.database_name:
			self.sync_info()
			self.reload()

		doc = frappe.get_doc(
			{
				"doctype": "Physical Backup Restoration",
				"site": self.name,
				"status": "Pending",
				"site_backup": backup,
				"source_database": self.database_name,
				"destination_database": self.database_name,
				"destination_server": frappe.get_value("Server", self.server, "database_server"),
				"deactivate_site_during_restoration": True,
				"restore_specific_tables": False,
				"tables_to_restore": "[]",
			}
		)
		doc.insert(ignore_permissions=True)
		doc.execute()

	@dashboard_whitelist()
	@site_action(["Active", "Broken", "Inactive"])
	def restore_site_from_files(
		self, files, skip_failing_patches=False, backup_encryption_key: str | None = None
	):
		from press.press.doctype.remote_file.remote_file import validate_files_belong_to_team

		validate_files_belong_to_team(files, self.team)
		self.remote_database_file = files["database"]
		self.remote_public_file = files["public"]
		self.remote_private_file = files["private"]
		self.remote_config_file = files.get("config", "")
		self.save()
		self.reload()
		return self.restore_site(
			skip_failing_patches=skip_failing_patches, backup_encryption_key=backup_encryption_key
		)

	@frappe.whitelist()
	def physical_backup(self, for_site_update: bool = False):
		return self.backup(physical=True, for_site_update=for_site_update)

	@dashboard_whitelist()
	def schedule_backup(self, with_files=False, physical=False):
		"""
		This function meant to be called from dashboard only
		Allow only few params which can be passed to backup(....) function
		"""
		if physical and not self.allow_physical_backup_by_user:
			frappe.throw(_("Physical backup is not enabled for this site. Please reach out to support."))

		if physical and frappe.db.get_single_value("Press Settings", "disable_physical_backup"):
			frappe.throw(_("Physical backup is disabled system wide. Please try again later."))
		# Site deactivation required only for physical backup
		return self.backup(with_files=with_files, physical=physical, deactivate_site_during_backup=physical)

	@frappe.whitelist()
	def backup(
		self,
		with_files=False,
		offsite=False,
		force=False,
		physical=False,
		for_site_update: bool = False,
		deactivate_site_during_backup: bool = False,
	):
		if (
			self.status == "Suspended"
			and frappe.db.count(
				"Site Backup",
				filters=dict(
					site=self.name,
					status="Success",
					creation=(">=", get_suspended_time(self.name)),
				),
			)
			> 3
		):
			frappe.throw("You cannot take more than 3 backups after site suspension")  # nosemgrep

		return frappe.get_doc(
			{
				"doctype": "Site Backup",
				"site": self.name,
				"with_files": with_files,
				"offsite": offsite,
				"force": force,
				"physical": physical,
				"for_site_update": for_site_update,
				"deactivate_site_during_backup": deactivate_site_during_backup,
			}
		).insert()

	@dashboard_whitelist()
	def get_backup_download_link(self, backup, file):
		from botocore.exceptions import ClientError

		from press.press.doctype.remote_file.remote_file import BACKUP_FILE_KEYS, RemoteFile

		if file not in BACKUP_FILE_KEYS:
			frappe.throw("Invalid file type")  # nosemgrep

		try:
			remote_file = frappe.db.get_value(
				"Site Backup",
				{"name": backup, "site": self.name},
				f"remote_{file}_file",
			)
			return RemoteFile("Remote File", remote_file).get_download_link()
		except ClientError:
			log_error(title="Offsite Backup Response Exception")

	def site_migration_scheduled(self):
		return frappe.db.get_value(
			"Site Migration", {"site": self.name, "status": "Scheduled"}, "scheduled_time"
		)

	def site_update_scheduled(self):
		return frappe.db.get_value(
			"Site Update", {"site": self.name, "status": "Scheduled"}, "scheduled_time"
		)

	def get_ongoing_backup_jobs(self) -> list[str]:
		return frappe.get_all(
			"Agent Job",
			filters={
				"site": self.name,
				"job_type": "Backup Site",
				"status": ("in", ["Undelivered", "Pending", "Running"]),
			},
			pluck="name",
		)

	def cancel_ongoing_backups(self):
		for name in self.get_ongoing_backup_jobs():
			job: AgentJob = frappe.get_doc("Agent Job", name)
			job.cancel_and_mark_cancelled("A site update was started")

	def is_migrate_running(self) -> bool:
		return bool(
			frappe.db.exists(
				"Agent Job",
				{
					"site": self.name,
					"job_type": "Update Site Migrate",
					"status": ("in", ["Undelivered", "Pending", "Running"]),
				},
			)
		)

	def check_move_scheduled(self):
		if time := self.site_migration_scheduled():
			frappe.throw(f"Site Migration is scheduled for {self.name} at {time}")  # nosemgrep
		if time := self.site_update_scheduled():
			frappe.throw(f"Site Update is scheduled for {self.name} at {time}")  # nosemgrep

	def ready_for_move(self):
		if self.status in TRANSITORY_STATES:
			frappe.throw(
				f"Site is in {self.status} state. Please wait till the site status is 'Active'.",
				SiteUnderMaintenance,
			)
		elif self.status == "Archived":
			frappe.throw("The site has already been archived. Cannot move this site.", SiteAlreadyArchived)
		self.check_move_scheduled()

		self.status_before_update = self.status
		self.status = "Pending"
		self.save()

	def check_fatal_site_update(self):
		if self.fatal_site_update:
			frappe.throw(
				"Site has encountered a fatal error during last update. Please open a ticket on our <a href='https://support.frappe.io' class='underline'> support portal </a> with the error details to resolve the issue.",
			)

	@dashboard_whitelist()
	@site_action(["Active", "Inactive", "Suspended", "Broken"])
	def schedule_update(
		self,
		skip_failing_patches: bool = False,
		skip_backups: bool = False,
		physical_backup: bool = False,
		scheduled_time: str | None = None,
		cancel_ongoing_backups: bool = False,
	):
		log_site_activity(self.name, "Update")

		doc = frappe.get_doc(
			{
				"doctype": "Site Update",
				"site": self.name,
				"backup_type": "Physical" if physical_backup else "Logical",
				"skipped_failing_patches": skip_failing_patches,
				"skipped_backups": skip_backups,
				"status": "Scheduled" if scheduled_time else "Pending",
				"scheduled_time": scheduled_time,
			}
		)
		doc.flags.cancel_ongoing_backups = cancel_ongoing_backups
		doc.insert()
		return doc.name

	@dashboard_whitelist()
	def edit_scheduled_update(
		self,
		name,
		skip_failing_patches: bool = False,
		skip_backups: bool = False,
		scheduled_time: str | None = None,
	):
		doc = frappe.get_doc("Site Update", name)
		doc.skipped_failing_patches = skip_failing_patches
		doc.skipped_backups = skip_backups
		doc.scheduled_time = scheduled_time
		doc.save()
		return doc.name

	@dashboard_whitelist()
	def cancel_scheduled_update(self, site_update: str):
		try:
			if (
				_status := frappe.db.get_value(
					"Site Update", site_update, "status", for_update=True, wait=False
				)
			) != "Scheduled":
				frappe.throw(
					f"Cannot cancel a Site Update with status {_status}. Please wait for the site update to complete."
				)

		except (frappe.QueryTimeoutError, frappe.QueryDeadlockError):
			frappe.throw("The update is probably underway. Please reload/refresh to get the latest status.")

		# used document api for applying doc permissions
		doc = frappe.get_doc("Site Update", site_update)
		doc.status = "Cancelled"
		doc.save()

	def validate_move_destination(self, group: str | None, server: str | None):
		from press.api.site import validate_group_for_new_site, validate_own_server

		if group and group != self.group:
			validate_group_for_new_site(group)
		if server and server != self.server and not frappe.db.get_value("Server", server, "public"):
			validate_own_server(server)

	@dashboard_whitelist()
	def create_migration_plan(  # noqa: C901
		self,
		type: Literal[
			"Move Site To Different Server / Bench",
			"Move Site To Different Region",
			"Move Site To Another Shared Server",
		],
		group: str | None = None,
		server: str | None = None,
		new_group_name: str | None = None,
		skip_failing_patches: bool = False,
		scheduled_time: str | None = None,
		cluster: str | None = None,
	) -> str:
		if scheduled_time:
			try:
				scheduled_time = get_datetime(scheduled_time)
			except Exception as e:
				frappe.throw(
					f"Invalid scheduled time format: {e}. Please select an appropriate time format to schedule."
				)

			if scheduled_time and scheduled_time < get_datetime():
				frappe.throw("Scheduled time must be in the future. Please provide a valid scheduled time.")

		doc = None
		if type == "Move Site To Different Server / Bench":
			if group and new_group_name:
				frappe.throw(
					"Please provide either of group or new group name. Move site would not work if both of them are provided."
				)

			self.validate_move_destination(group, server)

			if not server:
				# Server choice might not be provided in case
				# user wants to move site to Shared Server
				if frappe.get_value("Server", self.server, "public"):
					# Don't change the server if the site is already on public server
					server = self.server
				else:
					# Pick the public server in the same cluster
					public_server = frappe.db.get_all(
						"Server",
						{"use_for_new_benches": 1, "status": "Active", "cluster": self.cluster},
						pluck="name",
						limit=1,
					)
					if not public_server:
						frappe.throw(
							"No public server available in the cluster to move the site. Please choose another cluster with public bench available to move this site."
						)
					server = public_server[0]

			doc = frappe.get_doc(
				{
					"doctype": "Site Action",
					"site": self.name,
					"action_type": type,
					"arguments": json.dumps(
						{
							"destination_server": server or self.server,
							"destination_release_group": group,
							"new_release_group_name": new_group_name,
							"skip_failing_patches": skip_failing_patches,
						}
					),
					"scheduled_time": scheduled_time,
				}
			).insert()
		elif type == "Move Site To Another Shared Server":
			# Refuse before the action exists, so a blocked move leaves nothing behind
			self.validate_shared_server_move_cooldown()
			doc = frappe.get_doc(
				{
					"doctype": "Site Action",
					"site": self.name,
					"action_type": type,
					"arguments": json.dumps(
						{
							"destination_server": server,
							"skip_failing_patches": skip_failing_patches,
						}
					),
					"scheduled_time": scheduled_time,
				}
			).insert()
		elif type == "Move Site To Different Region":
			doc = frappe.get_doc(
				{
					"doctype": "Site Action",
					"site": self.name,
					"action_type": type,
					"arguments": json.dumps(
						{
							"cluster": cluster,
							"skip_failing_patches": skip_failing_patches,
						}
					),
					"scheduled_time": scheduled_time,
				}
			).insert()

		assert doc is not None, "Invalid migration plan type"
		return doc.name

	@frappe.whitelist()
	def move_to_group(self, group, skip_failing_patches=False, skip_backups=False):
		log_site_activity(self.name, "Update")

		return frappe.get_doc(
			{
				"doctype": "Site Update",
				"site": self.name,
				"destination_group": group,
				"skipped_failing_patches": skip_failing_patches,
				"skipped_backups": skip_backups,
				"ignore_past_failures": True,
			}
		).insert()

	@frappe.whitelist()
	def move_to_bench(self, bench, deactivate=True, skip_failing_patches=False):
		frappe.only_for(["System Manager", "Press Support Engineer"])
		self.ready_for_move()

		if bench == self.bench:
			frappe.throw(
				"Site is already on the selected bench. Please select another bench if you want to move the site to another bench."
			)

		agent = Agent(self.server)
		job = agent.move_site_to_bench(self, bench, deactivate, skip_failing_patches)
		log_site_activity(self.name, "Update", job=job.name)

		return job

	@property
	def has_domain_with_a_record(self) -> bool:
		return bool(
			frappe.db.exists("Site Domain", {"site": self.name, "dns_type": "A", "domain": ("!=", self.name)})
		)

	def inbound_ip_in_cluster(self, cluster: str) -> str | None:
		"""IP the site's custom domains must point to once it moves to this cluster"""
		server = frappe.db.get_value(
			"Bench", {"group": self.group, "cluster": cluster, "status": "Active"}, "server"
		)
		return get_inbound_ip(server) if server else None

	def change_region(
		self, cluster: str, scheduled_time: str | None = None, skip_failing_patches: bool = False
	):
		group = frappe.db.get_value("Site", self.name, "group")
		bench_vals = frappe.db.get_value(
			"Bench", {"group": group, "cluster": cluster, "status": "Active"}, ["name", "server"]
		)

		if bench_vals is None:
			frappe.throw(f"Bench {group} does not have an existing deploy in {cluster}")

		bench, server = bench_vals

		site_migration = frappe.get_doc(
			{
				"doctype": "Site Migration",
				"site": self.name,
				"destination_group": group,
				"destination_bench": bench,
				"destination_server": server,
				"destination_cluster": cluster,
				"scheduled_time": scheduled_time,
				"skip_failing_patches": skip_failing_patches,
			}
		).insert()

		if not scheduled_time:
			site_migration.start()

		return site_migration

	@property
	def serves_requests_before_update(self) -> bool:
		"""A broken site still serves requests, so an update must not leave it in maintenance mode."""
		return self.status_before_update in ("Active", "Broken")

	@property
	def unsuspend_after_update(self) -> bool:
		"""The suspension was lifted while an update or a move was running on the site."""
		return self.status_before_update == "Suspended" and not self.suspended_at

	def reset_previous_status(self, fix_broken=False):
		if self.status == "Archived":
			return
		if self.unsuspend_after_update:
			self.status_before_update = None
			self.lift_suspension("Suspension lifted during a site update")
			return
		self.status = self.status_before_update
		self.status_before_update = None
		if not self.status or (self.status == "Broken" and fix_broken):
			status_map = {402: "Suspended", 503: "Inactive"}
			try:
				response = requests.get(f"https://{self.name}")
				self.status = status_map.get(response.status_code, "Active")
			except Exception:
				log_error("Site Status Fetch Error", site=self.name)
		self.save()

	@frappe.whitelist()
	@site_action(["Active", "Inactive", "Suspended", "Broken"])
	def update_without_backup(self):
		log_site_activity(self.name, "Update")

		frappe.get_doc(
			{
				"doctype": "Site Update",
				"site": self.name,
				"skipped_backups": 1,
			}
		).insert()

	@dashboard_whitelist()
	@site_action(["Active"])
	def add_domain(self, domain):
		domain = domain.lower().strip(".")
		if d := get_matching_domain(domain):
			frappe.throw(
				f"Cannot add {d} domain as it is a system reserved domain. Please use a different domain for your site."
			)
		response = check_dns_cname_a(self.name, domain)
		if response["matched"]:
			if frappe.db.exists("Site Domain", {"domain": domain}):
				frappe.throw(
					f"The domain {frappe.bold(domain)} is unavailable. Please use a different domain."
				)

			log_site_activity(self.name, "Add Domain")
			frappe.get_doc(
				{
					"doctype": "Site Domain",
					"status": "Pending",
					"site": self.name,
					"domain": domain,
					"dns_type": response["type"],
					"dns_response": json.dumps(response, indent=4, default=str),
				}
			).insert()

	def add_domain_for_product_site(self, domain):
		domain = domain.lower().strip(".")
		log_site_activity(self.name, "Add Domain")
		create_dns_record(doc=self, record_name=domain)
		site_domain = frappe.get_doc(
			{
				"doctype": "Site Domain",
				"status": "Pending",
				"site": self.name,
				"domain": domain,
				"dns_type": "CNAME",
			}
		).insert(ignore_if_duplicate=True)
		return site_domain.flags.get("add_domain_to_upstream_job")

	@frappe.whitelist()
	def create_dns_record(self):
		self._create_default_site_domain()
		domains = frappe.db.get_all(
			"Site Domain", filters={"site": self.name}, fields=["domain"], pluck="domain"
		)
		for domain in domains:
			if bool(frappe.db.exists("Root Domain", domain.split(".", 1)[1])):
				create_dns_record(doc=self, record_name=domain)

	@frappe.whitelist()
	def update_dns_record(self, value):
		domain = frappe.get_doc("Root Domain", self.domain)
		record_name = self._get_site_name(self.subdomain)
		_change_dns_record("UPSERT", domain, value, record_name)

	def get_config_value_for_key(self, key: str) -> Any:
		"""
		Get site config value configuration child table for given key.

		:returns: None if key not in config.
		"""
		row = find(self.configuration, lambda x: x.key == key)
		if not row:
			return None
		# Only the structured types are JSON-encoded; a String or Password row holds its value raw
		if isinstance(row.value, str) and (row.type or row.get_type()) in ("Number", "Boolean", "JSON"):
			return json.loads(row.value)
		return row.value

	def add_domain_to_config(self, domain: str):
		domains = set(self.get_config_value_for_key("domains") or [])
		domains.add(domain)
		self._update_configuration({"domains": list(domains)})
		agent = Agent(self.server)
		return agent.add_domain(self, domain)

	def remove_domain_from_config(self, domain):
		domains = set(self.get_config_value_for_key("domains") or [])
		if domain not in domains:
			return
		domains.discard(domain)
		self._update_configuration({"domains": list(domains)})
		agent = Agent(self.server)
		agent.remove_domain(self, domain)

	@dashboard_whitelist()
	@site_action(["Active"])
	def remove_domain(self, domain):
		if domain == self.name:
			frappe.throw("Cannot delete default site_domain")  # nosemgrep
		site_domain = frappe.get_all("Site Domain", filters={"site": self.name, "domain": domain})[0]
		frappe.delete_doc("Site Domain", site_domain.name)

	def retry_add_domain(self, domain):
		if check_dns_cname_a(self.name, domain)["matched"]:
			site_domain = frappe.get_all(
				"Site Domain",
				filters={
					"site": self.name,
					"domain": domain,
					"status": ("!=", "Active"),
					"retry_count": ("<=", 5),
				},
			)[0]
			site_domain = frappe.get_doc("Site Domain", site_domain.name)
			site_domain.retry()

	def _check_if_domain_belongs_to_site(self, domain: str):
		if not frappe.db.exists({"doctype": "Site Domain", "site": self.name, "domain": domain}):
			frappe.throw(
				msg=f"Site Domain {domain} for site {self.name} does not exist. Please verify your domain.",
				exc=frappe.exceptions.LinkValidationError,
			)

	def _check_if_domain_is_active(self, domain: str):
		status = frappe.get_value("Site Domain", domain, "status")
		if status != "Active":
			frappe.throw(
				msg="Only active domains can be primary.", exc=frappe.LinkValidationError
			)  # nosemgrep

	def _validate_host_name(self):
		"""Perform checks for primary domain."""
		self._check_if_domain_belongs_to_site(self.host_name)
		self._check_if_domain_is_active(self.host_name)

	@dashboard_whitelist()
	def set_host_name(self, domain: str):
		"""Set host_name/primary domain of site."""
		self.host_name = domain
		self.save()

	def _get_redirected_domains(self) -> list[str]:
		"""Get list of redirected site domains for site."""
		return frappe.get_all(
			"Site Domain",
			filters={"site": self.name, "redirect_to_primary": True},
			pluck="name",
		)

	def _update_redirects_for_all_site_domains(self):
		domains = self._get_redirected_domains()
		if domains:
			return self.set_redirects_in_proxy(domains)
		return None

	def _remove_redirects_for_all_site_domains(self):
		domains = self._get_redirected_domains()
		if domains:
			self.unset_redirects_in_proxy(domains)

	def set_redirects_in_proxy(self, domains: list[str]):
		target = str(self.host_name)
		if self.is_on_standalone:
			agent = Agent(self.server)
		else:
			proxy_server = frappe.db.get_value("Server", self.server, "proxy_server")
			agent = Agent(proxy_server, server_type="Proxy Server")
		return agent.setup_redirects(self.name, domains, target)

	def unset_redirects_in_proxy(self, domains: list[str]):
		if self.is_on_standalone:
			agent = Agent(self.server)
		else:
			proxy_server = frappe.db.get_value("Server", self.server, "proxy_server")
			agent = Agent(proxy_server, server_type="Proxy Server")
		agent.remove_redirects(self.name, domains)

	@dashboard_whitelist()
	def set_redirect(self, domain: str):
		"""Enable redirect to primary for domain."""
		self._check_if_domain_belongs_to_site(domain)
		site_domain: SiteDomain = frappe.get_doc("Site Domain", domain)
		site_domain.setup_redirect()

	@dashboard_whitelist()
	def unset_redirect(self, domain: str):
		"""Disable redirect to primary for domain."""
		self._check_if_domain_belongs_to_site(domain)
		site_domain: SiteDomain = frappe.get_doc("Site Domain", domain)
		site_domain.remove_redirect()

	@dashboard_whitelist()
	@site_action(["Active", "Broken", "Inactive", "Suspended"])
	def archive(self, site_name=None, reason=None, force=False, create_offsite_backup=True):
		agent = Agent(self.server)
		self.ready_for_move()
		job = agent.archive_site(self, site_name, force, create_offsite_backup)
		log_site_activity(self.name, "Archive", reason, job.name)

		server = frappe.get_all("Server", filters={"name": self.server}, fields=["proxy_server"], limit=1)[0]

		agent = Agent(server.proxy_server, server_type="Proxy Server")
		agent.remove_upstream_file(
			server=self.server,
			site=self.name,
			site_name=site_name,
		)

		self.db_set("host_name", None)
		self.disable_subscription()
		self.disable_marketplace_subscriptions()

		self.archive_site_database_users()

	@frappe.whitelist()
	def cleanup_after_archive(self):
		site_cleanup_after_archive(self.name)

	def delete_physical_backups(self):
		log_site_activity(self.name, "Drop Physical Backups")

		site_db_snapshots = frappe.get_all(
			"Site Backup",
			filters={
				"site": self.name,
				"physical": True,
				"files_availability": "Available",
				"for_site_update": False,
			},
			pluck="database_snapshot",
			order_by="creation desc",
		)

		for snapshot in site_db_snapshots:
			if is_resource_deletion_blocked():
				# delete_expired_snapshots deletes it after the block ends
				frappe.db.set_value("Virtual Disk Snapshot", snapshot, "expired", True)
				continue

			# Take lock on the row, because in case of Pending snapshot
			# the background sync job might cause timestamp mismatch error or version error
			frappe.get_doc("Virtual Disk Snapshot", snapshot, for_update=True).delete_snapshot()

	def unavail_bahrain_backups(self):
		"""
		Mark the files_availability of bahrain backups as Unavailable as they are facing issue with s3 and we don't want to delete the backups until the issue is resolved to proceed with archival"""

		remote_files = frappe.get_all(
			"Remote File",
			{"status": "Available", "bucket": "bahrain.backups.frappe.cloud", "site": self.name},
			pluck="name",
			distinct=True,  # to skip order_by; large table
		)
		if not remote_files:
			return

		fields = (
			"remote_database_file",
			"remote_public_file",
			"remote_private_file",
			"remote_config_file",
		)

		for field in fields:
			frappe.db.set_value(
				"Site Backup",
				{field: ("in", remote_files)},
				"files_availability",
				"Unavailable",
			)

	def delete_offsite_backups(self, keep_latest: bool = True):
		from press.press.doctype.remote_file.remote_file import (
			delete_remote_backup_objects,
		)
		from press.press.doctype.site_backup.site_backup import REMOTE_FILE_FIELDS

		if is_resource_deletion_blocked():
			return None

		log_site_activity(self.name, "Drop Offsite Backups")
		self.unavail_bahrain_backups()  # TODO remove this after bahrain issue is resolved at aws

		sites_remote_files: list[str] = []
		all_backups = frappe.get_all(
			"Site Backup",
			filters={
				"site": self.name,
				"offsite": True,
				"physical": False,
				"files_availability": "Available",
			},
			pluck="name",
			order_by="creation desc",
		)
		site_backups = all_backups[1:] if keep_latest else all_backups
		for backup_files in frappe.get_all(
			"Site Backup",
			filters={"name": ("in", site_backups)},
			fields=list(REMOTE_FILE_FIELDS),
			as_list=True,
			order_by="creation desc",
			ignore_ifnull=True,
		):
			sites_remote_files.extend(file for file in backup_files if file)

		if not sites_remote_files:
			return None

		frappe.db.set_value(
			"Site Backup",
			{"name": ("in", site_backups), "offsite": True},
			"files_availability",
			"Unavailable",
		)

		return delete_remote_backup_objects(sites_remote_files)

	@dashboard_whitelist()
	@team_guard.only_admin()
	def send_change_team_request(self, team_mail_id: str, reason: str):
		"""Send email to team to accept site transfer request"""
		request_transfer(self, team_mail_id, reason, title=self.host_name or self.name)

	@dashboard_whitelist()
	@team_guard.only_admin()
	def cancel_change_team_request(self):
		"""Withdraw the transfer request before the receiving team accepts it"""
		cancel_transfer_requests(self)

	@dashboard_whitelist()
	@site_action(["Active", "Broken"])
	def login_as_admin(self, reason=None):
		sid = self.login(reason=reason)
		return f"https://{self.host_name or self.name}/app?sid={sid}"

	@dashboard_whitelist()
	@site_action(["Active"])
	@action_guard(SiteActions.LoginAsAdmin)
	def login_as_team(self, reason=None):
		reason = f"Logged in as the team user. {reason or ''}".strip()
		log_site_activity(self.name, "Login as Administrator", reason=reason)
		return self.team_login_url()

	def team_login_url(self):
		"""Not whitelisted: the caller checks consent and logs the activity."""
		if self.additional_system_user_created:
			team_user = frappe.db.get_value("Team", self.team, "user")
			sid = self.get_login_sid(user=team_user)
			if self.standby_for_product and self.is_setup_wizard_complete():
				redirect_route = (
					frappe.db.get_value("Product Trial", self.standby_for_product, "redirect_to_after_login")
					or "/app"
				)
			else:
				redirect_route = "/app"
			return f"https://{self.host_name or self.name}{redirect_route}?sid={sid}"

		frappe.throw("No additional system user created for this site.")  # nosemgrep
		return None

	@site_action(["Active"])
	def login_as_user(self, user_email, reason=None):
		try:
			sid = self.get_login_sid(user=user_email)
			if self.standby_for_product:
				redirect_route = (
					frappe.db.get_value("Product Trial", self.standby_for_product, "redirect_to_after_login")
					or "/app"
				)
			else:
				redirect_route = "/app"
			return f"https://{self.host_name or self.name}{redirect_route}?sid={sid}"
		except Exception as e:
			frappe.throw(str(e))  # nosemgrep

	@frappe.whitelist()
	@action_guard(SiteActions.LoginAsAdmin)
	def login(self, reason=None):
		log_site_activity(self.name, "Login as Administrator", reason=reason)
		return self.get_login_sid()

	def create_user_with_team_info(self):
		team_user = frappe.db.get_value("Team", self.team, "user")
		user = frappe.get_doc("User", team_user)
		return self.create_user(user.email, user.first_name or "", user.last_name or "")

	def create_user(self, email, first_name, last_name, password=None):
		if self.additional_system_user_created:
			return None
		agent = Agent(self.server)
		return agent.create_user(self, email, first_name, last_name, password)

	@frappe.whitelist()
	def show_admin_password(self):
		frappe.only_for("System Manager")
		frappe.msgprint(self.get_password("admin_password"), title="Password", indicator="green")

	def get_connection_as_admin(self):
		password = get_decrypted_password("Site", self.name, "admin_password")
		return FrappeClient(f"https://{self.name}", "Administrator", password)

	def get_sid_from_agent(self, user: str) -> str | None:
		try:
			agent = Agent(self.server)
			return agent.get_site_sid(self, user)
		except requests.HTTPError as e:
			if "validate_ip_address" in str(e):
				frappe.throw(
					f"Login with {user}'s credentials is IP restricted. Please remove the same and try again.",
					frappe.ValidationError,
				)
			elif f"User {user} does not exist" in str(e):
				frappe.throw(f"User {user} does not exist in the site", frappe.ValidationError)  # nosemgrep
			elif "certificate has expired" in str(e):
				frappe.throw(
					f"SSL certificate for the {self.name} has expired. Please reach out to us at <a href='https://support.frappe.io/'>support.frappe.io</a> if it is not automatically generated in a few minutes.",
					frappe.ValidationError,
				)
			elif "no space left on device" in str(e):
				frappe.throw(
					"The site is unresponsive due to no storage left on the server. Please contact <a href='https://support.frappe.io/'>support.frappe.io</a>.",
					frappe.ValidationError,
				)
			elif frappe.db.exists(
				"Incident",
				{
					"server": self.server,
					"status": ("not in", ["Resolved", "Auto-Resolved", "Press-Resolved"]),
				},
			):
				frappe.throw(
					"Server appears to be unresponsive. Please try again in some time.",
					frappe.ValidationError,
				)
			else:
				raise e
		except AgentRequestSkippedException:
			frappe.throw(
				"Server is unresponsive. Please try again in some time.",
				frappe.ValidationError,
			)
		return None

	def get_login_sid(self, user: str = "Administrator"):
		sid = None
		if user == "Administrator":
			password = get_decrypted_password("Site", self.name, "admin_password")
			host = self.host_name or self.name
			response = requests.post(
				f"https://{host}/api/method/login",
				data={"usr": user, "pwd": password},
			)
			sid = response.cookies.get("sid")
		if not sid or sid == "Guest":
			sid = self.get_sid_from_agent(user)
		if not sid or sid == "Guest":
			frappe.throw(f"Could not login as {user}", frappe.ValidationError)  # nosemgrep
		return sid

	def fetch_info(self, database_only=False):
		agent = Agent(self.server)
		return agent.get_site_info(self, database_only=database_only)

	def get_disk_usages(self):
		try:
			last_usage = frappe.get_last_doc("Site Usage", {"site": self.name})
		except frappe.DoesNotExistError:
			return defaultdict(lambda: None)

		return {
			"database": last_usage.database,
			"database_free": last_usage.database_free,
			"backups": last_usage.backups,
			"public": last_usage.public,
			"private": last_usage.private,
			"creation": last_usage.creation,
		}

	def _sync_config_info(self, fetched_config: dict) -> bool:
		"""Update site doc config with the fetched_config values.

		:fetched_config: Generally data passed is the config part of the agent info response
		:returns: True if value has changed
		"""
		config = {
			key: fetched_config[key] for key in fetched_config if key not in get_client_blacklisted_keys()
		}
		new_config = {**json.loads(self.config or "{}"), **config}
		current_config = json.dumps(new_config, indent=4)

		if self.config != current_config:
			self._update_configuration(new_config, save=False)
			return True
		return False

	def _sync_database_usage(self, fetched_usage: dict):
		"""Record a Site Usage row, refreshing only the database size.

		Carries the last-known file sizes forward so a database-usage refresh
		doesn't trigger the expensive file-tree walk in the agent's get_usage.
		"""
		last = self.get_disk_usages()
		self._insert_site_usage(
			{
				"database": fetched_usage["database"],
				"database_free": fetched_usage.get("database_free", 0),
				"database_free_tables": fetched_usage.get("database_free_tables", []),
				"public": last["public"] or 0,
				"private": last["private"] or 0,
				"backups": last["backups"] or 0,
			}
		)

	def _sync_usage_info(self, fetched_usage: dict):
		"""Generate a Site Usage doc for the site using the fetched_usage data.

		:fetched_usage: Requires backups, database, public, private keys with Numeric values
		"""

		if isinstance(fetched_usage, list):
			for usage in fetched_usage:
				self._insert_site_usage(usage)
		else:
			self._insert_site_usage(fetched_usage)

	def _insert_site_usage(self, usage: dict):
		current_usages = self.get_disk_usages()
		site_usage_data = {
			"site": self.name,
			"backups": usage["backups"],
			"database": usage["database"],
			"database_free": usage.get("database_free", 0),
			"database_free_tables": json.dumps(usage.get("database_free_tables", []), indent=1),
			"public": usage["public"],
			"private": usage["private"],
		}

		same_as_last_usage = (
			current_usages["backups"] == site_usage_data["backups"]
			and current_usages["database"] == site_usage_data["database"]
			and current_usages["public"] == site_usage_data["public"]
			and current_usages["private"] == site_usage_data["private"]
			and current_usages["database_free"] == site_usage_data["private"]
		)

		if same_as_last_usage:
			return

		equivalent_site_time = None
		if usage.get("timestamp"):
			equivalent_site_time = convert_utc_to_user_timezone(
				dateutil.parser.parse(usage["timestamp"])
			).replace(tzinfo=None)
			if frappe.db.exists("Site Usage", {"site": self.name, "creation": equivalent_site_time}):
				return
			if current_usages["creation"] and equivalent_site_time < current_usages["creation"]:
				return

		site_usage = frappe.get_doc({"doctype": "Site Usage", **site_usage_data}).insert()

		if equivalent_site_time:
			site_usage.db_set("creation", equivalent_site_time)

	def _sync_timezone_info(self, timezone: str) -> bool:
		"""Update site doc timezone with the passed value of timezone.

		:timezone: Timezone passed in part of the agent info response
		:returns: True if value has changed
		"""
		# Validate timezone string
		# Empty string is fine, since we default to IST
		if timezone:
			try:
				pytz.timezone(timezone)
			except pytz.exceptions.UnknownTimeZoneError:
				return False

		if self.timezone != timezone:
			self.timezone = timezone
			return True
		return False

	def _sync_database_name(self, config):
		database_name = config.get("db_name")
		if self.database_name != database_name:
			self.database_name = database_name
			return True
		return False

	@frappe.whitelist()
	def sync_info(self, data=None, database_only: bool = False):
		"""Updates Site Usage, site.config and timezone details for site."""
		if not data:
			data = self.fetch_info(database_only=database_only)

		if not data:
			return

		if database_only:
			self._sync_database_usage(data["usage"])
			return

		fetched_usage = data["usage"]
		fetched_config = data["config"]
		fetched_timezone = data["timezone"]

		self._sync_usage_info(fetched_usage)
		to_save = self._sync_config_info(fetched_config)
		to_save |= self._sync_timezone_info(fetched_timezone)
		to_save |= self._sync_database_name(fetched_config)

		if to_save:
			self.save()

	def prefill_setup_wizard(self, system_settings_payload: dict, user_payload: dict):
		"""Prefill setup wizard with the given payload.

		:param payload: Payload to prefill setup wizard.
		"""
		if self.setup_wizard_complete or not system_settings_payload or not user_payload:
			return

		conn = self.get_connection_as_admin()
		method = "frappe.desk.page.setup_wizard.setup_wizard.initialize_system_settings_and_user"
		params = {"system_settings_data": system_settings_payload, "user_data": user_payload}
		conn.post_api(method, params)
		self.db_set("additional_system_user_created", 1)

	@dashboard_whitelist()
	def is_setup_wizard_complete(self):
		if self.setup_wizard_complete:
			return True

		sid = self.get_login_sid()
		conn = FrappeClient(f"https://{self.name}?sid={sid}")

		try:
			value = conn.get_value("System Settings", "setup_complete", "System Settings")
		except json.JSONDecodeError:
			# the proxy might be down or network failure
			# that's why the response is blank and get_value try to parse the json
			# and raise json.JSONDecodeError
			return False
		except Exception:
			if self.ping().status_code == requests.codes.ok:
				# Site is up but setup status fetch failed
				log_error("Fetching Setup Status Failed", doc=self)
			return False

		setup_complete = cint(value["setup_complete"])
		if not setup_complete:
			return False

		self.reload()
		self.setup_wizard_complete = 1

		self.team = (
			frappe.db.get_value(
				"Team",
				{"user": frappe.db.get_value("Account Request", self.account_request, "email")},
				"name",
			)
			if self.team == "Administrator"
			else self.team
		)

		self.save()

		return setup_complete

	def fetch_setup_wizard_complete_status(self):
		with suppress(Exception):
			# max retries = 18, backoff time = 10s, with exponential backoff it will try for 30 days
			if self.setup_wizard_status_check_retries >= 18:
				return
			is_completed = self.is_setup_wizard_complete()
			if not is_completed:
				self.setup_wizard_status_check_retries += 1
				exponential_backoff_duration = 10 * (2**self.setup_wizard_status_check_retries)
				self.setup_wizard_status_check_next_retry_on = add_to_date(
					now_datetime(), seconds=exponential_backoff_duration
				)
				self.save()

	@frappe.whitelist()
	def empty_creation_failed(self):
		"""Unblock site actions on a working site that a failed restore marked as failed"""
		self.db_set("creation_failed", None)

	@frappe.whitelist()
	def set_status_based_on_ping(self):
		if self.status in ("Active", "Archived", "Inactive", "Suspended"):
			return
		try:
			response = self.ping()
		except Exception:
			return
		else:
			if response.status_code == requests.codes.ok:
				self.status = "Active"
				self.save()

	def is_responsive(self):
		try:
			response = self.ping()
			if response.status_code != requests.codes.ok:
				return False
			if response.json().get("message") != "pong":
				return False
			return True
		except Exception:
			return False

	def ping(self):
		return requests.get(f"https://{self.name}/api/method/ping", timeout=5)

	def _set_configuration(self, config: list[dict]):
		"""Similar to _update_configuration but will replace full configuration at once
		This is necessary because when you update site config from the UI, you can update the key,
		update the value, remove the key. All of this can be handled by setting the full configuration at once.

		Args:
		config (list): List of dicts with key, value, and type
		"""
		sent_keys = {d["key"] for d in config if cstr(d.get("value")).strip()}
		# Maintain keys that aren't accessible to Dashboard user, and encryption keys that weren't sent
		kept_config = [
			x
			for x in self.configuration
			if x.key in get_client_blacklisted_keys() or (x.key in ENCRYPTION_KEYS and x.key not in sent_keys)
		]
		self.configuration = []

		for i, _config in enumerate(kept_config):
			_config.idx = i + 1
			self.configuration.append(_config)

		for d in config:
			d = frappe._dict(d)
			if isinstance(d.value, (dict, list)):
				value = json.dumps(d.value)
			else:
				value = d.value
			# Value is mandatory, skip None and empty strings
			if value is None or cstr(value).strip() == "":
				continue
			self.append("configuration", {"key": d.key, "value": value, "type": d.type})
		self.save()

	def _update_configuration(self, config, save=True):
		"""Updates site.configuration, runs site.save which updates site.config

		Args:
		config (dict): Python dict for any suitable frappe.conf
		"""
		existing_keys = {x.key: i for i, x in enumerate(self.configuration)}
		for key, value in config.items():
			_type = frappe.get_value("Site Config Key", {"key": key}, "type") or guess_type(value)
			converted_value = convert(value)
			if converted_value is None or cstr(converted_value).strip() == "":
				continue
			if key in existing_keys:
				self.configuration[existing_keys[key]].value = converted_value
				self.configuration[existing_keys[key]].type = _type
			else:
				self.append(
					"configuration",
					{"key": key, "value": converted_value, "type": _type},
				)

		if save:
			self.save()

	def set_encryption_keys(self, server_config: dict, save=True):
		"""Take the keys that are on the server. A config update with other keys would break saved passwords."""
		keys = {key: server_config[key] for key in ENCRYPTION_KEYS if server_config.get(key)}
		self._update_configuration(keys, save=save)

	def check_server_script_enabled_on_public_bench(self, key: str):
		if (
			key == "server_script_enabled"
			and self.is_group_public
			and self.is_this_version_or_above(SERVER_SCRIPT_DISABLED_VERSION)
		):
			frappe.throw(
				f"You <a class='underline' href='https://docs.frappe.io/cloud/enable-server-script'>cannot enable server scripts</a> on public benches. Please move to a <a class='underline' href='{PRIVATE_BENCH_DOC}'>private bench</a>."
			)

	def validate_encryption_key(self, config: dict | list[dict]):
		"""Check encryption_key only. Frappe uses backup_encryption_key as a passphrase, so any text works."""
		if isinstance(config, list):
			config = {d["key"]: d.get("value") for d in config}
		value = config.get("encryption_key")
		# A site that already has a bad key can still save its other config
		if not value or value == self.get_config_value_for_key("encryption_key"):
			return
		from cryptography.fernet import Fernet

		try:
			Fernet(value)
		except (ValueError, TypeError):
			frappe.throw(
				_(
					"This is not a valid encryption key. Please copy it exactly. Check <a href='https://docs.frappe.io/cloud/sites/migrate-an-existing-site#encryption-key' class='underline' target='_blank'>this document</a> if you have lost the encryption key."
				)
			)

	def disallow_developer_mode(self, key: str):
		if key == "developer_mode":
			frappe.throw(
				"You shouldn't enable developer mode on Frappe Cloud as your changes won't persist. Consider using a custom app instead. Read more <a href='https://docs.frappe.io/cloud/sites/site-config#why-cant-i-enable-developer-mode' class='underline' target='_blank'>here</a>."
			)

	@dashboard_whitelist()
	@site_action(["Active", "Broken"])
	def update_config(self, config=None):
		"""Updates site.configuration, meant for dashboard and API users"""
		if config is None:
			return
		# config = {"key1": value1, "key2": value2}
		config = frappe.parse_json(config)

		sanitized_config = {}
		for key, value in config.items():
			self.disallow_developer_mode(key)
			if key in get_client_blacklisted_keys():
				frappe.throw(
					_(f"The key <b>{key}</b> is blacklisted or internal and cannot be updated")
				)  # nosemgrep
			self.check_server_script_enabled_on_public_bench(key)

			_type = self._site_config_key_type(key, value)

			if _type == "Number":
				value = flt(value)
			elif _type == "Boolean":
				value = bool(sbool(value))
			elif _type == "JSON":
				value = parse_json_config_value(key, value)
			elif _type == "Password" and value == "*******":
				value = frappe.get_value("Site Config", {"key": key, "parent": self.name}, "value")
			sanitized_config[key] = value

		self.update_site_config(sanitized_config)

	def _site_config_key_type(self, key, value):
		if frappe.db.exists("Site Config Key", key):
			return frappe.db.get_value("Site Config Key", key, "type")

		if isinstance(value, dict | list):
			return "JSON"
		if isinstance(value, bool):
			return "Boolean"
		if isinstance(value, int | float):
			return "Number"
		return "String"

	@dashboard_whitelist()
	@site_action(["Active", "Broken"])
	def delete_config(self, key):
		"""Deletes a key from site configuration, meant for dashboard and API users"""
		if key in get_client_blacklisted_keys():
			return
		if key in ENCRYPTION_KEYS:
			frappe.throw(
				f"You can't delete <b>{key}</b>. The site needs it to read the data it has already encrypted."
			)

		updated_config = []
		for row in self.configuration:
			if row.key != key and not row.internal:
				updated_config.append({"key": row.key, "value": row.value, "type": row.type})

		# Do not return the agent job: it is internal
		self.update_site_config(updated_config)

	def delete_multiple_config(self, keys: list[str]):
		# relies on self._keys_removed_in_last_update in self.validate
		# used by https://frappecloud.com/app/marketplace-app/email_delivery_service
		config_list: list[dict] = []
		for row in self.configuration:
			config = {}
			if row.key not in keys and not row.internal:
				config["key"] = row.key
				config["value"] = row.value
				config["type"] = row.type
				config_list.append(config)
		self.update_site_config(config_list)

	@frappe.whitelist()
	def update_site_config(self, config=None) -> AgentJob:
		"""Updates site.configuration, site.config and runs site.save which initiates an Agent Request
		This checks for the blacklisted config keys via Frappe Validations, but not for internal usages.
		Don't expose this directly to an external API. Pass through `press.utils.sanitize_config` or use
		`press.api.site.update_config` instead.

		Args:
		config (dict): Python dict for any suitable frappe.conf
		"""
		if config is None:
			config = {}
		self.validate_encryption_key(config)
		if isinstance(config, list):
			self._set_configuration(config)
		else:
			self._update_configuration(config)
		return Agent(self.server).update_site_config(self)

	def update_site(self):
		log_site_activity(self.name, "Update")

	def create_subscription(self, plan):
		# create a site plan change log
		self._create_initial_site_plan_change(plan)

	def update_subscription(self):
		if self.status in ["Archived", "Broken", "Suspended"]:
			self.disable_subscription()
		else:
			self.enable_subscription()

		if self.has_value_changed("team"):
			subscription = self.subscription
			if subscription:
				subscription.team = self.team
				subscription.save(ignore_permissions=True)

	@frappe.whitelist()
	def disable_monitoring(self, reason=None):
		if self.is_monitoring_disabled:
			return

		self.is_monitoring_disabled = True
		if not reason:
			reason = f"Monitoring disabled by user ({frappe.session.user})"
		self.reason_for_disabling_monitoring = reason
		self.save()

		log_site_activity(
			self.name, "Disable Monitoring And Alerts", reason=self.reason_for_disabling_monitoring
		)
		frappe.msgprint("Monitoring has been disabled")

	@dashboard_whitelist()
	def enable_monitoring(self):  # noqa: C901
		if not self.is_monitoring_disabled:
			frappe.throw("Monitoring is already enabled")  # nosemgrep

		if self.status != "Active":
			frappe.throw(
				"The site does not seem to be active currently. Make sure site is Active before trying to enable monitoring"
			)

		# Check ping before enabling monitoring
		result = {"enabled": False, "reason": "", "solution": ""}

		# First validate DNS records
		dns_result = check_dns_cname_a(self.name, self.host_name, throw_error=False)
		if not dns_result.get("valid"):
			msg = f"DNS record of {self.host_name} are not pointing correctly\n"
			msg += f"  Type: {dns_result.get('exc_type')}\n"
			msg += f"  Details: {dns_result.get('exc_message')}\n"

			dns_record_exists = dns_result.get("A", {}).get("exists") or dns_result.get("CNAME", {}).get(
				"exists"
			)
			if dns_record_exists:
				msg += "Current DNS Records:\n"
				if dns_result.get("A", {}).get("exists"):
					msg += f"  A: {', '.join(dns_result.get('A').get('answer'))}\n"

				if dns_result.get("CNAME", {}).get("exists"):
					msg += f"  CNAME: {', '.join(dns_result.get('CNAME').get('answer'))}\n"
			else:
				msg += f"No Correct DNS records found for {self.host_name}\n"

			solution = "Required DNS Records:\n"
			solution += f"  A record with value {self.inbound_ip}\n"
			solution += f"  Or, CNAME record with value {self.name}\n"
			solution += (
				"Please check with your Domain Registrar / DNS provider to add the required records.\n"
			)

			result.update(
				{
					"enabled": False,
					"reason": msg,
					"solution": solution,
				}
			)
			return result

		# Send ping request
		try:
			resp = requests.get(f"https://{self.host_name}/api/method/ping", timeout=5, verify=True)
			is_pingable = resp.status_code == 200
			if not is_pingable:
				result.update(
					{
						"enabled": False,
						"reason": f"Site not pingable, status code: {resp.status_code}",
						"solution": "Please ensure site is up and try again. If you are still facing issues, please contact support.",
					}
				)
				return result
		except requests.exceptions.SSLError:
			result.update(
				{
					"enabled": False,
					"reason": "SSL Certificate Error",
					"solution": f"Try removing and adding {self.host_name} domain again. If you are still facing issues, please contact support.",
				}
			)
			return result
		except requests.exceptions.Timeout as e:
			result.update(
				{
					"enabled": False,
					"reason": f"Timeout Error\n: {e}",
					"solution": "Please ensure site is up and try again. If you are still facing issues, please contact support.",
				}
			)
			return result

		log_site_activity(self.name, "Enable Monitoring And Alerts")

		self.is_monitoring_disabled = False
		self.reason_for_disabling_monitoring = ""
		self.save()
		result["enabled"] = True
		return result

	def is_site_pingable(self):
		try:
			response = self.ping()
			if response.status_code == requests.codes.ok:
				return True
		except Exception:
			return False
		return False

	def enable_subscription(self):
		subscription = self.subscription
		if subscription:
			subscription.enable()

	def disable_subscription(self):
		subscription = self.subscription
		if subscription:
			frappe.db.set_value("Subscription", subscription.name, "enabled", False)

	def disable_marketplace_subscriptions(self):
		app_subscriptions = frappe.get_all(
			"Marketplace App Subscription",
			filters={"site": self.name, "status": "Active"},
			pluck="name",
		)

		for subscription in app_subscriptions:
			subscription_doc = frappe.get_doc("Marketplace App Subscription", subscription)
			subscription_doc.disable()

		subscriptions = frappe.get_all("Subscription", {"site": self.name, "enabled": 1}, pluck="name")
		for subscription in subscriptions:
			subscription_doc = frappe.get_doc("Subscription", subscription)
			subscription_doc.disable()

	def can_change_plan(self, ignore_card_setup):
		if is_system_user(frappe.session.user):
			return

		if ignore_card_setup:
			# ignore card setup for prepaid app payments
			return

		if bool(frappe.db.get_value("Cluster", self.cluster, "hybrid")):
			# skip validation if site is on hybrid server
			return

		team = frappe.get_doc("Team", self.team)

		if team.parent_team:
			team = frappe.get_doc("Team", team.parent_team)

		if team.payment_mode == "Paid By Partner" and team.billing_team:
			team = frappe.get_doc("Team", team.billing_team)

		# Allow plan change if user just authorized a Razorpay payment
		if team.has_recent_pending_payment():
			return

		trial_plans = frappe.get_all("Site Plan", {"is_trial_plan": 1, "enabled": 1}, pluck="name")
		has_valid_payment = (
			team.default_payment_method
			or team.get_balance()
			or (team.payment_mode == "UPI Autopay" and team.has_active_upi_mandate())
		)

		if (not has_valid_payment and self.plan in trial_plans) or not team.payment_mode:
			frappe.throw(
				"Cannot change plan because you have neither added a card nor have enough credit balance",
				CannotChangePlan,
			)  # nosemgrep

	# TODO: rename to change_plan and remove the need for ignore_card_setup param
	@dashboard_whitelist()
	def set_plan(self, plan: str | None = None):
		from press.api.site import validate_plan

		validate_plan(self.server, self.name, plan)
		self.change_plan(plan)

	def get_dedicated_server_price(self) -> float:
		from press.api.site import get_dedicated_server_price

		return get_dedicated_server_price(self.server)

	@dashboard_whitelist()
	@safe_for_readers
	def last_plan_change(self):
		"""Most recent plan change for this site, for showing 'last changed on' in the dashboard."""
		return frappe.db.get_value(
			"Site Plan Change",
			{"site": self.name},
			["from_plan", "to_plan", "type", "creation"],
			order_by="creation desc",
			as_dict=True,
		)

	def change_plan(self, plan, ignore_card_setup=False):
		self.can_change_plan(ignore_card_setup)
		self.reset_disk_usage_exceeded_status(save=False)
		plan_config = self.get_plan_config(plan)

		self._update_configuration(plan_config)
		ret = frappe.get_doc(
			{
				"doctype": "Site Plan Change",
				"site": self.name,
				"from_plan": self.plan,
				"to_plan": plan,
			}
		).insert()

		self.reload()
		if self.status == "Suspended":
			self.unsuspend_if_applicable()
		else:
			# trigger agent job only once
			self.update_site_config(plan_config)

		if self.trial_end_date:
			self.reload()
			self.trial_end_date = ""
			self.save()

		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"revoke_database_access_on_plan_change",
			enqueue_after_commit=True,
		)
		return ret

	def archive_site_database_users(self):
		db_users = frappe.get_all(
			"Site Database User",
			filters={
				"site": self.name,
				"status": ("!=", "Archived"),
			},
			pluck="name",
		)

		for db_user in db_users:
			frappe.get_doc("Site Database User", db_user).archive(
				raise_error=False, skip_remove_db_user_step=True
			)

	def revoke_database_access_on_plan_change(self):
		# If the new plan doesn't have database access, disable it
		if frappe.db.get_value("Site Plan", self.plan, "database_access"):
			return

		self.archive_site_database_users()

	def unsuspend_if_applicable(self):
		if self.site_usage_exceeded:
			self.reset_disk_usage_exceeded_status()
		else:
			self.unsuspend("Plan Upgraded")

	@dashboard_whitelist()
	@site_action(["Active", "Broken"])
	def deactivate(self):
		plan = frappe.db.get_value("Site Plan", self.plan, ["is_frappe_plan", "is_trial_plan"], as_dict=True)
		if self.plan and plan.is_trial_plan:
			frappe.throw(
				_(
					"The site {0} is currently on a trial plan. Cannot <b>deactivate site on a trial plan</b>"
				).format(self.name)
			)

		if self.plan and plan.is_frappe_plan:
			frappe.throw(_("Cannot deactivate site on a Frappe plan"))  # nosemgrep

		log_site_activity(self.name, "Deactivate Site")
		self.status = "Inactive"
		self.update_site_config({"maintenance_mode": 1})
		self.update_site_status_on_proxy("deactivated")

	@dashboard_whitelist()
	@site_action(
		["Inactive", "Broken"],
		disallowed_message="You can activate only inactive or broken site",
	)
	def activate(self):
		log_site_activity(self.name, "Activate Site")
		if self.status == "Suspended":
			self.reset_disk_usage_exceeded_status()

		# If site was broken, check if it's responsive before marking it as active
		self.status = (
			"Broken"
			if (self.status == "Broken" and not (self.is_responsive() or self.fatal_site_update))
			else "Active"
		)
		# If fatal site update has been detected, do not allow site to be activated until it's resolved by support team
		if not self.fatal_site_update:
			self.update_site_config({"maintenance_mode": 0})

		self.update_site_status_on_proxy("activated")
		self.reactivate_app_subscriptions()

	def get_restore_hold(self) -> str | None:
		"""The status that a hold gives the site. A restore replaces the status with Pending, so read the hold."""
		if not self.get_config_value_for_key("maintenance_mode"):
			return None
		# Support can restore a suspended site. Activate keeps suspended_at, so also need maintenance_mode.
		return "Suspended" if self.suspended_at else "Inactive"

	def activate_after_restore(self):
		"""A restore marks the site Active, so also remove the hold of a deactivated site."""
		if self.get_restore_hold() != "Inactive":
			return
		log_site_activity(self.name, "Activate Site", "Restore")
		self.update_site_config({"maintenance_mode": 0})
		self.update_site_status_on_proxy("activated")

	def keep_suspension_after_restore(self, restore_ran: bool):
		"""The Pending save of the restore enabled the subscription again."""
		if restore_ran:
			# A restored config file turns maintenance_mode off on the server
			self.update_site_config({"maintenance_mode": 1})
		self.disable_subscription()

	@frappe.whitelist()
	def suspend(self, reason=None, skip_reload=False):
		log_site_activity(self.name, "Suspend Site", reason)
		self.status = "Suspended"
		self.suspended_at = frappe.utils.now_datetime()
		self.update_site_config({"maintenance_mode": 1})
		self.update_site_status_on_proxy("suspended", skip_reload=skip_reload)
		self.deactivate_app_subscriptions()

		trial_plans = frappe.get_all("Site Plan", {"is_trial_plan": 1, "enabled": 1}, pluck="name")
		if self.standby_for_product and self.plan in trial_plans:
			from press.saas.doctype.product_trial.product_trial import send_suspend_mail

			send_suspend_mail(self.name, self.standby_for_product)

		if self.site_usage_exceeded:
			frappe.sendmail(
				recipients=get_communication_info("Email", "Site Activity", "Site", self.name),
				subject=f"Action Required: Site {self.host_name} suspended",
				template="site_suspend_due_to_exceeding_disk_usage",
				args={
					"subject": f"Site {self.host_name} has been suspended",
					"suspend_after_days": SUSPEND_AFTER_USAGE_EXCEEDED_DAYS,
					**get_usage_limit_email_links(self.name, self.team),
				},
			)

	def deactivate_app_subscriptions(self):
		frappe.db.set_value(
			"Marketplace App Subscription",
			{"status": "Active", "site": self.name},
			{"status": "Inactive"},
		)

	def reactivate_app_subscriptions(self):
		frappe.db.set_value(
			"Marketplace App Subscription",
			{"status": "Inactive", "site": self.name},
			{"status": "Active"},
		)

	@frappe.whitelist()
	@site_action(["Suspended"], disallowed_message="You can unsuspend only suspended site.")
	def unsuspend(self, reason=None):
		self.lift_suspension(reason)

	def lift_suspension(self, reason=None):
		log_site_activity(self.name, "Unsuspend Site", reason)
		self.status = "Active"
		self.suspended_at = None
		self.update_site_config({"maintenance_mode": 0})
		self.update_site_status_on_proxy("activated")
		self.reactivate_app_subscriptions()

	@frappe.whitelist()
	def reset_site_usage(self):
		agent = Agent(self.server)
		agent.reset_site_usage(self)

	def update_site_status_on_proxy(self, status, skip_reload=False):
		proxy_server = frappe.db.get_value("Server", self.server, "proxy_server")
		agent = Agent(proxy_server, server_type="Proxy Server")
		agent.update_site_status(self.server, self.name, status, skip_reload=skip_reload)

	def get_user_details(self):
		if frappe.db.get_value("Team", self.team, "user") == "Administrator" and self.account_request:
			ar = frappe.get_doc("Account Request", self.account_request)
			user_email = ar.email
			user_first_name = ar.first_name
			user_last_name = ar.last_name
		else:
			user_email = frappe.db.get_value("Team", self.team, "user")
			user = frappe.db.get_value(
				"User", {"email": user_email}, ["first_name", "last_name"], as_dict=True
			)
			user_first_name = user.first_name if (user and user.first_name) else ""
			user_last_name = user.last_name if (user and user.last_name) else ""
		return {
			"email": user_email,
			"first_name": user_first_name or "",
			"last_name": user_last_name or "",
		}

	def setup_erpnext(self):
		account_request = frappe.get_doc("Account Request", self.account_request)
		agent = Agent(self.server)
		user = {
			"email": account_request.email,
			"first_name": account_request.first_name,
			"last_name": account_request.last_name,
		}
		config = {
			"setup_config": {
				"country": account_request.country,
				"timezone": account_request.timezone,
				"domain": account_request.domain,
				"currency": account_request.currency,
				"language": account_request.language,
				"company": account_request.company,
			}
		}
		agent.setup_erpnext(self, user, config)

	@property
	def subscription(self):
		name = frappe.db.get_value("Subscription", {"document_type": "Site", "document_name": self.name})
		return frappe.get_doc("Subscription", name) if name else None

	@property
	def in_archived_cluster(self) -> bool:
		"""Whether the region the site sits in is retired, or no longer reachable."""
		return frappe.get_cached_value("Cluster", self.cluster, "status") == "Archived"

	def can_charge_for_subscription(self, subscription=None):
		today = frappe.utils.getdate()
		return (
			self.status not in ["Archived", "Suspended"]
			and self.team
			and self.team != "Administrator"
			and not self.free
			and (today > get_datetime(self.trial_end_date).date() if self.trial_end_date else True)
			# Last: the only condition here that reads another document.
			# We do not bill for a site the customer can neither see nor reach.
			and not self.in_archived_cluster
		)

	def get_plan_name(self, plan=None):
		if not plan:
			plan = self.subscription_plan if hasattr(self, "subscription_plan") else self.plan
		if plan and not isinstance(plan, str):
			frappe.throw("Site.subscription_plan must be a string")  # nosemgrep
		return plan

	def get_plan_config(self, plan=None):
		plan = self.get_plan_name(plan)
		config = get_plan_config(plan)
		if plan and frappe.db.get_value("Site Plan", plan, "dedicated_server_plan"):
			# PERF: do not enable usage tracking on dedicated server sites.
			config["rate_limit"] = {}
		return config

	def _get_benches_for_(self, proxy_servers, release_group_names=None, host_on_shared_server=False):
		from pypika.terms import PseudoColumn

		benches = frappe.qb.DocType("Bench")
		servers = frappe.qb.DocType("Server")

		bench_query = (
			frappe.qb.from_(benches)
			.select(
				benches.name,
				benches.server,
				benches.group,
				benches.cluster,
				PseudoColumn(f"`tabBench`.`cluster` = '{self.cluster}' `in_primary_cluster`"),
			)
			.left_join(servers)
			.on(benches.server == servers.name)
			.where(servers.proxy_server.isin(proxy_servers))
			.where(benches.status == "Active")
			.orderby(PseudoColumn("in_primary_cluster"), order=frappe.qb.desc)
			.orderby(benches.creation, order=frappe.qb.desc)
			.limit(1)
		)

		if host_on_shared_server:
			bench_query = bench_query.where(servers.public == 1)
			bench_query = bench_query.orderby(servers.use_for_new_sites, order=frappe.qb.desc)

		if release_group_names:
			groups = frappe.qb.DocType("Release Group")
			bench_query = (
				bench_query.where(benches.group.isin(release_group_names))
				.join(groups)
				.on(benches.group == groups.name)
				.where(groups.version == self.version)
			)
		else:
			restricted_release_group_names = frappe.db.get_all(
				"Site Plan Release Group",
				pluck="release_group",
				filters={"parenttype": "Site Plan", "parentfield": "release_groups"},
			)
			if self.group in restricted_release_group_names:
				frappe.throw(
					f"Site can't be deployed on this release group {self.group} due to restrictions. Please try again later or choose a different release group."
				)
			bench_query = bench_query.where(benches.group == self.group)

		if self.server:
			bench_query = bench_query.where(servers.name == self.server)

		return bench_query.run(as_dict=True)

	def set_bench_for_server(self):
		if not self.server:
			return

		server_details = frappe.db.get_value("Server", self.server, ["public", "team"], as_dict=True)

		if not server_details:
			frappe.throw(f"Server {self.server} not found")  # nosemgrep

		if server_details.team != get_current_team():
			frappe.throw("You don't have permission to deploy on this server")  # nosemgrep

		bench = frappe.db.get_value(
			"Bench",
			{"group": self.group, "status": "Active", "server": self.server},
			["name", "cluster"],
			as_dict=True,
		)

		if not bench:
			frappe.throw(
				f"No active bench available for group {self.group} on server {self.server}. Please contact us at <a class='underline' href='https://support.frappe.io'>support.frappe.io</a>."
			)

		self.bench = bench.name
		if self.cluster != bench.cluster:
			frappe.throw(f"Site cannot be deployed on {self.cluster} yet. Please contact support.")

	def set_latest_bench(self):
		if not (self.domain and self.cluster and self.group):
			frappe.throw("Domain, cluster and group are mandatory to create a site.")  # nosemgrep

		proxy_servers_names = frappe.db.get_all(
			"Proxy Server Domain", {"domain": self.domain}, pluck="parent"
		)
		proxy_servers = frappe.db.get_all(
			"Proxy Server",
			{"status": "Active", "name": ("in", proxy_servers_names)},
			pluck="name",
		)
		if not proxy_servers:
			frappe.throw(
				f"No active proxy servers found for domain {self.domain}. Please contact support.",
			)

		"""
		For restricted plans, just choose any bench from the release groups and clusters combination
		For others, don't allow to deploy on those specific release group benches, choose anything except that
		"""

		release_group_names = []
		host_on_shared_server = False
		plan_name = self.get_plan_name()

		if self.is_standby:
			host_on_shared_server = True
		if plan_name:
			release_group_names = frappe.db.get_all(
				"Site Plan Release Group",
				pluck="release_group",
				filters={
					"parenttype": "Site Plan",
					"parentfield": "release_groups",
					"parent": plan_name,
				},
			)

			is_dedicated_server_plan = (
				frappe.db.get_value("Site Plan", plan_name, "dedicated_server_plan") if plan_name else False
			)
			host_on_shared_server = not (self.server and is_dedicated_server_plan)

		benches = self._get_benches_for_(proxy_servers, release_group_names, host_on_shared_server)
		if len(benches) == 0:
			frappe.throw(
				"No bench is available to deploy this site, please deploy a new bench or reach out to us at <a href='https://support.frappe.io'>support.frappe.io</a>"
			)
			return

		self.bench = benches[0].name
		self.server = benches[0].server
		if release_group_names:
			self.group = benches[0].group
		if self.cluster != benches[0].cluster:
			frappe.throw(f"Site cannot be deployed on {self.cluster} yet. Please contact support.")

	def _create_initial_site_plan_change(self, plan):
		frappe.get_doc(
			{
				"doctype": "Site Plan Change",
				"site": self.name,
				"from_plan": "",
				"to_plan": plan,
				"type": "Initial Plan",
				"timestamp": self.signup_time or self.creation,
			}
		).insert(ignore_permissions=True)

	def check_db_access_enabling(self):
		if frappe.db.get_value(
			"Agent Job",
			filters={
				"site": self.name,
				"job_type": "Add User to ProxySQL",
				"status": ["in", ["Running", "Pending"]],
			},
			for_update=True,
		):
			frappe.throw("Database Access is already being enabled on this site. Please check after a while.")

	@dashboard_whitelist()
	@safe_for_readers
	def get_auto_update_window(self):
		"""Tell when an automatic update of this site can start.

		The dashboard shows this, because the user cannot see the update window
		anywhere else.
		"""
		from press.press.doctype.site_update.site_update import (
			DEFAULT_SITE_TIMEZONE,
			get_deploy_hour_windows,
		)

		if self.only_update_at_specified_time:
			# This schedule runs on the clock of the platform, not of the site.
			return {
				"timezone": get_system_timezone(),
				"windows": None,
				"frequency": self.update_trigger_frequency,
				"time": self.update_trigger_time,
				"weekday": self.update_on_weekday,
				"day_of_month": self.update_on_day_of_month,
				"end_of_month": self.update_end_of_month,
			}

		return {
			"timezone": self.timezone or DEFAULT_SITE_TIMEZONE,
			"windows": get_deploy_hour_windows(),
		}

	def get_auto_update_info(self):
		fields = [
			"auto_updates_scheduled",
			"auto_update_last_triggered_on",
			"update_trigger_frequency",
			"update_trigger_time",
			"update_on_weekday",
			"update_end_of_month",
			"update_on_day_of_month",
		]
		return {field: self.get(field) for field in fields}

	def get_update_information(self):
		from press.press.doctype.site_update.site_update import (
			benches_with_available_update,
		)

		out = frappe._dict()
		out.update_available = self.bench in benches_with_available_update(site=self.name)
		if not out.update_available:
			return out

		bench: "Bench" = frappe.get_doc("Bench", self.bench)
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

		current_apps = bench.apps
		next_apps = destination_candidate.apps
		out.apps = get_updates_between_current_and_next_apps(current_apps, next_apps)

		out.installed_apps = self.apps
		out.update_available = any([app["update_available"] for app in out.apps])
		return out

	def fetch_running_optimize_tables_job(self):
		return frappe.db.exists(
			"Agent Job",
			{
				"site": self.name,
				"job_type": "Optimize Tables",
				"status": ["in", ["Undelivered", "Running", "Pending"]],
			},
		)

	@dashboard_whitelist()
	@action_guard(SiteActions.DevTools)
	def optimize_tables(self, ignore_checks: bool = True, tables: list[str] | None = None):
		if not ignore_checks and (job := self.fetch_running_optimize_tables_job()):
			# check for running `Optimize Tables` agent job
			return {
				"success": True,
				"message": "Optimize Tables job is already running on this site.",
				"job_name": job,
			}

		agent = Agent(self.server)
		job_name = agent.optimize_tables(self, tables).name
		return {
			"success": True,
			"message": "Optimize Tables has been triggered on this site.",
			"job_name": job_name,
		}

	@dashboard_whitelist()
	@safe_for_readers
	@action_guard(SiteActions.DevTools)
	def get_prunable_logs(self, reload: bool = False):
		from press.press.doctype.site.log_pruning import get_prunable_logs

		return get_prunable_logs(self, reload=bool(cint(reload)))

	@dashboard_whitelist()
	@site_action(["Active", "Inactive", "Suspended", "Broken"])
	@action_guard(SiteActions.DevTools)
	def prune_logs(self, doctypes: list[str], older_than_days: int):
		from press.press.doctype.site.log_pruning import prune_logs

		return prune_logs(self, doctypes, older_than_days)

	@dashboard_whitelist()
	@safe_for_readers
	@action_guard(SiteActions.DevTools)
	def get_prunable_files(self):
		from press.press.doctype.site.file_pruning import get_prunable_files

		return get_prunable_files(self)

	@dashboard_whitelist()
	@site_action(["Active", "Inactive", "Suspended", "Broken"])
	@action_guard(SiteActions.DevTools)
	def prune_files(self, file_types: list[str], older_than_days: int):
		from press.press.doctype.site.file_pruning import prune_files

		return prune_files(self, file_types, older_than_days)

	@dashboard_whitelist()
	@safe_for_readers
	@action_guard(SiteActions.DevTools)
	def get_database_performance_report(self):
		from press.press.report.mariadb_slow_queries.mariadb_slow_queries import get_data as get_slow_queries

		agent = Agent(self.server)
		# fetch slow queries of last 7 days
		slow_queries = get_slow_queries(
			frappe._dict(
				{
					"database": self.database_name,
					"start_datetime": frappe.utils.add_to_date(None, days=-7),
					"stop_datetime": frappe.utils.now_datetime(),
					"search_pattern": ".*",
					"max_lines": 2000,
					"normalize_queries": True,
				}
			)
		)
		# convert all the float to int
		for query in slow_queries:
			for key, value in query.items():
				if isinstance(value, float):
					query[key] = int(value)

		# Sort by duration
		slow_queries.sort(key=lambda x: x["duration"], reverse=True)

		is_performance_schema_enabled = False
		if database_server := frappe.db.get_value("Server", self.server, "database_server"):
			is_performance_schema_enabled = frappe.db.get_value(
				"Database Server",
				database_server,
				"is_performance_schema_enabled",
			)
		result = None
		if is_performance_schema_enabled:
			with suppress(Exception):
				# for larger table or if database has any locks, fetching perf report will be failed
				result = agent.get_summarized_performance_report_of_database(self)
				# remove `parent` & `creation` indexes from unused_indexes
				result["unused_indexes"] = [
					index
					for index in result.get("unused_indexes", [])
					if index["index_name"] not in ["parent", "creation"]
				]

		if not result:
			result = {}
			result["unused_indexes"] = []
			result["redundant_indexes"] = []
			result["top_10_time_consuming_queries"] = []
			result["top_10_queries_with_full_table_scan"] = []

		# sort the slow queries by `rows_examined`
		result["slow_queries"] = sorted(slow_queries, key=lambda x: x["rows_examined"], reverse=True)
		result["is_performance_schema_enabled"] = is_performance_schema_enabled
		return result

	def check_if_disk_usage_exceeded(self, save=True):  # noqa: C901
		if self.disable_site_usage_exceed_check:
			# Flag to disable disk usage exceeded check
			return

		if self.free or frappe.get_cached_value("Team", self.team, "free_account"):
			# Ignore for free sites and teams
			return
		if not frappe.db.get_value("Server", self.server, "public"):
			# Don't check disk usage for dedicated servers
			return

		# Check if disk usage exceeded
		disk_usage_exceeded = (
			self.current_database_usage > SITE_USAGE_LIMIT_PERCENT
			or self.current_disk_usage > SITE_USAGE_LIMIT_PERCENT
		)
		# If disk usage not exceeded, and site
		if not disk_usage_exceeded and self.site_usage_exceeded:
			# Reset site usage exceeded flags
			self.reset_disk_usage_exceeded_status(save=save)
			return

		# If that's detected previously as well, just update the last checked time
		if disk_usage_exceeded and self.site_usage_exceeded:
			self.site_usage_exceeded_last_checked_on = now_datetime()
			if save:
				self.save()
			return

		if disk_usage_exceeded and not self.site_usage_exceeded:
			# If disk usage exceeded, set the flags
			self.site_usage_exceeded = True
			self.site_usage_exceeded_on = now_datetime()
			self.site_usage_exceeded_last_checked_on = now_datetime()
			if save:
				self.save()

	def reset_disk_usage_exceeded_status(self, save=True):
		self.site_usage_exceeded = False
		self.site_usage_exceeded_on = None
		self.site_usage_exceeded_last_checked_on = None
		self.last_site_usage_warning_mail_sent_on = None

		if self.status == "Suspended":
			self.unsuspend(reason="Disk usage issue resolved")
		elif self.status_before_update == "Suspended":
			# Unsuspending now could let users in mid-migration. It happens when the update ends.
			self.suspended_at = None

		if save:
			self.save()

	@property
	def server_logs(self):
		return Agent(self.server).get(f"benches/{self.bench}/sites/{self.name}/logs")

	def get_server_log(self, log):
		check_log_name(log)
		return Agent(self.server).get(f"benches/{self.bench}/sites/{self.name}/logs/{log}")

	def get_server_log_for_log_browser(self, log):
		check_log_name(log)
		return Agent(self.server).get(f"benches/{self.bench}/sites/{self.name}/logs_v2/{log}")

	def get_server_log_lines(self, log, lines: int | None = None, search: str | None = None):
		"""The log's last lines, or its last lines that hold `search`. An older agent sends it whole."""
		from press.agent import log_window

		check_log_name(log)
		path = f"benches/{self.bench}/sites/{self.name}/logs/{log}"
		return Agent(self.server).get(log_window(path, lines, search))

	@property
	def has_paid(self) -> bool:
		"""Has the site been paid for by customer."""
		invoice_items = frappe.get_all(
			"Invoice Item",
			{
				"document_type": self.doctype,
				"document_name": self.name,
				"Amount": (">", 0),
			},
			pluck="parent",
		)
		today = frappe.utils.getdate()
		today_last_month = frappe.utils.add_to_date(today, months=-1)
		last_month_last_date = frappe.utils.get_last_day(today_last_month)
		return frappe.db.exists(
			"Invoice",
			{
				"status": "Paid",
				"name": ("in", invoice_items or ["NULL"]),
				"period_end": (">=", last_month_last_date),
				# this month's or last month's invoice has been paid for
			},
		)

	@property
	def inbound_ip(self):
		return get_inbound_ip(self.server)

	@property
	def current_usage(self):
		from press.api.analytics import get_current_cpu_usage

		result = frappe.db.get_all(
			"Site Usage",
			fields=["database", "public", "private"],
			filters={"site": self.name},
			order_by="creation desc",
			limit=1,
		)
		usage = result[0] if result else {}

		# number of hours until cpu usage resets
		now = frappe.utils.now_datetime()
		today_end = now.replace(hour=23, minute=59, second=59)
		hours_left_today = flt(time_diff_in_hours(today_end, now), 2)

		return {
			"cpu": flt(get_current_cpu_usage(self.name) / (3.6 * (10**9)), 5),
			"storage": usage.get("public", 0) + usage.get("private", 0),
			"database": usage.get("database", 0),
			"hours_until_cpu_usage_resets": hours_left_today,
		}

	@property
	def last_updated(self):
		result = frappe.db.get_all(
			"Site Activity",
			filters={"site": self.name, "action": "Update"},
			order_by="creation desc",
			limit=1,
			pluck="creation",
		)
		return result[0] if result else None

	@classmethod
	def get_sites_with_backup_time(cls, backup_type: Literal["Logical", "Physical"]) -> list[dict]:
		site_backup_times = frappe.qb.DocType("Site Backup Time")
		site_filters: dict[str, Any] = {"status": "Active"}
		if backup_type == "Logical":
			site_filters.update(
				{
					"skip_scheduled_logical_backups": 0,
					"schedule_logical_backup_at_custom_time": 1,
				}
			)
		elif backup_type == "Physical":
			site_filters.update(
				{
					"skip_scheduled_physical_backups": 0,
					"schedule_physical_backup_at_custom_time": 1,
				}
			)

		sites = frappe.get_all("Site", filters=site_filters, pluck="name")
		if not sites:
			return []

		query = (
			frappe.qb.from_(site_backup_times)
			.select(site_backup_times.parent.as_("name"), site_backup_times.backup_time)
			.where(site_backup_times.parent.isin(sites))
		)

		if backup_type == "Logical":
			query = query.where(site_backup_times.parentfield == "logical_backup_times")
		elif backup_type == "Physical":
			query = query.where(site_backup_times.parentfield == "physical_backup_times")

		# check for backup time
		"""
		Backup time should be between current_hr:00:00 to current_hr:59:59
		"""
		current_hr = frappe.utils.get_datetime().hour
		query = query.where(
			(site_backup_times.backup_time >= f"{current_hr}:00:00")
			& (site_backup_times.backup_time <= f"{current_hr}:59:59")
		)

		return query.run(as_dict=True)

	@classmethod
	def get_sites_for_backup(
		cls, interval: int, backup_type: Literal["Logical", "Physical"] = "Logical"
	) -> list[dict]:
		sites = cls.get_sites_without_backup_in_interval(interval, backup_type)
		servers_with_backups = frappe.get_all(
			"Server",
			{"status": "Active", "skip_scheduled_backups": False},
			pluck="name",
		)
		filters: dict[str, Any] = {
			"name": ("in", sites),
			"server": ("in", servers_with_backups),
		}

		if backup_type == "Logical":
			filters["skip_scheduled_logical_backups"] = False
			filters["schedule_logical_backup_at_custom_time"] = False
		elif backup_type == "Physical":
			filters["skip_scheduled_physical_backups"] = False
			filters["schedule_physical_backup_at_custom_time"] = False

		return frappe.get_all(
			"Site",
			filters,
			["name", "timezone", "server"],
			order_by="server",
			ignore_ifnull=True,
		)

	@classmethod
	def get_sites_without_backup_in_interval(
		cls, interval: int, backup_type: Literal["Logical", "Physical"] = "Logical"
	) -> list[str]:
		"""Return active sites that haven't had backup taken in interval hours."""
		interval_hrs_ago = frappe.utils.add_to_date(None, hours=-interval)
		all_sites = set(
			frappe.get_all(
				"Site",
				{
					"status": "Active",
					"creation": ("<=", interval_hrs_ago),
					"is_standby": False,
					"plan": ("not like", "%Trial"),
				},
				pluck="name",
			)
		)
		return list(
			all_sites
			- set(cls.get_sites_with_backup_in_interval(interval_hrs_ago, backup_type))
			- set(cls.get_sites_with_pending_backups(interval_hrs_ago, backup_type))
		)
		# TODO: query using creation time of account request for actual new sites <03-09-21, Balamurali M> #

	@classmethod
	def get_sites_with_pending_backups(
		cls, interval_hrs_ago: datetime, backup_type: Literal["Logical", "Physical"] = "Logical"
	) -> list[str]:
		return frappe.get_all(
			"Site Backup",
			{
				"status": ("in", ["Running", "Pending"]),
				"creation": (">=", interval_hrs_ago),
				"physical": bool(backup_type == "Physical"),
			},
			pluck="site",
		)

	@classmethod
	def get_sites_with_backup_in_interval(
		cls, interval_hrs_ago, backup_type: Literal["Logical", "Physical"] = "Logical"
	) -> list[str]:
		return frappe.get_all(
			"Site Backup",
			{
				"creation": (">", interval_hrs_ago),
				"status": ("!=", "Failure"),
				"owner": "Administrator",
				"physical": bool(backup_type == "Physical"),
			},
			pluck="site",
			ignore_ifnull=True,
		)

	@classmethod
	def exists(cls, subdomain, domain) -> bool:
		"""Check if subdomain is available"""
		banned_domains = frappe.get_all("Blocked Domain", {"block_for_all": 1}, pluck="name")
		if banned_domains and subdomain in banned_domains:
			return True
		return bool(
			frappe.db.exists("Blocked Domain", {"name": subdomain, "root_domain": domain})
			or frappe.db.exists(
				"Site",
				{
					"subdomain": subdomain,
					"domain": domain,
					"status": ("!=", "Archived"),
				},
			)
			or frappe.db.exists(
				"Site Domain",
				f"{subdomain}.{domain}",
			)
		)

	@frappe.whitelist()
	def run_after_migrate_steps(self):
		agent = Agent(self.server)
		agent.run_after_migrate_steps(self)

	@cached_property
	def is_group_public(self):
		return bool(frappe.get_cached_value("Release Group", self.group, "public"))

	@dashboard_whitelist()
	@redis_cache(ttl=60)
	@safe_for_readers
	def get_current_usage(self):
		return self.current_usage

	@frappe.whitelist()
	@safe_for_readers
	def get_actions(self):
		actions = [
			{
				"action": "Activate site",
				"description": "Activate site to make it accessible on the internet",
				"button_label": "Activate",
				"condition": self.status in ["Inactive", "Broken"],
				"doc_method": "activate",
			},
			{
				"action": "Manage database users",
				"description": "Manage users and permissions for your site database",
				"button_label": "Manage",
				"doc_method": "dummy",
				"condition": not self.hybrid_site and has_permission("Site Database User"),
			},
			{
				"action": "Notification Settings",
				"description": "Manage notification settings for your site",
				"button_label": "Manage",
				"doc_method": "dummy",
			},
			transfer_action(
				self,
				{
					"action": "Transfer site",
					"description": "Transfer ownership of this site to another team",
					"button_label": "Transfer",
					"doc_method": "send_change_team_request",
				},
			),
			{
				"action": "Version upgrade",
				"description": "Upgrade your site to a major version",
				"button_label": "Upgrade",
				"doc_method": "upgrade",
				"condition": self.status in ["Active", "Broken", "Inactive"],
			},
			{
				"action": "Clear cache",
				"description": "Clear cache on your site",
				"button_label": "Clear",
				"doc_method": "clear_site_cache",
			},
			{
				"action": "Manage Product Warranty",
				"description": "Enable or disable warranty for this site",
				"button_label": "Manage",
				"doc_method": "dummy",
				"condition": is_dedicated_server(self.server),
			},
			{
				"action": "Deactivate site",
				"description": "Deactivating will put the site in maintenance mode and make it inaccessible",
				"button_label": "Deactivate",
				"condition": self.status == "Active",
				"doc_method": "deactivate",
			},
			{
				"action": "Reset all user passwords",
				"description": "Make everyone who logs in to your site choose a new password",
				"button_label": "Reset",
				"doc_method": "reset_user_passwords",
				"condition": self.status in ["Active", "Broken", "Inactive"]
				and not self.hybrid_site
				and self.can_rotate_secrets(),
				"group": "Security Actions",
			},
			{
				"action": "Require two-factor login",
				"description": "Ask for a code from an authenticator app when people log in to your site",
				"button_label": "Turn on",
				"doc_method": "require_two_factor_login",
				"condition": self.status in ["Active", "Broken", "Inactive"]
				and not self.hybrid_site
				and self.can_rotate_secrets(),
				"group": "Security Actions",
			},
			{
				"action": "Change database password",
				"description": "Set a new password for your site's database user",
				"button_label": "Change",
				"doc_method": "rotate_database_password",
				"condition": self.status in ["Active", "Broken", "Inactive"]
				and not self.hybrid_site
				and self.can_rotate_secrets(),
				"group": "Security Actions",
			},
			{
				"action": "Change encryption key",
				"description": "Set a new key for the passwords and secrets saved in your site",
				"button_label": "Change",
				"doc_method": "rotate_encryption_key",
				"condition": self.status in ["Active", "Broken", "Inactive"]
				and not self.hybrid_site
				and self.can_rotate_secrets(),
				"group": "Security Actions",
			},
			{
				"action": "Configure compute allocation",
				"description": "Adjust compute power to be allotted to this site",
				"button_label": "Manage",
				"doc_method": "dummy",
				"condition": is_dedicated_server(self.server),
				"group": "Dangerous Actions",
			},
			{
				"action": "Restore with files",
				"description": "Restore with database, public and private files",
				"button_label": "Restore",
				"doc_method": "restore_site_from_files",
				"group": "Dangerous Actions",
			},
			{
				"action": "Restore from an existing site",
				"description": "Restore with database, public and private files from another site",
				"button_label": "Restore",
				"doc_method": "restore_site_from_files",
				"group": "Dangerous Actions",
			},
			{
				"action": "Prune old logs",
				"description": "Delete old document versions, error logs and other logs to free up database space",
				"button_label": "Prune",
				"doc_method": "prune_logs",
				"group": "Dangerous Actions",
			},
			{
				"action": "Prune old files",
				"description": "Delete old public files, private files and onsite backups to free up disk space",
				"button_label": "Prune",
				"doc_method": "prune_files",
				"group": "Dangerous Actions",
			},
			{
				"action": "Reset site",
				"description": "Reset your site database to a clean state",
				"button_label": "Reset",
				"doc_method": "reinstall",
				"group": "Dangerous Actions",
			},
			{
				"action": "Drop site",
				"description": "When you drop your site, all site data is deleted forever",
				"button_label": "Drop",
				"doc_method": "archive",
				"group": "Dangerous Actions",
			},
		]

		return [d for d in actions if d.get("condition", True)]

	@property
	def hybrid_site(self) -> bool:
		return bool(frappe.get_cached_value("Server", self.server, "is_self_hosted"))

	@property
	def pending_for_long(self) -> bool:
		if self.status != "Pending":
			return False
		return (frappe.utils.now_datetime() - self.modified).total_seconds() > 60 * 60 * 4  # 4 hours

	@frappe.whitelist()
	def fetch_bench_from_agent(self):
		agent = Agent(self.server)
		benches_with_this_site = []
		for bench in agent.get("server")["benches"].values():
			if self.name in bench["sites"]:
				benches_with_this_site.append(bench["name"])
		if len(benches_with_this_site) == 1:
			frappe.db.set_value("Site", self.name, "bench", benches_with_this_site[0])

	@cached_property
	def is_on_dedicated_plan(self):
		return bool(frappe.db.get_value("Site Plan", self.plan, "dedicated_server_plan"))

	@frappe.whitelist()
	def forcefully_remove_site(self, bench):
		"""Bypass all agent/press callbacks and just remove this site from the target bench/server"""
		from press.utils import get_mariadb_root_password

		frappe.only_for("System Manager")

		if bench == self.bench:
			frappe.throw(
				"Use <b>Archive Site</b> action to remove site from current bench. Please refer to this <a href='https://docs.frappe.io/cloud/sites/drop-delete-your-site'>documentation</a> for <i>help with Archiving site</i>."
			)

		# Mimic archive_site method in the agent.py
		server = frappe.db.get_value("Bench", bench, ["server"])
		data = {
			"mariadb_root_password": get_mariadb_root_password(self),
			"force": True,
		}

		response = {"server": server, "bench": bench}
		agent = Agent(server)
		result = agent.request("POST", f"benches/{bench}/sites/{self.name}/archive", data, raises=False)
		if "job" in result:
			job = result["job"]
			response["job"] = job
		else:
			response["error"] = result["error"]
		self.add_comment(
			text=f"{frappe.session.user} attempted to forcefully remove site from {bench}.<br><pre>{json.dumps(response, indent=1)}</pre>"
		)
		return response

	@dashboard_whitelist()
	@action_guard(SiteActions.DevTools)
	def fetch_database_table_schema(self, reload=False):
		"""
		Store dump in redis cache
		"""
		key_for_schema = f"database_table_schema__data:{self.name}"
		key_for_schema_status = (
			f"database_table_schema__status:{self.name}"  # 1 - loading, 2 - done, None - not available
		)

		if reload:
			frappe.cache().delete_value(key_for_schema)
			frappe.cache().delete_value(key_for_schema_status)

		status = cint(frappe.cache().get_value(key_for_schema_status))
		if status:
			if status == 1:
				return {
					"loading": True,
					"data": [],
				}
			if status == 2:
				return {
					"loading": False,
					"data": json.loads(frappe.cache().get_value(key_for_schema)),
				}

		# An unfinished job from the last 30 minutes blocks a new one, so repeated calls
		# cannot pile up jobs while the server is slow to answer
		if not frappe.db.exists(
			"Agent Job",
			{
				"job_type": "Fetch Database Table Schema",
				"site": self.name,
				"status": ["in", ["Undelivered", "Pending", "Running"]],
				"creation": (">", frappe.utils.add_to_date(None, minutes=-30)),
			},
		):
			# create the agent job and put it in loading state
			frappe.cache().set_value(key_for_schema_status, 1, expires_in_sec=600)
			Agent(self.server).fetch_database_table_schema(
				self, include_index_info=True, include_table_size=True
			)
		return {
			"loading": True,
			"data": [],
		}

	@dashboard_whitelist()
	@safe_for_readers
	@action_guard(SiteActions.DevTools)
	def fetch_database_processes(self):
		agent = Agent(self.server)
		if agent.should_skip_requests():
			return None
		return agent.fetch_database_processes(self)

	@dashboard_whitelist()
	@action_guard(SiteActions.DevTools)
	def fetch_database_locks(self):
		agent = Agent(self.database_server_name, "Database Server")
		# if agent.should_skip_requests():
		# 	return []
		results = agent.fetch_database_locks(self)
		# Filter out results by database name
		if not self.database_name:
			with contextlib.suppress(Exception):
				self.sync_info()
			return []

		results = [
			lock for lock in results if str(lock.get("lock_table", "")).startswith(f"`{self.database_name}`.")
		]
		fields = [
			"lock_id",
			"trx_id",
			"trx_query",
			"lock_mode",
			"lock_type",
			"lock_table",
			"lock_index",
			"trx_state",
			"trx_operation_state",
			"trx_started",
			"trx_rows_locked",
			"trx_rows_modified",
		]
		filtered_results = []
		for lock in results:
			filtered_lock = {field: lock.get(field) for field in fields}
			# Sanitize the lock_table
			if filtered_lock.get("lock_table"):
				filtered_lock["lock_table"] = (
					filtered_lock["lock_table"].replace(f"`{self.database_name}`.", "").replace("`", "")
				)
			if filtered_lock.get("lock_mode"):
				filtered_lock["lock_mode"] = {
					"X": "Exclusive",
					"S": "Shared",
					"IS": "Intention Shared",
					"IX": "Intention Exclusive",
					"SIX": "Shared Intention Exclusive",
				}.get(filtered_lock["lock_mode"], filtered_lock["lock_mode"])
			filtered_results.append(filtered_lock)
		return filtered_results

	@dashboard_whitelist()
	@action_guard(SiteActions.DevTools)
	def kill_database_process(self, id):
		agent = Agent(self.server)
		if agent.should_skip_requests():
			return None
		processes = agent.fetch_database_processes(self)
		if not processes:
			return None
		isFoundPid = True
		for process in processes:
			if str(process["id"]) == str(id):
				isFoundPid = True
				break
		if not isFoundPid:
			return None
		return agent.kill_database_process(self, id)

	@dashboard_whitelist()
	@action_guard(SiteActions.DevTools)
	def run_sql_query_in_database(self, query: str, commit: bool):
		if not query:
			return {"success": False, "output": "SQL Query cannot be empty"}
		doc = frappe.get_doc(
			{
				"doctype": "SQL Playground Log",
				"site": self.name,
				"team": self.team,
				"query": query,
				"committed": commit,
			}
		)
		response = Agent(self.server).run_sql_query_in_database(self, query, commit)
		doc.is_successful = response.get("success", False)
		doc.insert(ignore_permissions=True)
		return response

	@dashboard_whitelist()
	@action_guard(SiteActions.DevTools)
	def suggest_database_indexes(self):
		from press.press.report.mariadb_slow_queries.mariadb_slow_queries import get_data as get_slow_queries

		existing_agent_job_name = frappe.db.exists(
			"Agent Job",
			{
				"site": self.name,
				"status": ("not in", ("Failure", "Delivery Failure")),
				"job_type": "Analyze Slow Queries",
				"creation": (
					">",
					frappe.utils.add_to_date(None, minutes=-30),
				),
				"retry_count": 0,
			},
		)

		if existing_agent_job_name:
			existing_agent_job = frappe.get_doc("Agent Job", existing_agent_job_name)
			if existing_agent_job.status == "Success":
				return {
					"loading": False,
					"data": json.loads(existing_agent_job.data).get("result", []),
				}
			return {
				"loading": True,
				"data": [],
			}

		# fetch slow queries of last 7 days
		slow_queries = get_slow_queries(
			frappe._dict(
				{
					"database": self.database_name,
					"start_datetime": frappe.utils.add_to_date(None, days=-7),
					"stop_datetime": frappe.utils.now_datetime(),
					"search_pattern": ".*",
					"max_lines": 1000,
					"normalize_queries": True,
				}
			)
		)
		slow_queries = [{"example": x["example"], "normalized": x["query"]} for x in slow_queries]
		if len(slow_queries) == 0:
			return {
				"loading": False,
				"data": [],
			}
		agent = Agent(self.server)
		agent.analyze_slow_queries(self, slow_queries)

		return {
			"loading": True,
			"data": [],
		}

	@dashboard_whitelist()
	@action_guard(SiteActions.DevTools)
	def add_database_index(self, table, column):
		record = frappe.db.exists(
			"Agent Job",
			{
				"site": self.name,
				"status": ["in", ["Undelivered", "Running", "Pending"]],
				"job_type": "Add Database Index",
			},
		)
		if record:
			return {
				"success": False,
				"message": "There is already a job running for adding database index. Please wait until finished.",
				"job_name": record,
			}
		doctype = get_doctype_name(table)
		agent = Agent(self.server)
		job = agent.add_database_index(self, doctype=doctype, columns=[column])
		return {
			"success": True,
			"message": "Database index will be added on site.",
			"job_name": job.name,
		}

	@dashboard_whitelist()
	@site_action(["Active"])
	def refresh_database_usage(self):
		# Check if schema parser enabled on db server
		if not frappe.db.get_value("Database Server", self.database_server_name, "enable_schema_size_parser"):
			self.sync_info(database_only=True)
			return {
				"synced": True,
			}

		# Find "Refresh Database Usage" job in last 30 minutes
		database_usage_refresh_job = frappe.db.exists(
			"Agent Job",
			{
				"site": self.name,
				"job_type": "Refresh Database Usage",
				"status": ("not in", ("Failure", "Delivery Failure")),
				"creation": (">", frappe.utils.add_to_date(None, minutes=-15)),
			},
		)
		if not database_usage_refresh_job:
			# If not found, create a new job to refresh database usage
			agent = self.database_server_agent
			job = agent.refresh_database_schema_size(self)
			database_usage_refresh_job = job.name

		job = frappe.db.get_value(
			"Agent Job", database_usage_refresh_job, ["status", "creation"], as_dict=True
		)
		return {
			"synced": job.status == "Success",
			"refresh_after_seconds": (
				frappe.utils.add_to_date(job.creation, minutes=15) - frappe.utils.now_datetime()
			).total_seconds(),
		}

	@dashboard_whitelist()
	@site_action(["Active"])
	def fetch_certificate(self, domain: str):
		tls_certificate: TLSCertificate = frappe.get_last_doc("TLS Certificate", {"domain": domain})
		tls_certificate.obtain_certificate()

	def fetch_database_name(self):
		if not self.database_name:
			synced = self._sync_config_info()
			if not synced:
				frappe.throw("Unable to fetch database name. Please try again.")  # nosemgrep
			self.save()
		return self.database_name

	def is_binlog_indexer_running(self):
		return bool(
			frappe.db.get_value("Database Server", self.database_server_name, "is_binlog_indexer_running")
		)

	def is_binlog_indexing_enabled(self):
		return bool(
			frappe.db.get_value(
				"Database Server", self.database_server_name, "enable_binlog_indexing", cache=True
			)
		)

	@dashboard_whitelist()
	@safe_for_readers
	def binlog_indexing_service_status(self):
		hosted_on_shared_server = bool(
			frappe.db.get_value("Database Server", self.database_server_name, "public", cache=True)
		)
		data = {
			"enabled": self.is_binlog_indexing_enabled(),
			"indexer_running": self.is_binlog_indexer_running(),
			"database_server": self.database_server_name,
			"hosted_on_shared_server": hosted_on_shared_server,
			"database_server_memory": 0
			if hosted_on_shared_server
			else frappe.db.get_value("Database Server", self.database_server_name, "ram", cache=True),
		}
		# If the site is on hosted on shared server, only allow `System User` to view the binlog indexing service status
		if hosted_on_shared_server and not frappe.local.system_user():
			data["enabled"] = False

		# Turn off hosted_on_shared_server flag if the user is System User
		if frappe.local.system_user():
			data["hosted_on_shared_server"] = False
			data["database_server_memory"] = (
				frappe.db.get_value("Database Server", self.database_server_name, "ram", cache=True),
			)

		return data

	@dashboard_whitelist()
	@action_guard(SiteActions.DevTools)
	def fetch_binlog_timeline(  # noqa: C901
		self,
		start: int,
		end: int,
		table: str | None = None,
		query_type: str | None = None,
		event_size_comparator: Literal["gt", "lt"] | None = None,
		event_size: int | None = None,
	):
		if (not self.is_binlog_indexing_enabled()) or (self.is_binlog_indexer_running()):
			frappe.throw(
				"Binlog indexing service is not enabled or in maintenance. Please try again later or reach out to us at <a class='underline' href='https://docs.frappe.io/cloud/sites/drop-delete-your-site'>support.frappe.io</a>."
			)

		if start >= end:
			frappe.throw("Invalid time range. Start time must be less than end time.")

		data = self.database_server_agent.get_binlogs_timeline(
			start=start,
			end=end,
			table=table,
			type=query_type,
			database=self.fetch_database_name(),
			event_size_comparator=event_size_comparator,
			event_size=event_size,
		)

		start_timestamp = data.get("start_timestamp")
		end_timestamp = data.get("end_timestamp")
		interval = data.get("interval")
		dataset = {}
		time_series = []
		blank_data = {
			"INSERT": 0,
			"UPDATE": 0,
			"DELETE": 0,
			"SELECT": 0,
			"OTHER": 0,
		}
		current_timestamp = start_timestamp
		while current_timestamp < end_timestamp:
			dataset[current_timestamp] = blank_data.copy()
			time_series.append(current_timestamp)
			current_timestamp += interval

		if current_timestamp == end_timestamp:
			time_series.append(end_timestamp)
			dataset[current_timestamp] = blank_data.copy()
		elif len(time_series) > 0 and time_series[-1] != end_timestamp:
			dataset[end_timestamp] = blank_data.copy()

		# TODO optimize this loop
		if len(time_series) > 1:
			for i in range(len(time_series) - 1):
				start_timestamp = time_series[i]
				end_timestamp = time_series[i + 1]
				key = f"{start_timestamp}:{end_timestamp}"
				if key not in data["results"]:
					continue

				query_data: dict = data["results"][key]
				dataset[start_timestamp]["INSERT"] = query_data.get("INSERT", 0)
				dataset[start_timestamp]["UPDATE"] = query_data.get("UPDATE", 0)
				dataset[start_timestamp]["DELETE"] = query_data.get("DELETE", 0)
				dataset[start_timestamp]["SELECT"] = query_data.get("SELECT", 0)
				dataset[start_timestamp]["OTHER"] = query_data.get("OTHER", 0)

		# Convert dataset to list of dicts
		converted_dataset = []
		for timestamp in sorted(dataset.keys()):
			entry = {"timestamp": timestamp}
			entry.update(dataset[timestamp])
			converted_dataset.append(entry)

		return {
			"dataset": converted_dataset,
			"tables": sorted(data.get("tables", [])),
		}

	@dashboard_whitelist()
	@action_guard(SiteActions.DevTools)
	def search_binlogs(
		self,
		start: int,
		end: int,
		query_type: str | None = None,
		table: str | None = None,
		search_string: str | None = None,
		event_size_comparator: Literal["gt", "lt"] | None = None,
		event_size: int | None = None,
	):
		if (not self.is_binlog_indexing_enabled()) or (self.is_binlog_indexer_running()):
			frappe.throw("Binlog indexing service is not enabled or in maintenance. Please try again later")

		if start >= end:
			frappe.throw("Invalid time range. Start time must be less than end time.")

		if (end - start) > 60 * 60 * 6:
			frappe.throw("Binlog search is limited to 6 hours. Please select a smaller time range.")

		if not table:
			table = None
		if not search_string:
			search_string = None

		return self.database_server_agent.search_binlogs(
			start=start,
			end=end,
			type=query_type,
			database=self.fetch_database_name(),
			table=table,
			search_str=search_string,
			event_size_comparator=event_size_comparator,
			event_size=event_size,
		)

	@dashboard_whitelist()
	@action_guard(SiteActions.DevTools)
	def fetch_queries_from_binlog(self, row_ids: dict[str, list[int]]):
		# Don't allow to fetch more than 100 rows at a time
		total_row_ids = sum(len(v) for v in row_ids.values())
		if total_row_ids > 100:
			frappe.throw("Cannot fetch more than 100 rows at a time from binlog.")  # nosemgrep

		return self.database_server_agent.get_binlog_queries(
			row_ids=row_ids, database=self.fetch_database_name()
		)

	@dashboard_whitelist()
	@safe_for_readers
	def get_communication_infos(self):
		return (
			[{"channel": c.channel, "type": c.type, "value": c.value} for c in self.communication_infos]
			if hasattr(self, "communication_infos")
			else []
		)

	@dashboard_whitelist()
	def update_communication_infos(self, values: list[dict]):
		from press.press.doctype.communication_info.communication_info import (
			update_communication_infos as update_infos,
		)

		update_infos("Site", self.name, values)

	@dashboard_whitelist()
	@safe_for_readers
	def get_migration_options(self):  # noqa
		release_group: ReleaseGroup = frappe.get_doc("Release Group", self.group)
		version = frappe.db.get_value("Release Group", self.group, "version")

		# Compatible private release groups with active benches.
		# Exclude the exact combination of current release group + current server.
		Bench = frappe.qb.DocType("Bench")
		ReleaseGroup = frappe.qb.DocType("Release Group")
		Server = frappe.qb.DocType("Server")
		query = (
			frappe.qb.from_(Bench)
			.select(
				ReleaseGroup.name,
				ReleaseGroup.title.as_("release_group_title"),
				ReleaseGroup.public.as_("release_group_public"),
				Server.title.as_("server_title"),
				Server.name.as_("server_name"),
				Server.public.as_("deployed_on_public_server"),
			)
			.inner_join(ReleaseGroup)
			.on(ReleaseGroup.name == Bench.group)
			.inner_join(Server)
			.on(Server.name == Bench.server)
			.where(Bench.status == "Active")
			.where((ReleaseGroup.name != self.group) | (Server.name != self.server))
			.where(ReleaseGroup.version == version)
			.where(ReleaseGroup.team == self.team)
			.where(ReleaseGroup.public == 0)
		)

		_compatible_release_groups: list[frappe._dict] = query.run(as_dict=True)
		_compatible_release_groups_for_migration = {}
		for grp in _compatible_release_groups:
			if grp.name not in _compatible_release_groups_for_migration:
				_compatible_release_groups_for_migration[grp.name] = {
					"name": grp.name,
					"title": grp.release_group_title,
					"public": grp.release_group_public,
					"servers": [],
					"_seen_servers": set(),
				}

			if grp.server_name not in _compatible_release_groups_for_migration[grp.name]["_seen_servers"]:
				_compatible_release_groups_for_migration[grp.name]["_seen_servers"].add(grp.server_name)
				_compatible_release_groups_for_migration[grp.name]["servers"].append(
					{
						"name": grp.server_name,
						"title": grp.server_title,
						"public": grp.deployed_on_public_server,
					}
				)

		for grp in _compatible_release_groups_for_migration.values():
			grp.pop("_seen_servers")

		# Always ensure the current release group is in the list.
		# The sql query will not return it if its other servers hae no active bench yet.
		_compatible_release_groups_for_migration.setdefault(
			self.group,
			{
				"name": release_group.name,
				"title": release_group.title,
				"public": release_group.public,
				"servers": [],
			},
		)

		compatible_release_groups_for_migration = list(_compatible_release_groups_for_migration.values())

		owned_dedicated_servers = frappe.get_all(
			"Server",
			filters={"status": "Active", "public": 0, "team": self.team},
			fields=["name", "title", "cluster"],
		)

		# For each compatible release group, append any owned dedicated server not
		# already in the servers list. Skip the current server for the current group
		# (user can't stay on the same group + same server).
		owned_server_map = {s.name: s for s in owned_dedicated_servers}
		for grp in compatible_release_groups_for_migration:
			existing_server_names = {s["name"] for s in grp["servers"]}
			for server_name, server in owned_server_map.items():
				if server_name in existing_server_names:
					continue
				if grp["name"] == self.group and server_name == self.server:
					continue
				grp["servers"].append(
					{
						"name": server.name,
						"title": server.title,
						"public": False,
					}
				)

		# Drop entries with no available servers
		compatible_release_groups_for_migration = [
			grp for grp in compatible_release_groups_for_migration if grp["servers"]
		]

		cluster_names = release_group.get_clusters()
		group_regions = frappe.get_all(
			"Cluster", filters={"name": ("in", cluster_names)}, fields=["name", "title", "image"]
		)
		regions_to_move_to = [region for region in group_regions if region.name != self.cluster]
		for region in regions_to_move_to:
			region.inbound_ip = self.inbound_ip_in_cluster(region.name)

		return {
			"recent_failed_migration_servers": self.recent_failed_migration_servers(),
			"In-Place Migrate Site": {
				"hidden": False,
				"allow_scheduling": False,
				"button_label": "Migrate Site",
				"options": {},
			},
			"Move Site To Different Server / Bench": {
				"hidden": False,
				"allow_scheduling": True,
				"button_label": "Move Site To Private Bench"
				if release_group.public
				else "Move Site To Bench",
				"options": {
					"available_release_groups": compatible_release_groups_for_migration,
					"dedicated_servers_for_new_release_group": owned_dedicated_servers,
				},
			},
			"Move Site To Different Region": {
				"hidden": False,
				"allow_scheduling": True,
				"button_label": "Move Site",
				"options": {
					"available_regions": regions_to_move_to,
					"has_domain_with_a_record": self.has_domain_with_a_record,
				},
			},
			"Move Site To Another Shared Server": {
				"hidden": not self.is_on_shared_server,
				"allow_scheduling": True,
				"button_label": "Move Site",
				"options": {
					"region": self.region_title,
					"cooldown_days": SHARED_SERVER_MOVE_COOLDOWN_DAYS,
				},
			},
		}

	@property
	def is_on_shared_server(self) -> bool:
		return not is_dedicated_server(self.server)

	@property
	def region_title(self) -> str:
		return frappe.get_cached_value("Cluster", self.cluster, "title") or self.cluster

	@dashboard_whitelist()
	@safe_for_readers
	def get_shared_server_migration_target(self) -> dict:
		"""Shared server this site moves to, and the room it has to spare."""
		if not self.is_on_shared_server:
			frappe.throw(
				"This site is not on a shared server, so it can't move to another one."
				" Use the bench or the region move instead."
			)

		self.validate_shared_server_move_cooldown()
		return {
			"region": self.region_title,
			"destination_server": self.pick_shared_server_for_migration(),
		}

	def validate_shared_server_move_cooldown(self, exclude_action: str | None = None) -> None:
		"""One move per cooldown, so a site can't hop from one shared server to the next."""
		next_move = self.next_shared_server_move_allowed_on(exclude_action)
		if not next_move or get_datetime() >= next_move:
			return

		frappe.throw(
			f"This site already moved to another shared server in the last"
			f" {SHARED_SERVER_MOVE_COOLDOWN_DAYS} days. It can move again after"
			f" {format_datetime(next_move, 'MMM d, YYYY')}."
		)

	def next_shared_server_move_allowed_on(self, exclude_action: str | None = None) -> datetime | None:
		"""When the last move that took, or is about to take, frees the site to move again."""
		filters = {
			"site": self.name,
			"action_type": "Move Site To Another Shared Server",
			"status": ("in", ("Scheduled", "Running", "Success")),
		}
		if exclude_action:
			filters["name"] = ("!=", exclude_action)

		last_move = frappe.db.get_value("Site Action", filters, "creation", order_by="creation desc")
		if not last_move:
			return None

		return add_to_date(last_move, days=SHARED_SERVER_MOVE_COOLDOWN_DAYS)

	def pick_shared_server_for_migration(self, server: str | None = None) -> dict:
		"""The roomiest shared server, or the one asked for while it still has room."""
		servers = self.shared_servers_with_free_capacity()
		if server:
			servers = [candidate for candidate in servers if candidate["name"] == server]
			if not servers:
				frappe.throw(
					f"Shared server {server} has no room for this site right now. Please try again later."
				)

		if not servers:
			self._throw_no_shared_server_available()

		return servers[0]

	def _throw_no_shared_server_available(self):
		"""Nowhere to go and no room to go to are different problems for the reader."""
		servers = self.other_shared_servers_in_region()
		if not servers:
			frappe.throw(
				f"{self.region_title} has no other shared server to move this site to."
				" Please move the site to a different region instead."
			)

		if self.is_group_public and not self.active_benches_on_shared_servers(list(servers)):
			frappe.throw(
				f"This site's shared bench runs on no other server in {self.region_title},"
				" so there is nowhere to move it. Please move the site to a different region instead."
			)

		frappe.throw(
			f"No other shared server in {self.region_title} has room for this site right now."
			" Please try again later, or move the site to a different region."
		)

	def shared_servers_with_free_capacity(self) -> list[dict]:
		"""Shared servers in this region with room for this site, the best destination first.

		A server that already runs the site's bench comes first, because moving there needs no build.
		"""
		from press.press.doctype.server.server_monitoring import get_public_servers_with_free_capacity

		servers = self.other_shared_servers_in_region()
		benches = self.active_benches_on_shared_servers(list(servers))
		if self.is_group_public:
			# A shared bench is ours to deploy, so only servers already running it will do
			servers = {name: title for name, title in servers.items() if name in benches}
		if not servers:
			return []

		destinations = [
			{
				**server,
				"title": servers[server["name"]] or server["name"],
				"bench": benches.get(server["name"]),
				"needs_deploy": server["name"] not in benches,
			}
			for server in get_public_servers_with_free_capacity(list(servers))
		]
		# Stable sort, so the roomiest server still wins within each half
		destinations.sort(key=lambda destination: destination["needs_deploy"])
		return destinations

	def other_shared_servers_in_region(self) -> dict[str, str]:
		"""Shared servers in this site's region that are open to taking it, by name and title."""
		servers = frappe.get_all(
			"Server",
			filters={
				"status": "Active",
				"public": 1,
				"cluster": self.cluster,
				"name": ("!=", self.server),
				"exclude_for_scheduling": 0,
			},
			fields=["name", "title"],
		)
		return {server.name: server.title for server in servers}

	def active_benches_on_shared_servers(self, servers: list[str]) -> dict[str, str]:
		"""Latest active bench of this site's bench group on each of those servers."""
		if not servers:
			return {}

		benches = frappe.get_all(
			"Bench",
			filters={"group": self.group, "status": "Active", "server": ("in", servers)},
			fields=["name", "server"],
			order_by="creation desc",
		)

		latest: dict[str, str] = {}
		for bench in benches:
			latest.setdefault(bench.server, bench.name)
		return latest

	def recent_failed_migration_servers(self) -> list[str]:
		# A failed move leaves restore files on its destination, so a retry there hits the space pre-check.
		return frappe.get_all(
			"Site Migration",
			filters={
				"site": self.name,
				"status": "Failure",
				"creation": (">", frappe.utils.add_to_date(frappe.utils.now(), days=-1)),
			},
			pluck="destination_server",
			distinct=True,
		)

	@property
	def recent_offsite_backups_(self):
		site_backups = frappe.qb.DocType("Site Backup")
		return (
			frappe.qb.from_(site_backups)
			.select(site_backups.name)
			.where(
				(site_backups.site == self.name)
				& (site_backups.with_files == 1)
				& (site_backups.offsite == 1)
				& (site_backups.creation > frappe.utils.add_to_date(frappe.utils.now(), days=-1))
			)
		)

	@property
	def recent_offsite_backup_exists(self):
		site_backups = frappe.qb.DocType("Site Backup")
		return self.recent_offsite_backups_.where(
			(site_backups.status == "Success") & (site_backups.files_availability == "Available")
		).run()

	@property
	def recent_offsite_backup_pending(self):
		site_backups = frappe.qb.DocType("Site Backup")
		return self.recent_offsite_backups_.where(site_backups.status.isin(["Pending", "Running"])).run()

	@property
	def is_on_standalone(self):
		return bool(frappe.db.get_value("Server", self.server, "is_standalone"))

	@cached_property
	def last_backup(self) -> SiteBackup | None:
		return get_last_doc(
			"Site Backup",
			{
				"site": self.name,
				"with_files": True,
				"offsite": True,
				"status": "Success",
				"files_availability": "Available",
			},
		)

	def get_estimated_duration_for_server_change(self) -> str | None:
		"""2x backup duration (backup + restore) in seconds"""
		last_backup = self.last_backup
		if not last_backup:
			return None
		d: timedelta = frappe.get_value("Agent Job", last_backup.job, "duration")
		if not d:
			return None
		return str(timedelta(seconds=round(d.total_seconds() * 2)))


def parse_backup_time(time: str) -> str:
	try:
		parsed = datetime.strptime(time, "%H:%M")
	except (TypeError, ValueError):
		frappe.throw(f"{time} is not a valid backup time. Use HH:MM.")
	return parsed.strftime("%H:%M:00")


def get_inbound_ip(server: str) -> str | None:
	"""IP that custom domain A records for sites on this server must point to"""
	values = frappe.db.get_value("Server", server, ["ip", "is_standalone", "proxy_server"], as_dict=True)
	if values.is_standalone:
		return values.ip
	return frappe.db.get_value("Proxy Server", values.proxy_server, "ip")


def check_allowed_actions(creation_failed, function_name, action_name_refined):
	allowed_actions_after_creation_failure = [
		"restore_site_from_physical_backup",
		"restore_site_from_files",
		"restore_site",
		"archive",
	]
	if creation_failed and function_name not in allowed_actions_after_creation_failure:
		frappe.throw(
			_(
				"Site action '{0}' is blocked because site creation has failed. Please restore from a backup or drop this site to create a new one."
			).format(frappe.bold(action_name_refined))
		)


def site_cleanup_after_archive(site):
	# DNS removal reads the Site Domain rows, so it must run before they are deleted
	delete_site_subdomain(site)
	delete_site_domains(site)
	release_name(site)


def delete_site_subdomain(site_name):
	site: Site = frappe.get_doc("Site", site_name)
	if site.is_on_standalone:
		proxy_server = site.server
	else:
		proxy_server = frappe.get_value("Server", site.server, "proxy_server")
	site.remove_dns_record(proxy_server)


def delete_site_domains(site):
	domains = frappe.get_all("Site Domain", {"site": site})
	frappe.db.set_value("Site", site, "host_name", None)
	for domain in domains:
		frappe.delete_doc("Site Domain", domain.name)


def release_name(name):
	if ".archived" in name:
		return
	new_name = f"{name}.archived"
	new_name = append_number_if_name_exists("Site", new_name, separator=".")
	frappe.rename_doc("Site", name, new_name)


def process_fetch_database_table_schema_job_update(job):
	key_for_schema = f"database_table_schema__data:{job.site}"
	key_for_schema_status = (
		f"database_table_schema__status:{job.site}"  # 1 - loading, 2 - done, None - not available
	)

	if job.status in ["Failure", "Delivery Failure"]:
		frappe.cache().delete_value(key_for_schema)
		frappe.cache().delete_value(key_for_schema_status)
		return

	if job.status == "Success":
		"""
		Support old agent versions
		Remove this once all agents are updated
		"""
		data = json.loads(job.data)
		is_old_agent = False

		if len(data) > 0 and isinstance(data[next(iter(data.keys()))], list):
			is_old_agent = True

		if is_old_agent:
			data_copy = data.copy()
			data = {}
			for key, value in data_copy.items():
				data[key] = {
					"columns": value,
					"size": {
						"data_length": 0,
						"index_length": 0,
						"data_free": 0,
						"total_size": 0,
					},  # old agent api doesn't have size info
				}
				for column in data[key]["columns"]:
					column["index_info"] = {
						"index_usage": {x: 0 for x in column["indexes"]},  # just fill some dummy value
						"indexes": column["indexes"],
						"is_indexed": len(column["indexes"]) > 0,
					}

		frappe.cache().set_value(key_for_schema, json.dumps(data), expires_in_sec=6000)
		frappe.cache().set_value(key_for_schema_status, 2, expires_in_sec=6000)


def update_backup_restoration_test_status(job, updated_status):
	status_map = {
		"Active": "Success",
		"Broken": "Failure",
		"Installing": "Running",
		"Pending": "Running",
	}

	backup_tests = frappe.get_all(
		"Backup Restoration Test",
		dict(test_site=job.site, status="Running"),
		pluck="name",
	)
	if not backup_tests:
		return
	frappe.db.set_value(
		"Backup Restoration Test",
		backup_tests[0],
		"status",
		status_map[updated_status],
	)
	frappe.db.commit()
	if status_map[updated_status] == "Failure":
		from press.press.doctype.backup_restoration_test.backup_test import (
			alert_backup_restoration_test_failure,
		)

		url = frappe.utils.get_url_to_form("Backup Restoration Test", backup_tests[0])
		alert_backup_restoration_test_failure(f"Test site {job.site} is broken: {url}")


def process_new_site_job_update(job):  # noqa: C901
	site_status = frappe.get_value("Site", job.site, "status", for_update=True)

	other_job_types = {
		"Add Site to Upstream": ("New Site", "New Site from Backup"),
		"New Site": ("Add Site to Upstream",),
		"New Site from Backup": ("Add Site to Upstream",),
	}[job.job_type]

	first = job.status
	second = frappe.get_value(
		"Agent Job",
		{"job_type": ("in", other_job_types), "site": job.site},
		"status",
		for_update=True,
	)

	if "Success" == first == second:
		updated_status = "Active"
		site = Site("Site", job.site)
		is_unified_server = frappe.db.get_value("Server", site.server, "is_unified_server")
		# Only noticed this on unified servers
		if is_unified_server:
			Agent(site.server).create_database_access_credentials(
				site=site
			)  # In case the permissions are missing correct them

		site.sync_apps()  # Sync apps for this site as well to reflect dependant apps
		marketplace_app_hook(site=site, op="install")
		# Status is set via db.set_value below, bypassing on_update ->
		# update_subscription. Re-enable the subscription explicitly so a site
		# that recovers from a failed creation (retry / restore) starts billing
		# again — the counterpart to disabling it on failure (#6110).
		site.enable_subscription()
	elif "Failure" in (first, second) or "Delivery Failure" in (first, second):
		updated_status = "Broken"
		frappe.db.set_value("Site", job.site, "creation_failed", frappe.utils.now())
		# Status is set via db.set_value below, which bypasses on_update ->
		# update_subscription. Disable the subscription explicitly so the user
		# isn't billed for a site that never came up (#6110).
		Site("Site", job.site).disable_subscription()
	elif "Running" in (first, second):
		updated_status = "Installing"
	else:
		updated_status = "Pending"

	if updated_status != site_status:
		update_backup_restoration_test_status(job, updated_status)
		frappe.db.set_value("Site", job.site, "status", updated_status)
		create_site_status_update_webhook_event(job.site)

	if job.status == "Success":
		request_data = json.loads(job.request_data)
		if "create_user" in request_data:
			frappe.db.set_value("Site", job.site, "additional_system_user_created", True)
			frappe.db.commit()

	# Update in product trial request
	if job.job_type in ("New Site", "Add Site to Upstream") and updated_status in (
		"Active",
		"Broken",
	):
		update_product_trial_request_status_based_on_site_status(
			job.site, updated_status == "Active", job.data
		)

	# check if new bench related to a site group deploy
	site_group_deploy = frappe.db.get_value(
		"Site Group Deploy",
		{
			"site": job.site,
			"status": "Creating Site",
		},
	)
	if site_group_deploy:
		frappe.get_doc("Site Group Deploy", site_group_deploy).update_site_group_deploy_on_process_job(job)


def update_product_trial_request_status_based_on_site_status(site, is_site_active, error=None):
	records = frappe.get_list("Product Trial Request", filters={"site": site}, fields=["name"])
	if not records:
		return
	product_trial_request = frappe.get_doc("Product Trial Request", records[0].name, for_update=True)
	if is_site_active:
		product_trial_request.prefill_setup_wizard_data()
		product_trial_request.update_status_from_agent_jobs()
	else:
		product_trial_request.status = "Error"
		product_trial_request.error = error
		product_trial_request.save(ignore_permissions=True)


def process_complete_setup_wizard_job_update(job):
	records = frappe.get_list("Product Trial Request", filters={"site": job.site}, fields=["name"])
	if not records:
		return
	product_trial_request = frappe.get_doc("Product Trial Request", records[0].name, for_update=True)
	if job.status == "Success":
		frappe.db.set_value("Site", job.site, "additional_system_user_created", True)
		if frappe.get_all("Site Domain", filters={"site": job.site, "status": ["!=", "Active"]}):
			product_trial_request.status = "Adding Domain"
			product_trial_request.save(ignore_permissions=True)
		else:
			product_trial_request.update_status_from_agent_jobs()
	elif job.status in ("Failure", "Delivery Failure"):
		product_trial_request.status = "Error"
		product_trial_request.save(ignore_permissions=True)


def process_add_domain_job_update(job):
	records = frappe.get_list("Product Trial Request", filters={"site": job.site}, fields=["name"])
	if not records:
		return

	product_trial_request = frappe.get_doc("Product Trial Request", records[0].name, for_update=True)
	if job.status == "Success":
		if product_trial_request.status == "Site Created":
			return

		product_trial_request.update_status_from_agent_jobs()

		site_domain = json.loads(job.request_data).get("domain")
		site = Site("Site", job.site)
		auto_generated_domain = site.host_name
		site.host_name = site_domain
		site.save()
		site.set_redirect(auto_generated_domain)

	elif job.status in ("Failure", "Delivery Failure"):
		# temporarily retry to avoid race condition
		if job.status == "Failure" and int(job.retry_count) < 1:
			job.db_set("retry_count", job.retry_count + 1)
			job.retry_in_place()
		else:
			product_trial_request.update_status_from_agent_jobs(job.data)


def get_remove_step_status(job):
	remove_step_name = {
		"Archive Site": "Archive Site",
		"Remove Site from Upstream": "Remove Site File from Upstream Directory",
	}[job.job_type]

	status = frappe.db.get_value(
		"Agent Job Step",
		{"step_name": remove_step_name, "agent_job": job.name},
		"status",
		for_update=True,
	)

	if status == "Skipped" and job.status != "Success":
		# The step never ran. The job died before it, so nothing was removed.
		status = "Failure"
	return status


def get_finished_backup_restoration_tests(site: str) -> list[str]:
	return frappe.get_all(
		"Backup Restoration Test",
		dict(test_site=site, status=("in", ("Success", "Archive Failed"))),
		pluck="name",
	)


def update_finished_backup_restoration_test(site: str, status: str):
	backup_tests = get_finished_backup_restoration_tests(site)

	if not backup_tests:
		return
	if status == "Archived":
		frappe.db.set_value(
			"Backup Restoration Test",
			backup_tests[0],
			"status",
			"Archive Successful",
		)
	elif status == "Broken":
		frappe.db.set_value("Backup Restoration Test", backup_tests[0], "status", "Archive Failed")


def get_new_status_for_archive_attempted_site(job: AgentJob, other_job: AgentJob) -> str:
	first = get_remove_step_status(job)
	second = get_remove_step_status(other_job)

	if (
		("Success" == first == second)
		or ("Skipped" == first == second)
		or sorted(("Success", "Skipped")) == sorted((first, second))
	):
		updated_status = "Archived"
	elif "Failure" in (first, second):
		updated_status = "Broken"
	elif "Delivery Failure" == first == second:
		updated_status = "Active"
	elif "Delivery Failure" in (first, second):
		updated_status = "Broken"
	else:
		updated_status = "Pending"

	return updated_status


def process_archive_site_job_update(job: "AgentJob"):
	with suppress(Exception):
		is_secondary_server = frappe.db.get_value("Server", job.upstream, "is_secondary")
		if is_secondary_server:
			return

	site_status = frappe.get_value("Site", job.site, "status", for_update=True)

	other_job_type = {
		"Remove Site from Upstream": "Archive Site",
		"Archive Site": "Remove Site from Upstream",
	}[job.job_type]

	try:
		other_job = frappe.get_last_doc(
			"Agent Job",
			filters={"job_type": other_job_type, "site": job.site},
			for_update=True,
		)

	except frappe.DoesNotExistError:
		# Site is already renamed, the other job beat us to it
		# Our work is done
		return

	updated_status = get_new_status_for_archive_attempted_site(job, other_job)

	if updated_status == site_status:
		return
	frappe.db.set_value(
		"Site",
		str(job.site),
		{"status": updated_status, "archive_failed": updated_status != "Archived"},
	)
	update_finished_backup_restoration_test(str(job.site), updated_status)
	if updated_status != "Archived":
		return
	from press.press.doctype.site_backup.site_backup import _create_site_backup_from_agent_job

	# The backup is in the Archive Site job, even when the upstream job finishes last
	archive_job = job if job.job_type == "Archive Site" else other_job
	_create_site_backup_from_agent_job(archive_job)

	site = Site("Site", job.site)
	site.delete_physical_backups()
	site.delete_offsite_backups()
	frappe.db.set_value(
		"Site Backup",
		{"site": job.site, "offsite": False},
		"files_availability",
		"Unavailable",
	)

	site_cleanup_after_archive(job.site)


def process_install_app_site_job_update(job):
	updated_status = {
		"Pending": "Pending",
		"Running": "Installing",
		"Success": "Active",
		"Failure": "Active",
		"Delivery Failure": "Active",
	}[job.status]

	site = Site("Site", job.site)

	if job.status == "Success":
		# Always sync apps on success to ensure installed app is shown
		site.sync_apps()

	if updated_status != site.status:
		frappe.db.set_value("Site", job.site, "status", updated_status)
		create_site_status_update_webhook_event(job.site)


def process_uninstall_app_site_job_update(job):
	from press.press.doctype.site_backup.site_backup import _create_site_backup_from_agent_job

	updated_status = {
		"Pending": "Pending",
		"Running": "Installing",
		"Success": "Active",
		"Failure": "Active",
		"Delivery Failure": "Active",
	}[job.status]

	site_status = frappe.get_value("Site", job.site, "status")
	_create_site_backup_from_agent_job(job)
	if updated_status != site_status:
		site = Site("Site", job.site)
		site.sync_apps()
		frappe.db.set_value("Site", job.site, "status", updated_status)
		create_site_status_update_webhook_event(job.site)


def process_marketplace_hooks_for_backup_restore(apps_from_backup: set[str], site: Site):
	site_apps = set([app.app for app in site.apps])
	apps_to_uninstall = site_apps - apps_from_backup
	for app in apps_from_backup:
		if (
			frappe.get_cached_value("Marketplace App", app, "subscription_type") == "Free"
		):  # like india_compliance; no need to check subscription
			marketplace_app_hook(app=app, site=site, op="install")
	for app in apps_to_uninstall:
		if (
			frappe.get_cached_value("Marketplace App", app, "subscription_type") == "Free"
		):  # like india_compliance; no need to check subscription
			marketplace_app_hook(app=app, site=site, op="uninstall")


def get_status_after_restore(job_status: str, hold: str | None) -> str:
	"""A restore that did not run keeps the hold. A restore that ran lifts a deactivation, not a suspension."""
	if hold == "Suspended" and job_status in ("Success", "Delivery Failure"):
		return "Suspended"
	if hold == "Inactive" and job_status == "Delivery Failure":
		return "Inactive"
	return {
		"Pending": "Pending",
		"Running": "Installing",
		"Success": "Active",
		"Failure": "Broken",
		"Delivery Failure": "Active",
	}[job_status]


def process_restore_job_update(job, force=False):
	"""
	force: force updates apps table sync
	"""
	site = Site("Site", job.site)
	hold = site.get_restore_hold()
	updated_status = get_status_after_restore(job.status, hold)

	if force or updated_status != site.status:
		if job.status == "Success":
			apps_from_backup: list[str] = [line.split()[0] for line in job.output.splitlines() if line]
			is_unified_server = frappe.db.get_value("Server", site.server, "is_unified_server")
			# Only noticed this on unified servers
			if is_unified_server:
				Agent(site.server).create_database_access_credentials(
					site=site
				)  # In case the permissions are missing correct them
			process_marketplace_hooks_for_backup_restore(set(apps_from_backup), site)
			# The agent has put the keys of the backup's config file on the site
			site.set_encryption_keys(
				json.loads(job.request_data or "{}").get("sanitized_config_content") or {}
			)
			site.set_apps(apps_from_backup)
			site.db_set("creation_failed", None)
			site.db_set("fatal_site_update", None)
			site.db_set("database_name", None)
			site.activate_after_restore()

		elif job.status == "Failure":
			frappe.db.set_value("Site", job.site, "creation_failed", frappe.utils.now())
		if hold == "Suspended" and job.status in ("Success", "Failure", "Delivery Failure"):
			site.keep_suspension_after_restore(restore_ran=job.status != "Delivery Failure")
		frappe.db.set_value("Site", job.site, "status", updated_status)
		create_site_status_update_webhook_event(job.site)


def process_reinstall_site_job_update(job):
	updated_status = {
		"Pending": "Pending",
		"Running": "Installing",
		"Success": "Active",
		"Failure": "Broken",
		"Delivery Failure": "Active",
	}[job.status]

	site_status = frappe.get_value("Site", job.site, "status")
	if updated_status != site_status:
		frappe.db.set_value("Site", job.site, "status", updated_status)
		create_site_status_update_webhook_event(job.site)
	if job.status == "Success":
		site = Site("Site", job.site)
		frappe.db.set_value("Site", site.name, "setup_wizard_complete", 0)
		frappe.db.set_value("Site", site.name, "database_name", None)
		frappe.db.set_value("Site", site.name, "additional_system_user_created", False)
		is_unified_server = frappe.db.get_value("Server", site.server, "is_unified_server")
		# Only noticed this on unified servers
		if is_unified_server:
			Agent(site.server).create_database_access_credentials(
				site=site
			)  # In case the permissions are missing correct them


def process_migrate_site_job_update(job):
	updated_status = {
		"Pending": "Pending",
		"Running": "Updating",
		"Success": "Active",
		"Failure": "Broken",
		"Delivery Failure": "Active",
	}[job.status]

	if updated_status == "Active":
		site = Site("Site", job.site)
		if site.status_before_update:
			site.reset_previous_status(fix_broken=True)
			return
	site_status = frappe.get_value("Site", job.site, "status")
	if updated_status != site_status:
		frappe.db.set_value("Site", job.site, "status", updated_status)
		create_site_status_update_webhook_event(job.site)


def get_rename_step_status(job):
	rename_step_name = {
		"Rename Site": "Rename Site",
		"Rename Site on Upstream": "Rename Site File in Upstream Directory",
	}[job.job_type]

	return frappe.db.get_value(
		"Agent Job Step",
		{"step_name": rename_step_name, "agent_job": job.name},
		"status",
		for_update=True,
	)


def process_rename_site_job_update(job):  # noqa: C901
	site_status = frappe.get_value("Site", job.site, "status", for_update=True)

	other_job_type = {
		"Rename Site": "Rename Site on Upstream",
		"Rename Site on Upstream": "Rename Site",
	}[job.job_type]

	if job.job_type == "Rename Site" and job.status == "Success":
		request_data = json.loads(job.request_data)
		if "create_user" in request_data:
			frappe.db.set_value("Site", job.site, "additional_system_user_created", True)

	try:
		other_job = frappe.get_last_doc(
			"Agent Job",
			filters={"job_type": other_job_type, "site": job.site},
			for_update=True,
		)
	except frappe.DoesNotExistError:
		# Site is already renamed, he other job beat us to it
		# Our work is done
		return

	first = get_rename_step_status(job)
	second = get_rename_step_status(other_job)

	if "Success" == first == second:
		update_records_for_rename(job)
		# update job obj with new name
		job.reload()
		updated_status = "Active"

	elif "Failure" in (first, second):
		updated_status = "Broken"
	elif "Delivery Failure" == first == second:
		updated_status = "Active"
	elif "Delivery Failure" in (first, second):
		updated_status = "Broken"
	elif "Running" in (first, second):
		updated_status = "Updating"
	else:
		updated_status = "Pending"

	if updated_status != site_status:
		frappe.db.set_value("Site", job.site, "status", updated_status)
		create_site_status_update_webhook_event(job.site)


def process_move_site_to_bench_job_update(job):
	updated_status = {
		"Pending": "Pending",
		"Running": "Updating",
		"Failure": "Broken",
	}.get(job.status)
	if job.status in ("Success", "Failure"):
		dest_bench = json.loads(job.request_data).get("target")
		dest_group = frappe.db.get_value("Bench", dest_bench, "group")

		move_site_step_status = frappe.db.get_value(
			"Agent Job Step",
			{"step_name": "Move Site", "agent_job": job.name},
			"status",
		)
		if move_site_step_status == "Success":
			frappe.db.set_value("Site", job.site, "bench", dest_bench)
			frappe.db.set_value("Site", job.site, "group", dest_group)
	if updated_status:
		frappe.db.set_value("Site", job.site, "status", updated_status)
		create_site_status_update_webhook_event(job.site)
		return
	if job.status == "Success":
		site = Site("Site", job.site)
		site.reset_previous_status(fix_broken=True)


def update_records_for_rename(job):
	"""Update press records for successful site rename."""
	data = json.loads(job.request_data)
	new_name = data["new_name"]
	if new_name == job.site:  # idempotency
		return

	site = frappe.get_doc("Site", job.site, for_update=True)
	if site.host_name == job.site:
		# Host name already updated in f server, no need to create another job
		site._update_configuration({"host_name": f"https://{new_name}"})
		site.db_set("host_name", new_name)

	frappe.rename_doc("Site", job.site, new_name)
	frappe.rename_doc("Site Domain", job.site, new_name)


def process_restore_tables_job_update(job):
	updated_status = {
		"Pending": "Pending",
		"Running": "Updating",
		"Success": "Active",
		"Failure": "Broken",
		"Delivery Failure": "Broken",
	}[job.status]

	site_status = frappe.get_value("Site", job.site, "status")
	if updated_status != site_status:
		if updated_status == "Active":
			site = Site("Site", job.site)
			fatal_update = site.fatal_site_update
			site.reset_previous_status(fix_broken=True)
			if fatal_update:
				# The site is back up, but the update itself failed for good. Keep it Fatal and
				# just mark the cause resolved (this also clears the site's fatal_site_update).
				site_update = frappe.get_doc("Site Update", fatal_update)
				site_update.set_cause_of_failure_is_resolved()
				site_update.restore_max_statement_time()
		else:
			frappe.db.set_value("Site", job.site, "status", updated_status)
			create_site_status_update_webhook_event(job.site)
			# A failed recovery fallback ends here; put back any bumped max_statement_time.
			if job.status in ("Failure", "Delivery Failure") and (
				fatal_update := frappe.db.get_value("Site", job.site, "fatal_site_update")
			):
				frappe.get_doc("Site Update", fatal_update).restore_max_statement_time()


def process_create_user_job_update(job):
	if job.status == "Success":
		frappe.db.set_value("Site", job.site, "additional_system_user_created", True)
		update_product_trial_request_status_based_on_site_status(job.site, True)
	elif job.status in ("Failure", "Delivery Failure"):
		update_product_trial_request_status_based_on_site_status(job.site, False, job.data)


get_permission_query_conditions = get_permission_query_conditions_for_doctype("Site")


def prepare_site(site: str, subdomain: str | None = None) -> dict:
	# prepare site details
	doc = frappe.get_doc("Site", site)
	site_name = subdomain if subdomain else "brt-" + doc.subdomain
	app_plans = [app.app for app in doc.apps]
	backups = frappe.get_all(
		"Site Backup",
		dict(status="Success", site=site, files_availability="Available", offsite=1),
		pluck="name",
	)
	if not backups:
		frappe.throw(
			"Backup Files not found. Please reach out to us at <a href='https://support.frappe.io'>support.frappe.io</a>"
		)
	backup = frappe.get_doc("Site Backup", backups[0])

	files = {
		"config": backup.remote_config_file,
		"database": backup.remote_database_file,
		"public": backup.remote_public_file,
		"private": backup.remote_private_file,
	}
	return {
		"domain": frappe.db.get_single_value("Press Settings", "domain"),
		"plan": doc.plan,
		"name": site_name,
		"group": doc.group,
		"selected_app_plans": {},
		"apps": app_plans,
		"files": files,
	}


@frappe.whitelist()
def options_for_new(group: str | None = None, selected_values=None) -> dict:
	domain = frappe.db.get_single_value("Press Settings", "domain")
	selected_values = frappe.parse_json(selected_values) if selected_values else frappe._dict()

	versions = []
	bench = None
	apps: list[dict] = []
	clusters = []

	versions_filters: dict[str, Any] = {"public": True}
	if not group:
		versions_filters.update({"status": ("!=", "End of Life")})

	versions = frappe.db.get_all(
		"Frappe Version",
		["name", "default", "status", "number"],
		versions_filters,
		order_by="number desc",
	)
	for v in versions:
		v.label = v.name
		v.value = v.name

	if selected_values.version:
		bench = _get_bench_for_new(selected_values.version)
		apps = _get_apps_of_bench(selected_values.version, bench) if bench else []
		cluster_names = unique(
			frappe.db.get_all(
				"Bench",
				filters={"candidate": frappe.db.get_value("Bench", bench, "candidate")},
				pluck="cluster",
			)
		)
		clusters = frappe.db.get_all(
			"Cluster",
			filters={"name": ("in", cluster_names), "public": True},
			fields=["name", "title", "image", "beta"],
		)
		for cluster in clusters:
			cluster.label = cluster.title
			cluster.value = cluster.name

	return {
		"domain": domain,
		"bench": bench,
		"versions": versions,
		"apps": apps,
		"clusters": clusters,
	}


def _get_bench_for_new(version):
	restricted_release_group_names = frappe.db.get_all(
		"Site Plan Release Group",
		pluck="release_group",
		filters={"parenttype": "Site Plan", "parentfield": "release_groups"},
	)
	release_group = frappe.db.get_value(
		"Release Group",
		fieldname=["name", "`default`", "title"],
		filters={
			"enabled": 1,
			"public": 1,
			"version": version,
			"name": ("not in", restricted_release_group_names),
		},
		order_by="creation desc",
		as_dict=1,
	)
	if not release_group:
		return None

	return frappe.db.get_value(
		"Bench",
		filters={"status": "Active", "group": release_group.name},
		order_by="creation desc",
	)


def _get_apps_of_bench(version, bench):
	team = frappe.local.team().name
	bench_apps = frappe.db.get_all("Bench App", {"parent": bench}, pluck="source")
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
		filters={"name": ("in", bench_apps), "frappe": 0},
		or_filters={"public": True, "team": team},
	)
	for app in app_sources:
		app.label = app.app_title
		app.value = app.app
	apps = sorted(app_sources, key=lambda x: bench_apps.index(x.name))
	marketplace_apps = frappe.db.get_all(
		"Marketplace App",
		fields=["title", "image", "description", "app", "route"],
		filters={"app": ("in", [app.app for app in apps])},
	)
	for app in apps:
		marketplace_details = find(marketplace_apps, lambda x: x.app == app.app)
		if marketplace_details:
			app.update(marketplace_details)
			app.plans = get_plans_for_app(app.app, version)
	return apps


def sync_sites_setup_wizard_complete_status():
	team_name = frappe.get_value("Team", {"user": "Administrator"}, "name")
	sites = frappe.get_all(
		"Site",
		filters={
			"status": "Active",
			"setup_wizard_complete": 0,
			"setup_wizard_status_check_retries": ("<", 18),
			"setup_wizard_status_check_next_retry_on": ("<=", frappe.utils.now()),
			"team": ("!=", team_name),
		},
		pluck="name",
		order_by="RAND()",
		limit=100,
	)
	for site in sites:
		frappe.enqueue(
			"press.press.doctype.site.site.fetch_setup_wizard_complete_status_if_site_exists",
			site=site,
			queue="sync",
			job_id=f"fetch_setup_wizard_complete_status:{site}",
			deduplicate=True,
		)


def fetch_setup_wizard_complete_status_if_site_exists(site):
	if not frappe.db.exists("Site", site):
		return
	with suppress(frappe.DoesNotExistError):
		frappe.get_doc("Site", site).fetch_setup_wizard_complete_status()


def create_site_status_update_webhook_event(site: str):
	record = frappe.get_doc("Site", site)
	if record.team == "Administrator":
		return
	create_webhook_event("Site Status Update", record, record.team)


def get_suspended_time(site: str):
	return frappe.get_all(
		"Site Activity",
		filters={"site": site, "action": "Suspend Site"},
		fields=["creation"],
		limit=1,
		order_by="creation desc",
	)[0].creation


def archive_suspended_sites():
	from press.account_deletion.schedule import get_teams_scheduled_for_deletion

	archive_at_once = 6
	archive_threshold = frappe.utils.add_to_date(frappe.utils.now(), days=-ARCHIVE_AFTER_SUSPEND_DAYS)

	SiteTable = frappe.qb.DocType("Site")

	query = (
		frappe.qb.from_(SiteTable)
		.where(
			(SiteTable.status == "Suspended")
			& (SiteTable.suspended_at.isnotnull())
			& (SiteTable.suspended_at <= archive_threshold)
		)
		.select(SiteTable.name, SiteTable.bench)
		.limit(archive_at_once)
	)
	# The account deletion archives these itself, without an offsite backup
	if teams := get_teams_scheduled_for_deletion():
		query = query.where(SiteTable.team.notin(teams))
	sites_to_drop = query.run(as_dict=True)

	for site_dict in sites_to_drop:
		try:
			if frappe.db.get_value("Bench", site_dict.bench, "managed_database_service"):
				continue

			site = Site("Site", site_dict.name)
			site.archive(reason="Archive suspended site")
			frappe.db.commit()
		except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
			frappe.db.rollback()
		except Exception:
			frappe.log_error(title="Suspended Site Archival Error")
			frappe.db.rollback()


def notify_sites_before_archival():
	notify_threshold = frappe.utils.add_to_date(
		frappe.utils.now(), days=-(ARCHIVE_AFTER_SUSPEND_DAYS - NOTIFY_BEFORE_ARCHIVAL_DAYS)
	)
	archive_threshold = frappe.utils.add_to_date(frappe.utils.now(), days=-ARCHIVE_AFTER_SUSPEND_DAYS)

	SiteTable = frappe.qb.DocType("Site")
	sites_to_notify = (
		frappe.qb.from_(SiteTable)
		.where(
			(SiteTable.status == "Suspended")
			& (SiteTable.suspended_at.isnotnull())
			& (SiteTable.suspended_at <= notify_threshold)
			& (SiteTable.suspended_at > archive_threshold)
		)
		.select(SiteTable.name, SiteTable.bench, SiteTable.host_name)
		.run(as_dict=True)
	)

	for site_dict in sites_to_notify:
		if frappe.db.get_value("Bench", site_dict.bench, "managed_database_service"):
			continue
		notify_site_scheduled_for_archival(site_dict)


def notify_site_scheduled_for_archival(site: frappe._dict):
	try:
		if frappe.db.exists(
			"Site Activity",
			{
				"site": site.name,
				"action": "Archive Notification",
				"creation": [">=", frappe.utils.add_to_date(frappe.utils.now(), days=-7)],
			},
		):
			return

		frappe.sendmail(
			recipients=get_communication_info("Email", "Site Activity", "Site", site.name),
			subject=f"Alert: Your site {site.host_name or site.name} will be archived in {NOTIFY_BEFORE_ARCHIVAL_DAYS} days",
			template="notify_before_site_archival",
			args={
				"site_name": site.host_name or site.name,
				"site_archive_notification_days": NOTIFY_BEFORE_ARCHIVAL_DAYS,
			},
			reference_doctype="Site",
			reference_name=site.name,
		)
		log_site_activity(
			site.name,
			"Archive Notification",
			f"Notified user about pending archival in {NOTIFY_BEFORE_ARCHIVAL_DAYS} days",
		)
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="Site Archive Notification Error")


def get_days_left_before_usage_suspension(site_usage_exceeded_on) -> int:
	"""Days until suspend_sites_exceeding_disk_usage suspends a site that stays above its plan limits."""
	days_exceeded = frappe.utils.date_diff(frappe.utils.nowdate(), site_usage_exceeded_on) or 0
	return max(SUSPEND_AFTER_USAGE_EXCEEDED_DAYS - days_exceeded, 0)


def get_usage_limit_email_links(site: str, team: str) -> dict:
	"""Dashboard links for the storage limit emails. Troubleshoot shows only for teams that can open it."""
	dashboard = f"{frappe.utils.get_url()}/dashboard"
	can_use_troubleshoot = frappe.get_cached_doc("Team", team).can_use_troubleshoot() if team else False
	return {
		"plan_link": f"{dashboard}/sites/{site}",
		"prune_logs_link": f"{dashboard}/sites/{site}/actions?action=Prune%20old%20logs",
		"troubleshoot_link": f"{dashboard}/troubleshoot" if can_use_troubleshoot else None,
	}


def send_storage_limit_early_warning():
	"""Warn sites on shared servers that use STORAGE_LIMIT_EARLY_WARNING_PERCENT or more of a plan limit.

	A site gets this email at most once in STORAGE_LIMIT_EARLY_WARNING_REPEAT_DAYS. A site above the limit
	gets the daily warning from send_warning_mail_regarding_sites_exceeding_disk_usage instead.
	"""
	if not frappe.db.get_single_value("Press Settings", "enforce_storage_limits"):
		return

	free_teams = frappe.get_all("Team", filters={"free_account": True, "enabled": True}, pluck="name")
	public_servers = frappe.get_all("Server", filters={"public": 1}, pluck="name")
	sites = frappe.get_all(
		"Site",
		filters={
			"status": "Active",
			"free": False,
			"team": ("not in", free_teams),
			"server": ("in", public_servers),
			"site_usage_exceeded": 0,
			"disable_site_usage_exceed_check": 0,
		},
		or_filters={
			"current_disk_usage": (">=", STORAGE_LIMIT_EARLY_WARNING_PERCENT),
			"current_database_usage": (">=", STORAGE_LIMIT_EARLY_WARNING_PERCENT),
		},
		fields=["name", "team", "current_disk_usage", "current_database_usage"],
	)

	for site in sites:
		if has_job_timeout_exceeded():
			break
		if max(site.current_disk_usage or 0, site.current_database_usage or 0) > SITE_USAGE_LIMIT_PERCENT:
			# check_if_disk_usage_exceeded flags this site on the next usage sync
			continue
		message_id = notice_message_id("storage-limit-early-warning", site.team, {"site": site.name})
		if find_recent_notice_dispatch(message_id, STORAGE_LIMIT_EARLY_WARNING_REPEAT_DAYS):
			continue
		try:
			frappe.sendmail(
				recipients=get_communication_info("Email", "Site Activity", "Site", site.name),
				subject=f"Site {site.name} is close to its plan limits",
				template="site_nearing_disk_usage_limit",
				args={
					"site": site.name,
					"current_disk_usage": site.current_disk_usage or 0,
					"current_database_usage": site.current_database_usage or 0,
					"threshold": STORAGE_LIMIT_EARLY_WARNING_PERCENT,
					"suspend_after_days": SUSPEND_AFTER_USAGE_EXCEEDED_DAYS,
					**get_usage_limit_email_links(site.name, site.team),
				},
				reference_doctype="Site",
				reference_name=site.name,
				message_id=message_id,
			)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(
				title="Storage Limit Early Warning Error", reference_doctype="Site", reference_name=site.name
			)


def send_warning_mail_regarding_sites_exceeding_disk_usage():
	if not frappe.db.get_single_value("Press Settings", "enforce_storage_limits"):
		return

	free_teams = frappe.get_all("Team", filters={"free_account": True, "enabled": True}, pluck="name")
	sites_with_no_mail_sent_previously = frappe.get_all(
		"Site",
		filters={
			"status": "Active",
			"free": False,
			"team": ("not in", free_teams),
			"site_usage_exceeded": 1,
			"last_site_usage_warning_mail_sent_on": ("is", "not set"),
		},
		pluck="name",
	)

	sites_with_recurring_alerts = frappe.get_all(
		"Site",
		filters={
			"status": "Active",
			"free": False,
			"team": ("not in", free_teams),
			"site_usage_exceeded": 1,
			"last_site_usage_warning_mail_sent_on": ("<", frappe.utils.nowdate()),
		},
		pluck="name",
	)

	sites = list(set(sites_with_no_mail_sent_previously + sites_with_recurring_alerts))

	for site in sites:
		if has_job_timeout_exceeded():
			break
		try:
			site_info = frappe.get_value(
				"Site",
				site,
				["team", "current_disk_usage", "current_database_usage", "site_usage_exceeded_on"],
				as_dict=True,
			)
			if (
				site_info.current_disk_usage <= SITE_USAGE_LIMIT_PERCENT
				and site_info.current_database_usage <= SITE_USAGE_LIMIT_PERCENT
			):
				# Final check if site is still exceeding limits
				continue
			frappe.sendmail(
				recipients=get_communication_info("Email", "Site Activity", "Site", site),
				subject=f"Action Required: Site {site} exceeded plan limits",
				template="site_exceeded_disk_usage_warning",
				args={
					"site": site,
					"current_disk_usage": site_info.current_disk_usage,
					"current_database_usage": site_info.current_database_usage,
					"no_of_days_left_to_suspend": get_days_left_before_usage_suspension(
						site_info.site_usage_exceeded_on
					),
					"suspend_after_days": SUSPEND_AFTER_USAGE_EXCEEDED_DAYS,
					**get_usage_limit_email_links(site, site_info.team),
				},
			)
			frappe.db.set_value("Site", site, "last_site_usage_warning_mail_sent_on", frappe.utils.now())
			frappe.db.commit()
		except rq.timeouts.JobTimeoutException:
			frappe.db.rollback()
			return
		except Exception as e:
			print(e)
			frappe.db.rollback()


def suspend_sites_exceeding_disk_usage():
	"""Suspend sites that stay above their database or disk usage limits for SUSPEND_AFTER_USAGE_EXCEEDED_DAYS."""

	if not frappe.db.get_single_value("Press Settings", "enforce_storage_limits"):
		return

	free_teams = frappe.get_all("Team", filters={"free_account": True, "enabled": True}, pluck="name")
	active_sites = frappe.get_all(
		"Site",
		filters={
			"status": "Active",
			"free": False,
			"team": ("not in", free_teams),
			"site_usage_exceeded": 1,
			"site_usage_exceeded_on": (
				"<",
				frappe.utils.add_to_date(frappe.utils.now(), days=-SUSPEND_AFTER_USAGE_EXCEEDED_DAYS),
			),
		},
		fields=["name", "team", "current_database_usage", "current_disk_usage"],
	)

	for site in active_sites:
		if (
			site.current_database_usage > SITE_USAGE_LIMIT_PERCENT
			or site.current_disk_usage > SITE_USAGE_LIMIT_PERCENT
		):
			# Check once again and suspend if still exceeds limits
			site: Site = frappe.get_doc("Site", site.name)
			site.suspend(reason="Site Usage Exceeds Plan limits", skip_reload=True)


def teams_with_sites_nearing_storage_limits(threshold: int) -> dict[str, list[frappe._dict]]:
	"""Map each paying team to its live sites using `threshold`% or more of plan disk or database."""
	free_teams = frappe.get_all("Team", filters={"free_account": True, "enabled": True}, pluck="name")
	sites = frappe.get_all(
		"Site",
		filters={"status": ("in", ["Active", "Inactive"]), "free": False, "team": ("not in", free_teams)},
		or_filters={"current_disk_usage": (">=", threshold), "current_database_usage": (">=", threshold)},
		fields=["name", "team", "plan", "current_disk_usage", "current_database_usage"],
	)
	sites.sort(key=lambda s: max(s.current_disk_usage or 0, s.current_database_usage or 0), reverse=True)
	teams: dict[str, list[frappe._dict]] = {}
	for site in sites:
		if site.team:
			teams.setdefault(site.team, []).append(site)
	return teams


def notify_teams_nearing_storage_limits(
	threshold: int = 100,
	action_url: str = "https://cloud.frappe.io/dashboard",
	duplicate_window_days: int = 3,
	verbose: bool = False,
):
	"""Console-run: email paying teams whose sites use `threshold`% or more of plan disk or database.
	A team already sent this notice within duplicate_window_days is skipped."""
	args = {"threshold": threshold, "action_url": action_url}
	teams = teams_with_sites_nearing_storage_limits(threshold)
	if verbose:
		print(f"Notifying {len(teams)} team(s) with sites at {threshold}% or more of their storage limits")
	for team, sites in teams.items():
		over_limit = any(
			(s.current_disk_usage or 0) >= 100 or (s.current_database_usage or 0) >= 100 for s in sites
		)
		# Keyed on over_limit too, so a near-limit notice doesn't suppress the later over-limit one
		message_id = notice_message_id("storage-limit-notice", team, {**args, "over_limit": over_limit})
		duplicate = find_recent_notice_dispatch(message_id, duplicate_window_days)
		if duplicate:
			if verbose:
				sent_on = frappe.utils.formatdate(duplicate.creation)
				link = frappe.utils.get_url_to_form("Email Queue", duplicate.name)
				print(f"  {team}: not sending this as already sent on ({sent_on}) [{link}]")
			continue
		recipients = get_communication_info("Email", "Site Activity", "Team", team)
		if not recipients:
			if verbose:
				print(f"  skipped {team}: no recipients for {len(sites)} site(s)")
			continue
		noun = "sites" if len(sites) > 1 else "site"
		subject = (
			f"Action needed: your {noun} {'have' if len(sites) > 1 else 'has'} reached the plan's storage limit"
			if over_limit
			else f"Your {noun} {'are' if len(sites) > 1 else 'is'} close to the plan's storage limit"
		)
		frappe.sendmail(
			recipients=recipients,
			subject=subject,
			template="sites_nearing_storage_limits",
			args={**args, "sites": sites, "site_count": len(sites), "over_limit": over_limit},
			reference_doctype="Team",
			reference_name=team,
			message_id=message_id,
		)
		if verbose:
			print(f"  queued {team}: {len(sites)} site(s) -> {', '.join(recipients)}")


def create_subscription_for_trial_sites():
	# Get sites that are in "Site Created" status and has no entry in "Site Plan Change"
	# For those sites, invoke "Create Subscription" that puts entry into "Site Plan Change" and "Subscription"
	ProductTrialRequest = frappe.qb.DocType("Product Trial Request")
	SitePlanChange = frappe.qb.DocType("Site Plan Change")
	ProductTrial = frappe.qb.DocType("Product Trial")
	active_sites = (
		frappe.qb.from_(ProductTrialRequest)
		.select(ProductTrialRequest.site, ProductTrial.trial_plan)
		.left_join(SitePlanChange)
		.on(ProductTrialRequest.site == SitePlanChange.site)
		.left_join(ProductTrial)
		.on(ProductTrialRequest.product_trial == ProductTrial.name)
		.where(ProductTrialRequest.is_subscription_created == 0)
		.where(ProductTrialRequest.site != "")
		.where(SitePlanChange.name.isnull())
		.where(ProductTrialRequest.status == "Site Created")
		.limit(25)
		.run(as_dict=True)
	)
	for trial_site in active_sites:
		if has_job_timeout_exceeded():
			return
		try:
			site: Site = frappe.get_doc("Site", trial_site.site)
			site.create_subscription(trial_site.trial_plan)
			frappe.db.set_value(
				"Product Trial Request",
				{"site": trial_site.site},
				{"is_subscription_created": 1},
				update_modified=False,
			)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			log_error(title="Creating subscription for trial sites", site=trial_site)


def get_updates_between_current_and_next_apps(
	current_apps: DF.Table[BenchApp],
	next_apps: DF.Table[DeployCandidateApp],
):
	from press.utils import get_app_tag

	apps = []
	for app in next_apps:
		bench_app = find(current_apps, lambda x: x.app == app.app)
		current_hash = bench_app.hash if bench_app else None
		source = frappe.get_doc("App Source", app.source)

		will_branch_change = False
		current_branch = source.branch
		if bench_app:
			current_source = frappe.get_doc("App Source", bench_app.source)
			will_branch_change = current_source.branch != source.branch
			current_branch = current_source.branch

		current_tag = (
			get_app_tag(source.repository, source.repository_owner, current_hash) if current_hash else None
		)
		next_hash = app.pullable_hash or app.hash
		apps.append(
			{
				"title": app.title,
				"app": app.app,
				"repository": source.repository,
				"repository_owner": source.repository_owner,
				"repository_url": source.repository_url,
				"branch": source.branch,
				"current_hash": current_hash,
				"current_tag": current_tag,
				"next_hash": next_hash,
				"next_tag": get_app_tag(source.repository, source.repository_owner, next_hash),
				"will_branch_change": will_branch_change,
				"current_branch": current_branch,
				"update_available": not current_hash or current_hash != next_hash,
			}
		)
	return apps


def archive_creation_failed_sites():
	creation_failure_retention_date = frappe.utils.add_days(
		frappe.utils.now(), -CREATION_FAILURE_RETENTION_DAYS
	)

	filters = [
		["creation_failed", "!=", None],
		["creation_failed", "<", creation_failure_retention_date],
		["status", "=", "Broken"],
		# archive_broken_standby_sites archives these without the backup that fails on them
		["is_standby", "=", 0],
	]

	failed_sites = frappe.db.get_all("Site", filters=filters, fields=["name"], pluck="name")

	for site in failed_sites:
		try:
			site = Site("Site", site)
			site.archive(
				reason=f"Site creation failed and was not restored within {CREATION_FAILURE_RETENTION_DAYS} days"
			)
			frappe.db.commit()
		except Exception:
			frappe.log_error(title="Creation Failed Site Archive Error")
			frappe.db.rollback()


def process_refresh_database_usage_job_update(job: AgentJob):
	if job.status != "Success":
		return
	if not job.site:
		return

	site = Site("Site", job.site)
	with suppress(Exception):
		# Don't throw error on failure of syncing also
		site.sync_info(database_only=True)


def on_doctype_update():
	frappe.db.add_index("Site", ["standby_for_product", "is_standby", "status"])
