# For license information, please see license.txt
from __future__ import annotations

import json
from contextlib import suppress
from functools import cached_property
from itertools import chain
from typing import TYPE_CHECKING, TypedDict, cast
from urllib.parse import urlparse

import frappe
import semantic_version as sv
from frappe import _
from frappe.core.doctype.version.version import get_diff
from frappe.core.utils import find, find_all
from frappe.model.document import Document
from frappe.model.naming import append_number_if_name_exists
from frappe.query_builder.functions import Count
from frappe.utils import cstr, flt, sbool
from frappe.utils.caching import redis_cache
from frappe.utils.data import add_to_date

from press.access.actions import ReleaseGroupActions
from press.access.decorators import action_guard
from press.access.staff_roles import safe_for_readers
from press.agent import Agent
from press.api.client import dashboard_whitelist
from press.api.github import fetch_frappe_branch_major_version, get_apt_dependencies_from_commit
from press.exceptions import ImageNotFoundInRegistry, InsufficientSpaceOnServer, VolumeResizeLimitError
from press.guards import role_guard, team_guard
from press.overrides import get_permission_query_conditions_for_doctype
from press.press.doctype.app.app import new_app
from press.press.doctype.app_source.app_source import AppSource, create_app_source
from press.press.doctype.deploy_candidate.utils import is_suspended
from press.press.doctype.deploy_candidate_build.deploy_candidate_build import create_platform_build_and_deploy
from press.press.doctype.github_installation.github_installation import (
	validate_member_can_use_repository,
	validate_team_can_use_repository,
)
from press.press.doctype.marketplace_app.marketplace_app import (
	validate_frappe_version_for_branch,
)
from press.press.doctype.resource_tag.tag_helpers import TagHelpers
from press.press.doctype.server.server import Server
from press.press.doctype.site_config.site_config import (
	decode_json_config_value,
	decode_number_config_value,
	parse_json_config_value,
)
from press.press.doctype.team_change.pending_request import cancel_transfer_requests, transfer_action
from press.press.doctype.team_change.team_change import request_transfer
from press.utils import (
	fmt_timedelta,
	get_app_tag,
	get_client_blacklisted_keys,
	get_current_team,
	get_last_doc,
	log_error,
)
from press.utils.environment_variable import validate_environment_variable

if TYPE_CHECKING:
	from datetime import datetime
	from typing import Any

	from press.press.doctype.bench.bench import Bench
	from press.press.doctype.team.team import Team
	from press.press.doctype.user_ssh_key.user_ssh_key import UserSSHKey

DEFAULT_DEPENDENCIES = [
	{"dependency": "NVM_VERSION", "version": "0.36.0"},
	{"dependency": "NODE_VERSION", "version": "14.19.0"},
	{"dependency": "PYTHON_VERSION", "version": "3.7"},
	{"dependency": "WKHTMLTOPDF_VERSION", "version": "0.12.5"},
	{"dependency": "BENCH_VERSION", "version": "5.25.1"},
	{"dependency": "PIP_VERSION", "version": "25.2"},
]

SUPPORTED_WKHTMLTOPDF_VERSIONS = ["0.12.5", "0.12.6"]

MAX_REGION_LIMIT = 4


class LastDeployInfo(TypedDict):
	name: str
	status: str
	creation: datetime


class MandatoryAppUpgradeInfo(TypedDict):
	source: str
	release: str


MandatoryAppUpgrade = dict[str, MandatoryAppUpgradeInfo]


if TYPE_CHECKING:
	from press.press.doctype.app.app import App
	from press.press.doctype.app_release.app_release import AppRelease
	from press.press.doctype.bench.bench import Bench
	from press.press.doctype.deploy_candidate.deploy_candidate import DeployCandidate
	from press.press.doctype.deploy_candidate_build.deploy_candidate_build import DeployCandidateBuild


class ReleaseGroup(Document, TagHelpers):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from press.press.doctype.common_site_config.common_site_config import CommonSiteConfig
		from press.press.doctype.release_group_app.release_group_app import ReleaseGroupApp
		from press.press.doctype.release_group_dependency.release_group_dependency import (
			ReleaseGroupDependency,
		)
		from press.press.doctype.release_group_mount.release_group_mount import ReleaseGroupMount
		from press.press.doctype.release_group_package.release_group_package import ReleaseGroupPackage
		from press.press.doctype.release_group_server.release_group_server import ReleaseGroupServer
		from press.press.doctype.release_group_variable.release_group_variable import ReleaseGroupVariable
		from press.press.doctype.resource_tag.resource_tag import ResourceTag

		apps: DF.Table[ReleaseGroupApp]
		bench_config: DF.Code | None
		build_server: DF.Link | None
		central_bench: DF.Check
		check_dependent_apps: DF.Check
		common_site_config: DF.Code | None
		common_site_config_table: DF.Table[CommonSiteConfig]
		compress_app_cache: DF.Check
		default: DF.Check
		dependencies: DF.Table[ReleaseGroupDependency]
		enabled: DF.Check
		environment_variables: DF.Table[ReleaseGroupVariable]
		gunicorn_threads_per_worker: DF.Int
		is_code_server_enabled: DF.Check
		is_push_to_deploy_enabled: DF.Check
		is_redisearch_enabled: DF.Check
		last_dependency_update: DF.Datetime | None
		max_background_workers: DF.Int
		max_gunicorn_workers: DF.Int
		merge_all_rq_queues: DF.Check
		merge_default_and_short_rq_queues: DF.Check
		min_background_workers: DF.Int
		min_gunicorn_workers: DF.Int
		mounts: DF.Table[ReleaseGroupMount]
		packages: DF.Table[ReleaseGroupPackage]
		public: DF.Check
		redis_cache_size: DF.Int
		redis_password: DF.Password | None
		saas_app: DF.Link | None
		saas_bench: DF.Check
		servers: DF.Table[ReleaseGroupServer]
		tags: DF.Table[ResourceTag]
		team: DF.Link
		title: DF.Data
		use_app_cache: DF.Check
		use_delta_builds: DF.Check
		use_rq_workerpool: DF.Check
		version: DF.Link
	# end: auto-generated types

	dashboard_fields = ("title", "version", "apps", "team", "public", "tags")

	# Apps and dependencies move through deploys, not through `set_value`.
	dashboard_editable_fields = ("title",)

	@staticmethod
	def get_list_query(query, filters, **list_args):
		ReleaseGroupServer = frappe.qb.DocType("Release Group Server")
		ReleaseGroup = frappe.qb.DocType("Release Group")
		server = filters.get("server")

		query = (
			query.where(ReleaseGroup.team == frappe.local.team().name)
			.where(ReleaseGroup.enabled == 1)
			.where(outside_archived_clusters())
			.select(
				site_count_query(server).as_("site_count"),
				active_bench_count_query(server).as_("active_benches"),
			)
		)

		# Public groups host new sites for everyone, so only staff see them in the list
		if not frappe.local.system_user():
			query = query.where(ReleaseGroup.public == 0)

		if server:
			query = (
				query.inner_join(ReleaseGroupServer)
				.on(ReleaseGroupServer.parent == ReleaseGroup.name)
				.where(ReleaseGroupServer.server == server)
			)

		return query

	def get_doc(self, doc):
		from press.press.doctype.bench.bench import get_frappe_release_timestamp

		doc.deploy_information = self.deploy_information()
		doc.status = self.status
		doc.actions = self.get_actions()
		doc.are_builds_suspended = are_builds_suspended()
		doc.eol_versions = frappe.db.get_all(
			"Frappe Version",
			filters={"status": "End of Life"},
			fields=["name"],
			order_by="name desc",
			pluck="name",
		)
		last_deployed_bench = frappe.db.get_value(
			"Bench", {"group": self.name, "status": "Active"}, "name", order_by="creation desc"
		)
		doc.frappe_updated_on = get_frappe_release_timestamp(last_deployed_bench)

		if len(self.servers) == 1:
			server = frappe.db.get_value("Server", self.servers[0].server, ["team", "title"], as_dict=True)
			doc.server = self.servers[0].server
			doc.server_title = server.title
			doc.server_team = server.team

		doc.enable_inplace_updates = frappe.get_value(
			"Team",
			self.team,
			"enable_inplace_updates",
		)
		if doc.enable_inplace_updates:
			doc.inplace_update_failed_benches = self.get_inplace_update_failed_benches()

		doc.linked_version_upgrade = frappe.db.exists(
			"Version Upgrade",
			{
				"destination_group": self.name,
				"deploy_private_bench": 1,
				"status": ("in", ["Pending", "Scheduled", "Running"]),
			},
		)

	def get_inplace_update_failed_benches(self):
		return frappe.db.get_all(
			"Bench",
			{"group": self.name, "status": "Active", "last_inplace_update_failed": True},
			pluck="name",
		)

	def get_actions(self):
		return [
			{
				"action": "Rename Bench",
				"description": "Rename the bench",
				"button_label": "Rename",
				"doc_method": "rename",
			},
			transfer_action(
				self,
				{
					"action": "Transfer Bench",
					"description": "Transfer ownership of this bench to another team",
					"button_label": "Transfer",
					"doc_method": "send_change_team_request",
				},
			),
			{
				"action": "Drop Bench",
				"description": "Drop the bench",
				"button_label": "Drop",
				"doc_method": "drop",
				"group": "Dangerous Actions",
			},
		]

	@role_guard.action()
	def validate(self):
		self.validate_title()
		self.validate_frappe_app()
		self.validate_duplicate_app()
		self.validate_new_app_repositories()
		self.validate_servers()
		self.validate_rq_queues()
		self.validate_max_min_workers()
		self.validate_feature_flags()
		self.validate_dependencies()
		self.validate_environment_variables()
		if not self.redis_password:
			self.set_redis_password()

	def set_redis_password(self):
		self.redis_password = frappe.generate_hash(length=32)

	def validate_dependent_apps(self):
		self.add_dependent_apps()

	def add_dependent_apps(self) -> bool:
		app_rows_by_source = {
			app.source: {
				"app": app.app,
				"source": app.source,
				"title": app.title,
				"enable_auto_deploy": app.enable_auto_deploy,
			}
			for app in self.apps
		}
		app_names_in_group = {app.app for app in self.apps}
		source_order = list(app_rows_by_source)
		source_by_name = self.get_app_sources_by_name(source_order)
		required_apps_by_source = self.get_required_apps_by_source(source_order)
		source_by_repository_url = {source.repository_url: source for source in source_by_name.values()}
		apps_added = False

		idx = 0
		while idx < len(source_order):
			batch = source_order[idx:]
			idx = len(source_order)

			missing_repository_urls = {
				repository_url
				for source_name in batch
				for repository_url in required_apps_by_source.get(source_name, [])
				if repository_url not in source_by_repository_url
			}
			if not missing_repository_urls:
				continue

			dependent_sources = self.get_dependent_app_sources(missing_repository_urls)
			selected_app_names = {source.app for source in dependent_sources.values()}
			for repository_url in sorted(missing_repository_urls):
				dependent_source = dependent_sources.get(repository_url)
				if not dependent_source:
					app_name_from_repository_url = self.get_app_name_from_repository_url(repository_url)
					if app_name_from_repository_url in selected_app_names:
						continue
					self.throw_missing_dependent_app_source(app_name_from_repository_url)
					continue

				apps_added = (
					self._append_dependent_source(
						dependent_source,
						repository_url,
						app_rows_by_source,
						source_order,
						source_by_name,
						source_by_repository_url,
						app_names_in_group,
					)
					or apps_added
				)

			new_source_names = [
				source.name
				for source in dependent_sources.values()
				if source.name not in required_apps_by_source
			]
			required_apps_by_source.update(self.get_required_apps_by_source(new_source_names))

		if apps_added:
			self.set("apps", [app_rows_by_source[source] for source in source_order])

		return apps_added

	def get_app_sources_by_name(self, source_names: list[str]) -> dict[str, frappe._dict]:
		if not source_names:
			return {}

		return {
			source.name: source
			for source in frappe.get_all(
				"App Source",
				filters={"name": ("in", source_names)},
				fields=["name", "app", "repository_url", "team", "public"],
			)
		}

	def get_required_apps_by_source(self, source_names: list[str]) -> dict[str, list[str]]:
		required_apps_by_source: dict[str, list[str]] = {source_name: [] for source_name in source_names}
		if not source_names:
			return required_apps_by_source

		for required_app in frappe.get_all(
			"Required Apps",
			filters={"parent": ("in", source_names)},
			fields=["parent", "repository_url"],
			order_by="idx asc",
		):
			required_apps_by_source.setdefault(required_app.parent, []).append(required_app.repository_url)

		return required_apps_by_source

	def _append_dependent_source(
		self,
		dependent_source,
		repository_url: str,
		app_rows_by_source: dict[str, dict[str, str | bool]],
		source_order: list[str],
		source_by_name,
		source_by_repository_url,
		app_names_in_group: set[str],
	) -> bool:
		if dependent_source.app in app_names_in_group:
			return False

		source_by_name[dependent_source.name] = dependent_source
		source_by_repository_url[repository_url] = dependent_source
		source_by_repository_url[dependent_source.repository_url] = dependent_source
		if dependent_source.name not in app_rows_by_source:
			app_rows_by_source[dependent_source.name] = {
				"app": dependent_source.app,
				"source": dependent_source.name,
				"title": dependent_source.app_title,
			}
			source_order.append(dependent_source.name)
			app_names_in_group.add(dependent_source.app)
		return True

	def get_dependent_app_sources(self, repository_urls: set[str]) -> dict[str, AppSource]:
		if not repository_urls:
			return {}

		selected_sources = self._select_dependent_app_sources(repository_urls)
		return {
			repository_url: frappe.get_doc("App Source", source.name)
			for repository_url, source in selected_sources.items()
		}

	def _select_dependent_app_sources(self, repository_urls: set[str]) -> dict[str, frappe._dict]:
		selected_sources_by_app = self._select_one_source_per_app(
			self._get_dependent_app_source_rows(repository_urls, self.version)
		)
		selected_sources_by_repository_url = {
			source.repository_url: source for source in selected_sources_by_app.values()
		}
		missing_repository_urls = {
			repository_url
			for repository_url in repository_urls
			if repository_url not in selected_sources_by_repository_url
		}
		if missing_repository_urls:
			for source in self._select_one_source_per_app(
				self._get_dependent_app_source_rows(missing_repository_urls, self.version)
			).values():
				if source.repository_url not in missing_repository_urls:
					continue
				selected_sources_by_repository_url[source.repository_url] = source

		return {
			repository_url: source
			for repository_url, source in selected_sources_by_repository_url.items()
			if repository_url in repository_urls
		}

	def _select_one_source_per_app(self, sources: list[frappe._dict]) -> dict[str, frappe._dict]:
		selected_sources: dict[str, frappe._dict] = {}
		for source in sources:
			if source.app in selected_sources:
				continue
			selected_sources[source.app] = source
		return selected_sources

	def _get_dependent_app_source_rows(
		self,
		repository_urls: set[str],
		version: str,
	) -> list[frappe._dict]:
		if not repository_urls or not version:
			return []

		AppSource = frappe.qb.DocType("App Source")
		AppSourceVersion = frappe.qb.DocType("App Source Version")
		return (
			frappe.qb.from_(AppSource)
			.join(AppSourceVersion)
			.on(AppSource.name == AppSourceVersion.parent)
			.where(AppSource.public == 1)
			.where(AppSource.enabled == 1)
			.where(AppSource.repository_url.isin(repository_urls))
			.where(AppSourceVersion.version == version)
			.select(AppSource.name, AppSource.app, AppSource.repository_url, AppSource.app_title)
			.run(as_dict=True)
		)

	def throw_missing_dependent_app_source(self, app_name: str):
		frappe.throw(
			_(
				"Site creation will fail because no App Source matching {0} was found for dependent app {1}"
			).format(self.version, app_name)
		)

	def get_app_name_from_repository_url(self, repository_url: str) -> str:
		# App Source.app stores Frappe app names (underscores), while repository slugs can use hyphens.
		repo_slug = repository_url.strip().removesuffix(".git").rsplit("/", maxsplit=1)[-1]
		return "_".join(repo_slug.replace("-", "_").split())

	def before_insert(self):
		if self.check_dependent_apps:  # applicable for private bench site creation flow
			self.validate_dependent_apps()
		# to avoid adding deps while cloning a release group
		if len(self.dependencies) == 0:
			self.fetch_dependencies()
		self.set_default_app_cache_flags()
		self.set_default_delta_builds_flags()
		self.setup_default_feature_flags()

	def after_insert(self):
		role_guard.creation.grant(self, frappe.session.user, self.team)

	def on_update(self):
		old_doc = self.get_doc_before_save()
		if self.flags.in_insert or self.is_new() or not old_doc:
			return
		diff = get_diff(old_doc, self) or {}
		for row in chain(diff.get("row_changed", []), diff.get("added", [])):
			if row[0] == "dependencies":
				self.db_set("last_dependency_update", frappe.utils.now_datetime())
				break

	def on_trash(self):
		candidates = frappe.get_all("Deploy Candidate", {"group": self.name})
		for candidate in candidates:
			frappe.delete_doc("Deploy Candidate", candidate.name)

	def before_save(self):
		self.set_pulse_api_key()
		self.update_common_site_config_preview()

	def set_pulse_api_key(self):
		"""Sites send telemetry to Pulse only when their bench has this key."""
		if not self.is_this_version_or_above(15):
			return
		if any(row.key == "pulse_api_key" for row in self.common_site_config_table):
			return
		if key := frappe.db.get_single_value("Press Settings", "pulse_api_key"):
			self.append("common_site_config_table", {"key": "pulse_api_key", "value": key, "type": "String"})

	def update_common_site_config_preview(self):
		"""Regenerates rg.common_site_config on each rg.before_save
		from the rg.common_site_config child table data"""
		new_config = {}

		for row in self.common_site_config_table:
			# update internal flag from master
			row.internal = frappe.db.get_value("Site Config Key", row.key, "internal")
			key_type = row.type or row.get_type()
			row.type = key_type

			if key_type == "Number":
				key_value = decode_number_config_value(row.value)
			elif key_type == "Boolean":
				key_value = row.value if isinstance(row.value, bool) else bool(json.loads(cstr(row.value)))
			elif key_type == "JSON":
				key_value = decode_json_config_value(row.key, row.value)
			else:
				key_value = row.value

			new_config[row.key] = key_value

		self.common_site_config = json.dumps(new_config, indent=4)

	@dashboard_whitelist()
	def update_dependency(self, dependency_name: str, version: str, is_custom: bool):
		"""Updates a dependency version in the Release Group Dependency table"""
		for dependency in self.dependencies:
			if dependency.name == dependency_name:
				dependency.version = version
				dependency.is_custom = is_custom
				self.save()
				return

	@dashboard_whitelist()
	def delete_config(self, key):
		"""Deletes a key from the common_site_config_table"""

		if key in get_client_blacklisted_keys():
			return

		updated_common_site_config = []
		for row in self.common_site_config_table:
			if row.key != key and not row.internal:
				updated_common_site_config.append({"key": row.key, "value": row.value, "type": row.type})

		# using a tuple to avoid updating bench_config
		# TODO: remove tuple when bench_config is removed and field for http_timeout is added
		self.update_config_in_release_group(updated_common_site_config, ())

	@dashboard_whitelist()
	def update_config(self, config):
		sanitized_common_site_config = [
			{"key": c.key, "type": c.type, "value": c.value} for c in self.common_site_config_table
		]
		sanitized_bench_config = []
		bench_config_keys = ["http_timeout"]

		config = frappe.parse_json(config)

		for key, value in config.items():
			if key in get_client_blacklisted_keys():
				frappe.throw(_(f"The key <b>{key}</b> is blacklisted or is internal and cannot be updated"))

			config_type = get_config_type(value)

			if frappe.db.exists("Site Config Key", key):
				config_type = frappe.db.get_value("Site Config Key", key, "type")

			value = get_formatted_config_value(
				config_type,
				value,
				key,
				self.name,
			)

			if key in bench_config_keys:
				sanitized_bench_config.append({"key": key, "value": value, "type": config_type})

			# update existing key
			for row in sanitized_common_site_config:
				if row["key"] == key:
					row["value"] = value
					row["type"] = config_type
					break
			else:
				sanitized_common_site_config.append({"key": key, "value": value, "type": config_type})

		self.update_config_in_release_group(sanitized_common_site_config, sanitized_bench_config)
		self.update_benches_config()

	def update_config_in_release_group(self, common_site_config, bench_config):
		"""Updates bench_config and common_site_config in the Release Group

		Args:
		config (list): List of dicts with key, value, and type
		"""
		blacklisted_config = [
			x for x in self.common_site_config_table if x.key in get_client_blacklisted_keys()
		]
		self.common_site_config_table = []

		# Maintain keys that aren't accessible to Dashboard user
		for i, _config in enumerate(blacklisted_config):
			_config.idx = i + 1
			self.common_site_config_table.append(_config)

		for d in common_site_config:
			d = frappe._dict(d)
			if isinstance(d.value, dict | list):
				value = json.dumps(d.value)
			else:
				value = d.value
			self.append("common_site_config_table", {"key": d.key, "value": value, "type": d.type})
			# redis_cache_size is a field on release group but we want to treat it as config key
			# TODO: add another interface for updating similar values
			if d["key"] == "redis_cache_size":
				self.redis_cache_size = int(d.value)

		for d in bench_config:
			if d["key"] == "http_timeout":
				# http_timeout should be the only thing configurable in bench_config
				self.bench_config = json.dumps({"http_timeout": int(d["value"])}, indent=4)

		if bench_config == []:
			self.bench_config = json.dumps({})

		self.save()

	@dashboard_whitelist()
	def update_environment_variable(self, environment_variables: dict):
		for key, value in environment_variables.items():
			is_updated = False
			for env_var in self.environment_variables:
				if env_var.key == key:
					if env_var.internal:
						frappe.throw(f"Environment variable {env_var.key} is internal and cannot be updated")
					else:
						env_var.value = value
						is_updated = True
			if not is_updated:
				self.append("environment_variables", {"key": key, "value": value, "internal": False})
		self.save()

	@dashboard_whitelist()
	def delete_environment_variable(self, key):
		updated_env_variables = []
		for env_var in self.environment_variables:
			if env_var.key != key or env_var.internal:
				updated_env_variables.append(env_var)
		self.environment_variables = updated_env_variables
		self.save()

	def validate_title(self):
		if frappe.get_all(
			"Release Group",
			{
				"title": self.title,
				"team": self.team or "",
				"name": ("!=", self.name),
				"enabled": True,
			},
			limit=1,
		):
			frappe.throw(
				f"Bench of name {self.title} already exists. Please try another name.",
				frappe.ValidationError,
			)

	def validate_frappe_app(self):
		if self.apps[0].app != "frappe":
			frappe.throw("First app must be Frappe", frappe.ValidationError)

	def validate_duplicate_app(self):
		apps = set()
		for app in self.apps:
			app_name = app.app
			if app_name in apps:
				frappe.throw(f"App {app.app} can be added only once", frappe.ValidationError)
			apps.add(app_name)

	def validate_new_app_repositories(self):
		"""Press Roles can limit a member to some repositories, also for sources the team already has."""
		for installation, repository_url in self.get_new_private_source_repositories():
			validate_member_can_use_repository(self.team, installation, repository_url)

	def get_new_private_source_repositories(self) -> list[tuple]:
		before = self.get_doc_before_save()
		known = {row.source for row in before.apps} if before else set()
		names = [row.source for row in self.apps if row.source not in known]
		if not names:
			return []
		filters = {"name": ("in", names), "public": 0}
		fields = ["github_installation_id", "repository_url"]
		return [tuple(row) for row in frappe.get_all("App Source", filters, fields, as_list=True)]

	def validate_app_version(self, source: str):
		"""App Source must be compatible with the release group's bench version.

		Checked on deploy (and on an explicit branch change), not on every save:
		blocking saves meant two incompatible apps deadlocked editing, since the
		UI changes one app at a time and could never fix or remove either.

		Only the group's own sources are checked. Apps not being updated carry
		their source over from the last deployed bench, which can be a source
		the group has since moved off — blocking on that leaves no way out.
		"""
		app_source = frappe.get_doc("App Source", source)
		if all(row.version != self.version for row in app_source.versions):
			branch, repo = frappe.db.get_values("App Source", source, ("branch", "repository"))[0]
			msg = f"{repo.rsplit('/')[-1] or repo.rsplit('/')[-2]}:{branch} branch is no longer compatible with bench of {self.version}"
			frappe.throw(msg, frappe.ValidationError)

	def validate_servers(self):
		if self.servers:
			servers = set(server.server for server in self.servers)
			if len(servers) != len(self.servers):
				frappe.throw("Servers can be added only once", frappe.ValidationError)
		elif self.is_new():
			server_for_new_bench = Server.get_prod_for_new_bench()
			if server_for_new_bench:
				self.append("servers", {"server": server_for_new_bench})

	def fetch_dependencies(self):
		frappe_version = frappe.get_doc("Frappe Version", self.version)

		for d in frappe_version.dependencies:
			self.append("dependencies", {"dependency": d.dependency, "version": d.version})

	def validate_rq_queues(self):
		if self.merge_all_rq_queues and self.merge_default_and_short_rq_queues:
			frappe.throw(
				"Can't set Merge All RQ Queues and Merge Short and Default RQ Queues at once",
				frappe.ValidationError,
			)

	def validate_max_min_workers(self):
		if (
			self.max_gunicorn_workers
			and self.min_gunicorn_workers
			and self.max_gunicorn_workers < self.min_gunicorn_workers
		):
			frappe.throw(
				"Max Gunicorn Workers can't be less than Min Gunicorn Workers",
				frappe.ValidationError,
			)
		if (
			self.max_background_workers
			and self.min_background_workers
			and self.max_background_workers < self.min_background_workers
		):
			frappe.throw(
				"Max Background Workers can't be less than Min Background Workers",
				frappe.ValidationError,
			)

	def validate_environment_variables(self) -> None:
		for variable in self.environment_variables:
			validate_environment_variable(variable.key, variable.value)

	def validate_feature_flags(self) -> None:
		if self.use_app_cache and not self.can_use_get_app_cache():
			frappe.throw(_("Use App Cache cannot be set, BENCH_VERSION must be 5.22.1 or later"))

		self.warn_about_shared_asset_store()

	def warn_about_shared_asset_store(self) -> None:
		if not (self.public and self.use_app_cache):
			return

		if not (self.has_value_changed("public") or self.has_value_changed("use_app_cache")):
			return

		frappe.msgprint(
			_(
				"Builds of this group will share their JS and CSS through the asset store with every group"
				" that uses the app cache. Each app's install code runs during the build, so a third party"
				" app here can change the assets that other benches download."
			),
			title=_("Shared asset store"),
			indicator="orange",
		)

	def _validate_dependency_format(self, dependency: str, version: str):
		# Append patch version, except for node since nvm path breaks during build
		if dependency != "NODE_VERSION" and version.count(".") == 1:
			version += ".0"

		try:
			sv.Version(version)
		except ValueError as e:
			frappe.throw(f"{dependency}: {e}")

	def _validate_supported_wkhtmltopdf_version(self, version):
		if version not in SUPPORTED_WKHTMLTOPDF_VERSIONS:
			frappe.throw(
				f"Unsupported wkhtmltopdf version {version}\n"
				f"Supported versions: {', '.join(SUPPORTED_WKHTMLTOPDF_VERSIONS)}"
			)

	def validate_dependencies(self):
		for dependency in self.dependencies:
			self._validate_dependency_format(dependency.dependency, dependency.version)
			if dependency.dependency == "WKHTMLTOPDF_VERSION":
				self._validate_supported_wkhtmltopdf_version(dependency.version)

	def can_use_get_app_cache(self) -> bool:
		version = find(
			self.dependencies,
			lambda x: x.dependency == "BENCH_VERSION",
		).version

		try:
			return sv.Version(version) in sv.SimpleSpec(">=5.22.1")
		except ValueError:
			return False

	def required_build_platforms(self) -> tuple[bool, bool]:
		platforms = frappe.get_all(
			"Server",
			{"name": ("in", [server_ref.server for server_ref in self.servers])},
			pluck="platform",
		)
		required_arm_build = "arm64" in platforms
		required_intel_build = "x86_64" in platforms
		return required_arm_build, required_intel_build

	def get_redis_password(self) -> str:
		"""Get redis password create and update password if not present
		Ignore validation while setting redis password to allow older RGs
		to be password protected.
		"""
		try:
			return self.get_password("redis_password")
		except (frappe.AuthenticationError, frappe.ValidationError):
			self.redis_password = frappe.generate_hash(length=32)
			self.flags.ignore_validate = 1
			self._save_passwords()
			self.save()
			frappe.db.commit()  # Safe password regardless
			return self.get_password("redis_password")

	@frappe.whitelist()
	def create_duplicate_deploy_candidate(self):
		return self.create_deploy_candidate([])

	@dashboard_whitelist()
	def redeploy(self):
		dc = self.create_duplicate_deploy_candidate()
		dc.schedule_build_and_deploy()

	@dashboard_whitelist()
	def initial_deploy(self):
		dc = self.create_deploy_candidate()
		response = dc.schedule_build_and_deploy()
		return response.get("name")

	def _try_server_size_increase_or_throw(self, server: Server, mountpoint: str, required_size: int):
		"""In case of low storage on the server try to either increase the storage (if allowed) or throw an error"""
		if server.auto_increase_storage:
			try:
				server.calculated_increase_disk_size(mountpoint=mountpoint)
			except VolumeResizeLimitError:
				frappe.throw(
					f"We are unable to increase server space right now for the deploy. Please wait "
					f"{fmt_timedelta(server.time_to_wait_before_updating_volume)} before trying again.",
					InsufficientSpaceOnServer,
				)
		else:
			frappe.throw(
				f"Not enough space on server {server.name} to create a new bench. {required_size}G is required.",
				InsufficientSpaceOnServer,
			)

	@staticmethod
	def _get_last_deployed_image_size(server: Server, last_deployed_bench: Bench) -> float | None:
		"""Try and fetch the last deployed image size"""
		try:
			return Agent(server.name).get(f"server/image-size/{last_deployed_bench.build}").get("size")
		except Exception as e:
			log_error("Failed to fetch last image size", data=e)
			return None

	def check_app_server_storage(self):
		"""
		Check storage on the app server before deploying
		Check if the free space on the server is more than the last
		image deployed, assuming new image to be created will have the same or more
		size than the last time.
		"""
		for server in self.servers:
			server: Server = frappe.get_cached_doc("Server", server.server)

			if server.is_self_hosted:
				continue

			mountpoint = server.guess_data_disk_mountpoint()
			# If prometheus acts up
			try:
				free_space = server.free_space(mountpoint) / 1024**3
			except Exception:
				continue

			last_deployed_bench = get_last_doc("Bench", {"group": self.name, "status": "Active"})

			if not last_deployed_bench:
				continue

			last_image_size = self._get_last_deployed_image_size(server, last_deployed_bench)
			if not last_image_size:
				continue

			# New Bench pulls the image and then copies its sites folder out with `cp -LR`,
			# on the same volume. The sites copy is usually much smaller than the image,
			# so 1.25x covers it without blocking deploys that 2x (the worst case) blocked.
			required_size = 1.25 * last_image_size
			if free_space < required_size:
				self._try_server_size_increase_or_throw(
					server, mountpoint, required_size=required_size - free_space
				)

	def check_auto_scales(self) -> None:
		"""Check for servers that are scaled up in the release group and throw if any"""
		has_scaled_up_servers = frappe.db.get_value(
			"Server",
			{
				"name": ("IN", [server.server for server in self.servers]),
				"scaled_up": True,
			},
		)
		if has_scaled_up_servers:
			frappe.throw(
				"Server(s) are scaled up currently and no deployment can run on them as of now."
				"Please scale down all the server before deploying."
			)

		has_running_auto_scales = frappe.db.get_value(
			"Auto Scale Record",
			{
				"primary_server": ("IN", [server.server for server in self.servers]),
				"status": ("IN", ["Running", "Pending"]),
			},
		)

		if has_running_auto_scales:
			frappe.throw(
				"Server(s) are triggered to auto scale and no deployment can run on them as of now."
				"Please scale down all the server before deploying."
			)

	@frappe.whitelist()
	def create_deploy_candidate(
		self,
		apps_to_update=None,
		run_will_fail_check=False,
		validate_pre_candidate_checks: bool = True,
		ignore_permissions: bool = False,
	) -> "DeployCandidate | None":
		if not self.enabled:
			return None

		if validate_pre_candidate_checks:
			self.check_app_server_storage()
			self.check_auto_scales()

		apps = self.get_apps_to_update(apps_to_update)
		for app in self.apps:
			self.validate_app_version(app.source)
		if apps_to_update is None:
			self.validate_dc_apps_against_rg(apps)

		dependencies = [{"dependency": d.dependency, "version": d.version} for d in self.dependencies]

		packages = [
			{
				"package_manager": p.package_manager,
				"package": p.package,
				"package_prerequisites": p.package_prerequisites,
				"after_install": p.after_install,
			}
			for p in self.packages
		]

		environment_variables = [{"key": v.key, "value": v.value} for v in self.environment_variables]
		requires_arm_build, requires_intel_build = self.required_build_platforms()
		# Create and deploy the DC
		new_dc: "DeployCandidate" = frappe.get_doc(
			{
				"doctype": "Deploy Candidate",
				"group": self.name,
				"apps": apps,
				"dependencies": dependencies,
				"packages": packages,
				"environment_variables": environment_variables,
				"requires_arm_build": requires_arm_build,
				"requires_intel_build": requires_intel_build,
				"build_token": frappe.generate_hash(length=10),
			}
		)

		if run_will_fail_check:
			from press.press.doctype.deploy_candidate.validations import (
				check_if_update_will_fail,
			)

			check_if_update_will_fail(self, new_dc)

		new_dc.insert(ignore_permissions=ignore_permissions)
		return new_dc

	def validate_dc_apps_against_rg(self, dc_apps) -> None:
		app_map = {app["app"]: app for app in dc_apps}
		not_found = []
		for app in self.apps:
			if app.app in app_map:
				continue
			not_found.append(app.app)

		if not not_found:
			return

		msg = _("Following apps {0} not found. Potentially due to not approved App Releases.").format(
			not_found
		)
		frappe.throw(msg)

	def get_apps_to_update(self, apps_to_update):
		# If apps_to_update is None, try to update all apps
		if apps_to_update is None:
			apps_to_update = self.apps

		apps = []
		last_deployed_bench = get_last_doc(
			"Bench", {"group": self.name, "status": ("in", ("Active", "Installing", "Pending"))}
		)

		for app in self.deploy_information().apps:
			app_to_update = find(apps_to_update, lambda x: x.get("app") == app.app)
			# If we want to update the app and there's an update available
			if app_to_update and app["update_available"]:
				# Use a specific release if mentioned, otherwise pick the most recent one
				target_release = app_to_update.get("release", app.next_release)
				apps.append(
					{
						"app": app["app"],
						"source": app["source"],
						"release": target_release,
						"hash": frappe.db.get_value("App Release", target_release, "hash"),
					}
				)
			else:
				# Find the last deployed release and use it, if no deployed bench is present use the rg apps
				if last_deployed_bench:
					app_to_keep = find(last_deployed_bench.apps, lambda x: x.app == app.app)
					if app_to_keep:
						apps.append(
							{
								"app": app_to_keep.app,
								"source": app_to_keep.source,
								"release": app_to_keep.release,
								"hash": app_to_keep.hash,
							}
						)

				else:
					app_to_keep = find(self.apps, lambda x: x.app == app.app)
					if app_to_keep:
						app_release, app_hash = frappe.db.get_value(
							"App Release", {"source": app_to_keep.source}, ["name", "hash"]
						)
						apps.append(
							{
								"app": app_to_keep.app,
								"source": app_to_keep.source,
								"release": app_release,
								"hash": app_hash,
							}
						)

		return self.get_sorted_based_on_rg_apps(apps)

	def get_sorted_based_on_rg_apps(self, apps):
		# Rearrange Apps to match release group ordering
		sorted_apps = []

		for app in self.apps:
			dc_app = find(apps, lambda x: x["app"] == app.app)
			if dc_app:
				sorted_apps.append(dc_app)

		for app in apps:
			if not find(sorted_apps, lambda x: x["app"] == app["app"]):
				sorted_apps.append(app)

		return sorted_apps

	@property
	def has_running_release_pipeline(self) -> bool:
		return bool(
			frappe.db.exists(
				"Release Pipeline",
				{"release_group": self.name, "status": ("in", ["Pending", "Running", "Retrying"])},
				"name",
			)
		)

	@frappe.whitelist()
	@safe_for_readers
	def deploy_information(self):
		out = frappe._dict(update_available=False)
		last_deployed_bench = get_last_doc(
			"Bench", {"group": self.name, "status": ("in", ("Active", "Installing", "Pending"))}
		)
		out.apps = self.get_app_updates(last_deployed_bench.apps if last_deployed_bench else [])

		out.last_deploy = self.last_dc_info
		out.deploy_in_progress = self.deploy_in_progress
		out.has_running_release_pipeline = self.has_running_release_pipeline
		out.can_run_patch_build = can_run_patch_build(
			self.name
		)  # Don't show the button if the user can't run an instant build
		if not out.deploy_in_progress and out.has_running_release_pipeline:
			# Check if the deploy has finished and bench creation is underway.
			out.bench_creation_underway = bool(
				frappe.db.exists("Bench", {"group": self.name, "status": ("in", ("Installing", "Pending"))})
			)
		else:
			out.bench_creation_underway = False

		out.removed_apps = self.get_removed_apps()
		out.update_available = (
			any([app["update_available"] for app in out.apps])
			or (len(out.removed_apps) > 0)
			or self.dependency_update_pending
		)
		out.update_available = False if out.has_running_release_pipeline else out.update_available
		out.update_available = out.update_available if self.enabled else False
		out.number_of_apps = len(self.apps)

		out.sites = [
			site.update({"skip_failing_patches": False, "skip_backups": False})
			for site in frappe.get_all(
				"Site",
				{"group": self.name, "status": ("in", ["Active", "Broken"])},
				["name", "server", "bench"],
			)
		]
		return out

	@dashboard_whitelist()
	@safe_for_readers
	def deployed_versions(self):
		Bench = frappe.qb.DocType("Bench")
		Server = frappe.qb.DocType("Server")
		deployed_versions = (
			frappe.qb.from_(Bench)
			.left_join(Server)
			.on(Server.name == Bench.server)
			.where((Bench.group == self.name) & (Bench.status != "Archived"))
			.groupby(Bench.name)
			.select(Bench.name, Bench.status, Bench.is_ssh_proxy_setup, Server.proxy_server)
			.orderby(Bench.creation, order=frappe.qb.desc)
			.run(as_dict=True)
		)

		rg_version = self.version

		sites_in_group_details = frappe.db.get_all(
			"Site",
			filters={
				"group": self.name,
				"status": ("not in", ("Archived", "Suspended")),
				"is_standby": 0,
			},
			fields=["name", "status", "cluster", "plan", "creation", "bench"],
		)

		if sites_in_group_details:
			Cluster = frappe.qb.DocType("Cluster")
			cluster_data = (
				frappe.qb.from_(Cluster)
				.select(Cluster.name, Cluster.title, Cluster.image)
				.where(Cluster.name.isin([site.cluster for site in sites_in_group_details]))
				.run(as_dict=True)
			)

			Plan = frappe.qb.DocType("Site Plan")
			plan_data = (
				frappe.qb.from_(Plan)
				.select(Plan.name, Plan.plan_title, Plan.price_inr, Plan.price_usd)
				.where(Plan.name.isin([site.plan for site in sites_in_group_details]))
				.run(as_dict=True)
			)

			ResourceTag = frappe.qb.DocType("Resource Tag")
			tag_data = (
				frappe.qb.from_(ResourceTag)
				.select(ResourceTag.tag_name, ResourceTag.parent)
				.where(ResourceTag.parent.isin([site.name for site in sites_in_group_details]))
				.run(as_dict=True)
			)

		cur_user_ssh_key = frappe.get_all(
			"User SSH Key", {"user": frappe.session.user, "is_default": 1}, limit=1
		)

		benches = [dn.name for dn in deployed_versions]
		benches_with_patches = frappe.get_all(
			"App Patch",
			fields=["bench"],
			filters={"bench": ["in", benches], "status": "Applied"},
			pluck="bench",
		)

		for version in deployed_versions:
			version.has_app_patch_applied = version.name in benches_with_patches
			version.has_ssh_access = version.is_ssh_proxy_setup and len(cur_user_ssh_key) > 0
			version.sites = find_all(sites_in_group_details, lambda x: x.bench == version.name)
			for site in version.sites:
				site.version = rg_version
				site.server_region_info = find(cluster_data, lambda x: x.name == site.cluster)
				site.plan = find(plan_data, lambda x: x.name == site.plan)
				tags = find_all(tag_data, lambda x: x.parent == site.name)
				site.tags = [tag.tag_name for tag in tags]

			version.deployed_on = frappe.db.get_value(
				"Agent Job",
				{"bench": version.name, "job_type": "New Bench", "status": "Success"},
				"end",
			)

		return deployed_versions

	@dashboard_whitelist()
	@safe_for_readers
	def get_app_versions(self, bench):
		apps = frappe.db.get_all(
			"Bench App",
			{"parent": bench},
			["name", "app", "hash", "source"],
			order_by="idx",
		)
		for app in apps:
			app.update(
				frappe.db.get_value(
					"App Source",
					app.source,
					("branch", "repository", "repository_owner", "repository_url"),
					as_dict=1,
					cache=True,
				)
			)
			app.tag = get_app_tag(app.repository, app.repository_owner, app.hash)
		return apps

	@dashboard_whitelist()
	@team_guard.only_admin()
	def send_change_team_request(self, team_mail_id: str, reason: str):
		"""Send email to team to accept bench transfer request"""
		request_transfer(self, team_mail_id, reason, title=self.title or self.name)

	@dashboard_whitelist()
	@team_guard.only_admin()
	def cancel_change_team_request(self):
		"""Withdraw the transfer request before the receiving team accepts it"""
		cancel_transfer_requests(self)

	@dashboard_whitelist()
	@safe_for_readers
	def get_private_apps(self) -> list[str]:
		"""Apps from private repositories, which the new owner must connect to their own GitHub"""
		sources = [app.source for app in self.apps]
		return frappe.get_all("App Source", {"name": ("in", sources), "public": 0}, pluck="app_title")

	@dashboard_whitelist()
	@action_guard(ReleaseGroupActions.SSHAccess)
	def generate_certificate(self):
		if reason := self.ssh_access_denied_reason():
			frappe.throw(reason)  # nosemgrep
		self.enable_ssh_access_for_team()

		ssh_key = frappe.get_all(
			"User SSH Key",
			{"user": frappe.session.user, "is_default": True},
			pluck="name",
			limit=1,
		)

		if not ssh_key:
			frappe.throw(_("Please set a SSH key to generate certificate"))

		user_ssh_key: UserSSHKey = frappe.get_doc("User SSH Key", ssh_key[0])
		user_ssh_key.validate()  # user may have already added invalid ssh key. Validate again

		return frappe.get_doc(
			{
				"doctype": "SSH Certificate",
				"certificate_type": "User",
				"group": self.name,
				"user": frappe.session.user,
				"user_ssh_key": ssh_key[0],
				"validity": "6h",
			}
		).insert()

	def enable_ssh_access_for_team(self):
		team = get_current_team(get_doc=True)
		if team and not team.ssh_access_enabled:
			team.db_set("ssh_access_enabled", 1)

	def ssh_access_denied_reason(self) -> str | None:
		team = get_current_team(get_doc=True)
		if not team or team.ssh_access_enabled or team.can_skip_ssh_wait():
			return None
		if team.creation > add_to_date(None, days=-7):
			unlock_date = frappe.utils.format_date(add_to_date(team.creation, days=7), "MMM d, YYYY")
			return (
				"SSH access is not available for the first 7 days after a team is created. "
				f"Your team gets access on or after {unlock_date}. "
				"To get immediate access, buy credits, or add a card and move a site or server to a paid plan. "
				"For any assistance, open a ticket at support.frappe.io from your team email."
			)
		return (
			"SSH access is not enabled for your team. "
			"To request access, open a ticket at support.frappe.io from your team email."
		)

	@dashboard_whitelist()
	def get_certificate(self):
		user_ssh_key = frappe.db.get_all(
			"User SSH Key", {"user": frappe.session.user, "is_default": True}, pluck="name"
		)
		if not len(user_ssh_key):
			return False
		certificates = frappe.db.get_all(
			"SSH Certificate",
			{
				"user": frappe.session.user,
				"valid_until": [">", frappe.utils.now()],
				"group": self.name,
				"user_ssh_key": user_ssh_key[0],
			},
			pluck="name",
			limit=1,
		)
		if certificates:
			return frappe.get_doc("SSH Certificate", certificates[0])
		return False

	@property
	def dependency_update_pending(self):
		if not self.last_dependency_update or not self.last_dc_info:
			return False
		return frappe.utils.get_datetime(self.last_dependency_update) > self.last_dc_info.creation

	@property
	def deploy_in_progress(self):
		from press.press.doctype.bench.bench import TRANSITORY_STATES as BENCH_TRANSITORY
		from press.press.doctype.deploy_candidate.deploy_candidate import (
			TRANSITORY_STATES as DC_TRANSITORY,
		)

		if self.last_dc_info and self.last_dc_info.status in DC_TRANSITORY:
			return True

		if any(i["status"] in BENCH_TRANSITORY for i in self.last_benches_info):
			return True

		update_jobs = get_job_names(self.name, "Update Bench In Place", ["Pending", "Running"])
		if len(update_jobs):
			return True

		return False

	@property
	def status(self):
		if not self.enabled:
			return "Disabled"

		if self.deploy_in_progress or self.has_running_release_pipeline:
			return "Deploying"

		active_benches = frappe.db.get_all(
			"Bench", {"group": self.name, "status": "Active"}, limit=1, order_by="creation desc"
		)
		return "Active" if active_benches else "Awaiting Deploy"

	@cached_property
	def last_dc_info(self) -> LastDeployInfo | None:
		DeployCandidateBuild = frappe.qb.DocType("Deploy Candidate Build")

		query = (
			frappe.qb.from_(DeployCandidateBuild)
			.where(DeployCandidateBuild.group == self.name)
			.select(DeployCandidateBuild.name, DeployCandidateBuild.status, DeployCandidateBuild.creation)
			.orderby(DeployCandidateBuild.creation, order=frappe.qb.desc)
			.limit(1)
		)

		results = query.run(as_dict=True)
		if results:
			return results[0]

		return None

	@cached_property
	def last_benches_info(self) -> list[LastDeployInfo]:
		last_dc_info: LastDeployInfo | dict = self.last_dc_info or {}
		name: str | None = last_dc_info.get("name")
		if not name:
			return []

		Bench = frappe.qb.DocType("Bench")
		query = (
			frappe.qb.from_(Bench)
			.where(Bench.candidate == name)
			.select(Bench.name, Bench.status, Bench.creation)
			.orderby(Bench.creation, order=frappe.qb.desc)
			.limit(1)
		)
		return query.run(as_dict=True)

	def get_app_updates(self, current_apps):
		next_apps = self.get_next_apps(current_apps)

		apps = []
		for app in next_apps:
			bench_app = find(current_apps, lambda x: x.app == app.app)
			current_hash = bench_app.hash if bench_app else None
			source = frappe.get_doc("App Source", app.source)

			will_branch_change = False
			current_branch = source.branch
			if bench_app:
				current_source_branch = frappe.db.get_value("App Source", bench_app.source, "branch")
				will_branch_change = current_source_branch != source.branch
				current_branch = current_source_branch

			current_tag = (
				get_app_tag(source.repository, source.repository_owner, current_hash)
				if current_hash
				else None
			)

			for release in app.releases:
				release.tag = get_app_tag(source.repository, source.repository_owner, release.hash)

			next_hash = app.hash

			update_available = (
				not current_hash or current_hash != next_hash or will_branch_change
			) and next_hash
			if app.releases:
				update_available = any(not release.is_yanked for release in app.releases)

			apps.append(
				frappe._dict(
					{
						"title": app.title,
						"app": app.app,
						"name": app.app,
						"source": source.name,
						"repository": source.repository,
						"repository_owner": source.repository_owner,
						"repository_url": source.repository_url,
						"branch": source.branch,
						"current_hash": current_hash,
						"current_tag": current_tag,
						"current_release": bench_app.release if bench_app else None,
						"releases": app.releases,
						"next_release": app.release,
						"will_branch_change": will_branch_change,
						"current_branch": current_branch,
						"update_available": update_available,
					}
				)
			)
		return apps

	def mandatory_app_upgrades(self) -> MandatoryAppUpgrade:
		"""Returns a map of { app_name: { source, release, hash } } for enforced upgrades."""
		app_sources = [app.source for app in self.apps]

		# We query the child table directly to find any mandatory rules
		# linked to 'Active' policies that match our current app sources.
		# Adjust table names/fields as per your schema.
		ReleaseGroupPolicy = frappe.qb.DocType("Release Group Policy")
		ReleaseGroupPolicyApp = frappe.qb.DocType("Release Group Policy App")

		policies = (
			frappe.qb.from_(ReleaseGroupPolicy)
			.join(ReleaseGroupPolicyApp)
			.on(ReleaseGroupPolicyApp.parent == ReleaseGroupPolicy.name)
			.where(ReleaseGroupPolicy.status == "Active")
			.where(ReleaseGroupPolicy.scope == "App Source")
			.where(ReleaseGroupPolicy.target.isin(app_sources))
			.where(
				ReleaseGroupPolicyApp.source.notin(app_sources)
			)  # Only consider policies that target sources different from current ones
			.select(
				ReleaseGroupPolicyApp.app,
				ReleaseGroupPolicyApp.source,
				ReleaseGroupPolicyApp.release,
			)
			.run(as_dict=True)
		)

		# { 'frappe': {'source': '...', 'release': '...'} }
		return {p["app"]: {"source": p["source"], "release": p["release"]} for p in policies}

	def get_next_apps(self, current_apps) -> list[frappe._dict[str, str | datetime]]:  # noqa: C901
		marketplace_app_sources = self.get_marketplace_app_sources()
		# Only users with access to the team can reach this stage therefore we can trust `self.team`
		current_team: Team = frappe.get_doc("Team", self.team)
		app_publishers_team = [current_team.name]

		if current_team.parent_team:
			app_publishers_team.append(current_team.parent_team)

		only_approved_for_sources = [self.apps[0].source]  # add frappe app source
		if marketplace_app_sources:
			AppSource = frappe.qb.DocType("App Source")
			only_approved_for_sources.append(
				frappe.qb.from_(AppSource)
				.where(AppSource.name.isin(marketplace_app_sources))
				.where(AppSource.team.notin(app_publishers_team))
				.select(AppSource.name)
				.run(as_dict=True, pluck="name")
			)

		next_apps = []

		app_sources = [app.source for app in self.apps]
		AppRelease = frappe.qb.DocType("App Release")
		YankedAppRelease = frappe.qb.DocType("Yanked App Release")
		latest_releases = (
			frappe.qb.from_(AppRelease)
			.left_join(YankedAppRelease)  # All rows in AppRelease and matched row in YankedAppRelease ?
			.on(YankedAppRelease.hash == AppRelease.hash)
			.where(AppRelease.source.isin(app_sources))
			.select(
				AppRelease.name,
				AppRelease.source,
				AppRelease.public,
				AppRelease.status,
				AppRelease.hash,
				AppRelease.message,
				AppRelease.creation,
				(YankedAppRelease.hash.isnotnull()).as_("is_yanked"),
			)
			.orderby(AppRelease.creation, order=frappe.qb.desc)
			.run(as_dict=True)
		)

		erroneous_marketplace_app_sources = frappe.get_all(
			"Marketplace App Version",
			{
				"parenttype": "Marketplace App",
				"parent": (
					"in",
					frappe.get_all(
						"Marketplace App",
						{
							"name": ("in", [app.app for app in self.apps]),
							"status": "Attention Required",
						},
						pluck="name",
					),
				),
			},
			pluck="source",
		)

		mandatory_upgrades = self.mandatory_app_upgrades()

		for app in self.apps:
			if app.app in mandatory_upgrades:
				rule = mandatory_upgrades[app.app]
				release = frappe.db.get_value(
					"App Release",
					rule["release"],
					["name", "source", "public", "status", "hash", "message", "creation"],
					as_dict=True,
				)
				release["is_yanked"] = False  # Mandatory releases cannot be yanked
				release["is_mandatory"] = True  # For UI
				next_apps.append(
					frappe._dict(
						{
							"app": app.app,
							"source": rule["source"],
							"release": rule["release"],
							"hash": release["hash"],
							"title": app.title,
							"releases": [release],  # ONLY the mandatory release is shown
							"is_mandatory": True,
						}
					)
				)
				continue

			latest_app_release = None
			latest_app_releases = find_all(latest_releases, lambda x: x.source == app.source)

			if app.source in get_flattened_app_sources(app_sources=only_approved_for_sources):
				latest_app_release = find(latest_app_releases, can_use_release)
				latest_app_releases = find_all(latest_app_releases, can_use_release)
			else:
				latest_app_release = find(latest_app_releases, lambda x: x.source == app.source)

			yanked_releases = frappe.db.get_all(
				"Yanked App Release",
				{"hash": ("in", [release.hash for release in latest_app_releases])},
				pluck="hash",
			)
			if (
				len(yanked_releases) == len(latest_app_releases)
				or app.source in erroneous_marketplace_app_sources
			):
				# If all releases are yanked, we don't want to show them, or if they are of an erroneous marketplace app
				latest_app_releases = []

			# No release exists for this source
			if not latest_app_release:
				continue

			bench_app = find(current_apps, lambda x: x.app == app.app)

			upcoming_release = latest_app_release.name if latest_app_release else bench_app.release
			upcoming_hash = latest_app_release.hash if latest_app_release else bench_app.hash

			upcoming_releases = latest_app_releases
			if bench_app:
				new_branch = frappe.db.get_value("App Source", app.source, "branch")
				old_branch = frappe.db.get_value("App Source", bench_app.source, "branch")

				if new_branch == old_branch:
					current_release_creation = frappe.db.get_value(
						"App Release", bench_app.release, "creation"
					)
					upcoming_releases = [
						release
						for release in latest_app_releases
						if release.creation > current_release_creation
					]

			next_apps.append(
				frappe._dict(
					{
						"app": app.app,
						"source": app.source,
						"release": upcoming_release,
						"hash": upcoming_hash if upcoming_releases else None,
						"title": app.title,
						"releases": upcoming_releases[:16],
					}
				)
			)
		return next_apps

	def get_removed_apps(self):
		# Apps that were removed from the release group
		# but were in the last deployed bench
		removed_apps = []

		latest_bench = get_last_doc("Bench", {"group": self.name, "status": "Active"})

		if latest_bench:
			bench_apps = latest_bench.apps

			for bench_app in bench_apps:
				if not find(self.apps, lambda rg_app: rg_app.app == bench_app.app):
					app_title = frappe.db.get_value("App", bench_app.app, "title")
					removed_apps.append({"name": bench_app.app, "title": app_title})

		return removed_apps

	def update_source(self, source: "AppSource", is_update: bool = False):
		self.remove_app_if_invalid(source)
		if is_update:
			update_rg_app_source(self, source)
		else:
			self.append("apps", {"source": source.name, "app": source.app})
		self.save()

	def remove_app_if_invalid(self, source: "AppSource"):
		"""
		Remove app if previously added app has an invalid
		repository URL and GitHub responds with a 404 when
		fetching the app information.
		"""
		matching_apps = [a for a in self.apps if a.app == source.app]
		if not matching_apps:
			return

		rg_app = matching_apps[0]
		value = frappe.get_value(
			"App Source",
			rg_app.source,
			["last_github_poll_failed", "last_github_response", "repository_url"],
			as_dict=True,
		)

		if value.repository_url == source.repository_url:
			return

		if not value.last_github_poll_failed or not value.last_github_response:
			return

		if '"Not Found"' not in value.last_github_response:
			return

		self.remove_app(source.app)

	@dashboard_whitelist()
	@action_guard(ReleaseGroupActions.ManageApps)
	def change_app_branch(self, app: str, to_branch: str) -> None:
		current_app_source = self.get_app_source(app)

		# Already on that branch
		if current_app_source.branch == to_branch:
			frappe.throw(f"App already on branch {to_branch}!")

		required_app_source = frappe.get_all(
			"App Source",
			filters={"repository_url": current_app_source.repository_url, "branch": to_branch},
			or_filters={"team": get_current_team(), "public": 1},
			limit=1,
			fields=["name", "team", "public"],
		)

		required_app_source = required_app_source[0] if required_app_source else None

		if not required_app_source:
			versions = frappe.get_all(
				"App Source Version", filters={"parent": current_app_source.name}, pluck="version"
			)
			required_apps = frappe.get_all(
				"Required Apps",
				filters={"parent": current_app_source.name},
				fields=["repository_url"],
				pluck="repository_url",
			)
			required_app_source = create_app_source(
				app, current_app_source.repository_url, to_branch, versions, required_apps
			)
			required_app_source.reload()
			required_app_source.github_installation_id = current_app_source.github_installation_id
			required_app_source.save()

		if app == "frappe":
			# Framework is a special case we must just compare the major versions
			self._validate_frappe_branch_matches_bench_version(current_app_source, to_branch)
		# Skip public sources, and sources owned by other teams — the same repository
		# and branch can have a separate App Source per team, and neither should be
		# mutated on behalf of a different team's branch change.
		elif not required_app_source.public and required_app_source.team == get_current_team():
			frappe.get_doc("App Source", required_app_source.name).sync_versions()

		self.set_app_source(app, required_app_source.name)

	def _validate_frappe_branch_matches_bench_version(
		self, current_app_source: AppSource, to_branch: str
	) -> None:
		# App Source validate always sets the repository fields
		target_major_version = fetch_frappe_branch_major_version(
			cast("str", current_app_source.repository_owner),
			cast("str", current_app_source.repository),
			to_branch,
			current_app_source.github_installation_id,
		)
		bench_major_version = frappe.get_cached_value("Frappe Version", self.version, "number")
		if bench_major_version is None:
			frappe.throw(f"Could not determine major version for bench version {self.version!r}.")
		if target_major_version != bench_major_version:
			frappe.throw(
				f"Branch {to_branch} is Frappe version {target_major_version}, which doesn't "
				f"match this bench's version {self.version}."
			)

	def get_app_source(self, app: str) -> AppSource:
		source = frappe.get_all(
			"Release Group App", filters={"parent": self.name, "app": app}, pluck="source"
		)

		if source:
			source = source[0]
		else:
			frappe.throw(
				"This app isn't part of the bench group. Please add the app to the bench group before trying this again."
			)

		return frappe.get_doc("App Source", source)

	def set_app_source(self, target_app: str, source: str) -> None:
		"""Set `target_app`'s source in release group to `source`"""
		for app in self.apps:
			if app.app == target_app:
				app.source = source
				app.save()
				break
		self.validate_app_version(source)
		self.save()

	def get_marketplace_app_sources(self) -> list[str]:
		all_marketplace_sources = frappe.get_all("Marketplace App Version", pluck="source")
		return [app.source for app in self.apps if app.source in all_marketplace_sources]

	def get_clusters(self):
		"""Get unique clusters corresponding to self.servers"""
		servers = frappe.db.get_all("Release Group Server", {"parent": self.name}, pluck="server")
		return frappe.get_all("Server", {"name": ("in", servers)}, pluck="cluster", distinct=True)

	@dashboard_whitelist()
	def add_region(self, region):
		"""
		Add new region to release group (limits to 2). Meant for dashboard use only.
		"""

		if len(self.get_clusters()) >= MAX_REGION_LIMIT:
			frappe.throw(f"More than {MAX_REGION_LIMIT} for bench not allowed")
		self.add_cluster(region)

	def add_cluster(self, cluster: str):
		"""
		Add new server belonging to cluster.
		"""
		server = Server.get_prod_for_new_bench({"cluster": cluster})

		if not server:
			log_error("No suitable server for new bench")
			frappe.throw(f"No suitable server for new bench in {cluster}")

		self.add_server(server, deploy=True)

	@dashboard_whitelist()
	def remove_region(self, region: str):
		"""
		Remove a region from release group. Archives its benches and unlinks its servers.
		"""
		servers = self.get_servers_in_cluster(region)
		self.validate_region_removal(region, servers)
		benches = self.get_benches_to_archive(servers)
		for bench in benches:
			bench.ready_to_archive()

		self.servers = [row for row in self.servers if row.server not in servers]
		self.save()
		for bench in benches:
			bench.archive()

	def get_servers_in_cluster(self, cluster: str) -> list[str]:
		servers = [row.server for row in self.servers]
		return frappe.get_all("Server", {"name": ("in", servers), "cluster": cluster}, pluck="name")

	def validate_region_removal(self, region: str, servers: list[str]):
		clusters = self.get_clusters()
		if region not in clusters:
			frappe.throw(_("Region {0} is not part of this bench group").format(region))
		if len(clusters) == 1:
			frappe.throw(_("You cannot remove the only region of a bench group"))
		if frappe.db.exists(
			"Site", {"group": self.name, "server": ("in", servers), "status": ("!=", "Archived")}
		):
			frappe.throw(_("Move or archive the sites in region {0} before you remove it").format(region))
		if frappe.db.exists(
			"Bench",
			{
				"group": self.name,
				"server": ("in", servers),
				"status": ("in", ("Pending", "Installing", "Updating")),
			},
		):
			frappe.throw(
				_("A deploy is in progress in region {0}. Try again after it finishes").format(region)
			)

	def get_benches_to_archive(self, servers: list[str]) -> list[Bench]:
		from press.press.doctype.bench.bench import Bench

		benches = frappe.get_all(
			"Bench",
			{"group": self.name, "server": ("in", servers), "status": ("in", ("Active", "Broken"))},
			pluck="name",
		)
		return [Bench("Bench", bench) for bench in benches]

	def get_last_successful_candidate_build(self, platform: str | None = None) -> DeployCandidateBuild | None:
		try:
			filters = {"status": "Success", "group": self.name}
			if platform:
				filters.update({"platform": platform})

			return frappe.get_last_doc("Deploy Candidate Build", filters)
		except frappe.DoesNotExistError:
			return None

	def get_last_deploy_candidate_build(self) -> DeployCandidateBuild | None:
		try:
			return frappe.get_last_doc("Deploy Candidate Build", {"group": self.name})
		except frappe.DoesNotExistError:
			return None

	@frappe.whitelist()
	def add_server(self, server: str, deploy=False, force_new_build: bool = False) -> str | None:
		"""
		Add a server to the release group in case last successful deploy candidate exists
		create a deploy check if the image has not been pruned from the registry in case of
		missing image create new build.
		"""
		self.append("servers", {"server": server, "default": False})
		self.save()
		if deploy:
			return self.deploy_on_server(server, force_new_build=force_new_build)
		return None

	def deploy_on_server(self, server: str, force_new_build=False) -> str | None:
		server_platform = frappe.get_value("Server", server, "platform")
		last_successful_deploy_candidate_build = self.get_last_successful_candidate_build(
			platform=server_platform
		)

		if not last_successful_deploy_candidate_build or force_new_build:
			# No build of this platform is available creating new build
			last_candidate_build = (
				self.get_last_successful_candidate_build()
			)  # Checking for any platform build

			if not last_candidate_build:
				frappe.throw("No build present for this release group", frappe.ValidationError)

			return create_platform_build_and_deploy(
				deploy_candidate=last_candidate_build.candidate.name,  # type: ignore
				server=server,
				platform=server_platform,
			)

		try:
			return last_successful_deploy_candidate_build._create_deploy(
				[server],
				check_image_exists=True,
			).name
		except ImageNotFoundInRegistry:
			return self.deploy_on_server(server=server, force_new_build=True)

	@frappe.whitelist()
	def redeploy_on_missing_servers(self):
		"""
		Redeploy the latest successful candidate on servers in this release group
		that do not currently have a Bench in an active, installing, or pending state.
		"""
		deployed_servers = frappe.db.get_all(
			"Bench",
			filters={"group": self.name, "status": ("in", ("Active", "Installing", "Pending"))},
			pluck="server",
		)

		for server in self.servers:
			if server.server in deployed_servers:
				continue
			self.deploy_on_server(server.server)

	@frappe.whitelist()
	def change_server(self, server: str):
		"""
		Create latest candidate in given server and tries to move sites there.

		If only 1 server in server list, removes it, else schedules site
		migrations from first server in list to given.
		"""
		if len(self.servers) == 1:
			self.remove(self.servers[0])
		self.add_server(server, deploy=True)

	@frappe.whitelist()
	def update_benches_config(self):
		from press.press.doctype.bench.bench import Bench

		"""Update benches config for all benches in the release group"""
		benches = frappe.get_all("Bench", "name", {"group": self.name, "status": "Active"})
		for bench in benches:
			Bench("Bench", bench.name).update_bench_config(force=True)

	@dashboard_whitelist()
	@action_guard(ReleaseGroupActions.ManageApps)
	def add_app(self, app, is_update: bool = False):
		if isinstance(app, str):
			app = json.loads(app)

		if not (name := app.get("name")):
			return

		validate_team_can_use_repository(
			self.team, app.get("github_installation_id"), app.get("repository_url")
		)
		if frappe.db.exists("App", name):
			app_doc: "App" = frappe.get_doc("App", name)
		else:
			app_doc = new_app(name, app["title"])

		# Check if the app that's being has support for the release group version
		parsed_url = urlparse(app["repository_url"])
		path_parts = parsed_url.path.strip("/").split("/")

		if len(path_parts) < 2:
			frappe.throw(
				"This doesn't look like a valid Git repository URL. Please use the full repository URL, for example https://github.com/owner/repo."
			)

		with suppress(frappe.ValidationError):
			validate_frappe_version_for_branch(
				app_name=app_doc.name,
				owner=path_parts[0],
				repository=path_parts[1],
				branch=app["branch"],
				version=self.version,
				github_installation_id=app.get("github_installation_id", None),
				ease_versioning_constrains=True,  # Allow 15.75.0 in a version 15 release group, for example
			)

		source = app_doc.add_source(
			frappe_version=self.version,
			repository_url=app["repository_url"],
			branch=app["branch"],
			team=self.team,
			github_installation_id=app.get("github_installation_id", None),
		)
		self.update_source(source, is_update)

	@dashboard_whitelist()
	@action_guard(ReleaseGroupActions.ManageApps)
	def remove_app(self, app: str):
		"""Remove app from release group"""

		app_doc_to_remove = find(self.apps, lambda x: x.app == app)
		if app_doc_to_remove:
			self.remove(app_doc_to_remove)

		self.save()
		return app

	@dashboard_whitelist()
	@action_guard(ReleaseGroupActions.ManageApps)
	def fetch_latest_app_update(self, app: str):
		app_source = self.get_app_source(app)
		app_source.create_release(force=True)

	def cancel_version_upgrades(self):
		"""Cancel the pending and scheduled version upgrades to this bench group."""
		version_upgrades = frappe.db.get_all(
			"Version Upgrade",
			filters={
				"destination_group": self.name,
				"status": ("in", ["Pending", "Scheduled"]),
			},
			pluck="name",
		)
		for upgrade_name in version_upgrades:
			frappe.db.set_value("Version Upgrade", upgrade_name, "status", "Cancelled")

	@frappe.whitelist()
	def archive(self):
		self.cancel_version_upgrades()
		benches = frappe.get_all("Bench", filters={"group": self.name, "status": "Active"}, pluck="name")
		for bench in benches:
			frappe.get_doc("Bench", bench).archive()

		new_name = f"{self.title}.archived"
		self.title = append_number_if_name_exists("Release Group", new_name, "title", separator=".")
		self.enabled = 0
		self.save()

	@dashboard_whitelist()
	def delete(self) -> None:
		# Note: using delete instead of archive to avoid client api fetching the doc again
		self.archive()

	def set_default_app_cache_flags(self):
		if self.use_app_cache:
			return

		if not frappe.db.get_single_value("Press Settings", "use_app_cache"):
			return

		if not self.can_use_get_app_cache():
			return

		self.use_app_cache = 1
		self.compress_app_cache = frappe.db.get_single_value(
			"Press Settings",
			"compress_app_cache",
		)

	def set_default_delta_builds_flags(self):
		if not frappe.db.get_single_value("Press Settings", "use_delta_builds"):
			return

		self.use_delta_builds = 0

	def is_this_version_or_above(self, version: int) -> bool:
		return frappe.get_cached_value("Frappe Version", self.version, "number") >= version

	def setup_default_feature_flags(self):
		basic_config = {
			"merge_default_and_short_rq_queues": True,
		}

		higher_version_config = {
			"gunicorn_threads_per_worker": "4",
			"use_rq_workerpool": True,
		}

		if self.version == "Version 14":
			flags = basic_config

		elif self.is_this_version_or_above(15):
			flags = {**basic_config, **higher_version_config}

		else:
			flags = {}

		for key, value in flags.items():
			setattr(self, key, value)

	@dashboard_whitelist()
	def clone_group(self, title: str | None):
		if not title:
			title = self.title + " - Cloned - " + frappe.generate_hash(length=5)

		new_group: ReleaseGroup = frappe.new_doc("Release Group")
		new_group.update(
			{
				"title": title,
				"team": self.team,
				"public": 0,
				"enabled": 1,
				"version": self.version,
				"dependencies": self.dependencies,
				"is_redisearch_enabled": self.is_redisearch_enabled,
			}
		)

		for s in self.servers:
			new_group.append(
				"servers",
				{"server": s.server, "default": s.default},
			)

		for s in self.apps:
			new_group.append(
				"apps",
				{
					"app": s.app,
					"source": s.source,
					"title": s.title,
					"enable_auto_deploy": s.enable_auto_deploy,
				},
			)

		new_group.insert(ignore_permissions=True)
		new_group.initial_deploy()  # Deploy also
		frappe.msgprint(
			f"New release group <a href='{new_group.get_url()}' target='_blank'>{new_group.title}</a> created and deployed successfully!"
		)
		return new_group


def site_count_query(server: str | None):
	"""Count the sites of a group, on one server when the list is filtered by server."""
	from press.press.doctype.cluster.cluster import archived_clusters

	ReleaseGroup = frappe.qb.DocType("Release Group")
	Site = frappe.qb.DocType("Site")

	query = (
		frappe.qb.from_(Site)
		.select(Count("*"))
		.where(Site.group == ReleaseGroup.name)
		.where(Site.status != "Archived")
		# A group spans regions. The sites list hides the archived ones, so a
		# count that included them would promise rows the customer never sees.
		.where(Site.cluster.notin(archived_clusters()))
	)
	return query.where(Site.server == server) if server else query


def active_bench_count_query(server: str | None):
	"""Count the active benches of a group, on one server when the list is filtered by server."""
	from press.press.doctype.cluster.cluster import archived_clusters

	ReleaseGroup = frappe.qb.DocType("Release Group")
	Bench = frappe.qb.DocType("Bench")

	query = (
		frappe.qb.from_(Bench)
		.select(Count("*"))
		.where(Bench.group == ReleaseGroup.name)
		.where(Bench.status == "Active")
		# An unreachable bench must not be the one that labels the group Active.
		.where(Bench.cluster.notin(archived_clusters()))
	)
	return query.where(Bench.server == server) if server else query


def outside_archived_clusters():
	"""A group is listed unless every one of its servers sits in an archived region.

	A group that still has a server elsewhere keeps working there, so only a group
	that is entirely in archived regions goes. A group with no servers yet stays.
	"""
	from press.press.doctype.cluster.cluster import archived_clusters

	ReleaseGroup = frappe.qb.DocType("Release Group")
	ReleaseGroupServer = frappe.qb.DocType("Release Group Server")
	Server = frappe.qb.DocType("Server")

	with_any_server = frappe.qb.from_(ReleaseGroupServer).select(ReleaseGroupServer.parent)
	with_a_reachable_server = (
		frappe.qb.from_(ReleaseGroupServer)
		.join(Server)
		.on(Server.name == ReleaseGroupServer.server)
		.select(ReleaseGroupServer.parent)
		.where(Server.cluster.notin(archived_clusters()))
	)
	return ReleaseGroup.name.notin(with_any_server) | ReleaseGroup.name.isin(with_a_reachable_server)


@redis_cache(ttl=60)
def are_builds_suspended() -> bool:
	return is_suspended()


def new_release_group(
	title, version, apps, team=None, cluster=None, saas_app="", server=None, check_dependent_apps=False
):
	if cluster:
		if not server:
			restricted_release_group_names = frappe.db.get_all(
				"Site Plan Release Group",
				pluck="release_group",
				filters={"parenttype": "Site Plan", "parentfield": "release_groups"},
				distinct=True,
			)
			restricted_server_names = frappe.db.get_all(
				"Release Group Server",
				pluck="server",
				filters={
					"parenttype": "Release Group",
					"parentfield": "servers",
					"parent": ("in", restricted_release_group_names),
				},
				distinct=True,
			)
			servers = frappe.get_all(
				"Server",
				{
					"status": "Active",
					"cluster": cluster,
					"use_for_new_benches": True,
					"name": ("not in", restricted_server_names),
				},
				pluck="name",
				limit=1,
			)

			if not servers:
				frappe.throw(
					"There are no available servers to place new benches on. Please add a server to this bench group, or contact support if you expected one to be available."
				)
			else:
				server = servers[0]

		servers = [{"server": server}]
	elif server:
		servers = [{"server": server}]
	else:
		servers = []
	return frappe.get_doc(
		{
			"doctype": "Release Group",
			"title": title,
			"version": version,
			"apps": apps,
			"servers": servers,
			"team": team,
			"saas_app": saas_app,
			"check_dependent_apps": check_dependent_apps,
		}
	).insert()


def get_status(name):
	return (
		"Active"
		if frappe.get_all("Bench", {"group": name, "status": "Active"}, limit=1, order_by="creation desc")
		else "Deploying"
	)


def prune_servers_without_sites():
	rg_servers = frappe.qb.DocType("Release Group Server")
	rg = frappe.qb.DocType("Release Group")
	groups_with_multiple_servers = (
		frappe.qb.from_(rg_servers)
		.inner_join(rg)
		.on(rg.name == rg_servers.parent)
		.where(rg.enabled == 1)
		.where(rg.public == 0)
		.where(rg.central_bench == 0)
		.where(rg.team != "team@erpnext.com")
		.where(
			rg.modified < frappe.utils.add_to_date(None, days=-7)
		)  # use this timestamp to assume server added time
		.groupby(rg_servers.parent)
		.having(Count("*") > 1)
		.select(rg_servers.parent)
		.run(as_dict=False)
	)
	groups_with_multiple_servers = [x[0] for x in groups_with_multiple_servers]
	groups_with_multiple_servers = frappe.get_all(
		"Release Group Server",
		filters={"parent": ("in", groups_with_multiple_servers)},
		fields=["parent", "server"],
		order_by="parent",
		as_list=True,
	)

	from press.press.doctype.bench.bench import (
		get_scheduled_version_upgrades,
		get_unfinished_site_migrations,
	)

	for group, server in groups_with_multiple_servers:
		sites = frappe.get_all(
			"Site",
			{"status": ("!=", "Archived"), "group": group, "server": server},
			["name"],
		)
		if not sites:
			benches = frappe.get_all(
				"Bench",
				{"group": group, "server": server, "status": "Active"},
				["name", "server", "group"],
			)
			for bench in benches:
				if get_unfinished_site_migrations(bench.name) or get_scheduled_version_upgrades(bench):
					continue
			frappe.db.delete("Release Group Server", {"parent": group, "server": server})
			frappe.db.commit()


get_permission_query_conditions = get_permission_query_conditions_for_doctype("Release Group")


def can_use_release(app_release: "AppRelease") -> bool:
	"""Check if the app release can be used in the release group
	For the time being allow Draft releases for public app sources as well
	This will be removed when we have better review process for public app sources
	"""
	if not app_release.public:
		return True

	return app_release.status in ["Approved", "Draft"]


def update_rg_app_source(rg: "ReleaseGroup", source: "AppSource"):
	for app in rg.apps:
		if app.app == source.app:
			app.source = source.name
			break


def get_job_names(rg: str, job_type: str, job_status: list[str]):
	b = frappe.qb.DocType("Bench")
	aj = frappe.qb.DocType("Agent Job")

	jobs = (
		frappe.qb.from_(b)
		.inner_join(aj)
		.on(b.name == aj.bench)
		.where(b.group == rg)
		.where(aj.job_type == job_type)
		.where(aj.status.isin(job_status))
		.select(aj.name)
		.orderby(aj.modified, order=frappe.query_builder.Order.desc)
	).run()

	return [j[0] for j in jobs]


def get_config_type(value: Any):
	if isinstance(value, dict | list):
		return "JSON"

	if isinstance(value, bool):
		return "Boolean"

	if isinstance(value, int | float):
		return "Number"

	return "String"


def get_formatted_config_value(config_type: str, value: Any, key: str, name: str):
	if config_type == "Number":
		return flt(value)

	if config_type == "Boolean":
		return bool(sbool(value))

	if config_type == "JSON":
		return parse_json_config_value(key, value)

	if config_type == "Password" and value == "*******":
		return frappe.get_value("Common Site Config", {"key": key, "parent": name}, "value")

	return value


def add_public_servers_to_public_groups():
	"""
	Add public servers to public release groups.
	Used when a new server is added to the system.
	"""
	public_groups = frappe.get_all(
		"Release Group",
		filters={"public": 1, "enabled": 1, "central_bench": 0},
		fields=["name"],
	)
	public_servers = frappe.get_all(
		"Server",
		filters={
			"public": 1,
			"status": "Active",
			"provider": ["not in", ("Hetzner", "Frappe Compute")],
			"cluster": ["!=", "Dar Es Salaam"],
		},
		pluck="name",
	)

	for group in public_groups:
		rg = ReleaseGroup("Release Group", group.name)
		for server in public_servers:
			if find(rg.servers, lambda x: x.server == server):
				continue
			rg.reload()
			rg.append("servers", {"server": server, "default": False})
			rg.save()


def get_restricted_server_names():
	restricted_release_group_names = frappe.db.get_all(
		"Site Plan Release Group",
		pluck="release_group",
		filters={"parenttype": "Site Plan", "parentfield": "release_groups"},
		distinct=True,
	)
	return frappe.db.get_all(
		"Release Group Server",
		pluck="server",
		filters={
			"parenttype": "Release Group",
			"parentfield": "servers",
			"parent": ("in", restricted_release_group_names),
		},
		distinct=True,
	)


def get_flattened_app_sources(app_sources: list[str | list[str]]) -> list[str]:
	flattened_sources = []
	for source in app_sources:
		if isinstance(source, list):
			flattened_sources.extend(source)
		else:
			flattened_sources.append(source)
	return flattened_sources


def _get_previous_candidate(release_group: str) -> "DeployCandidate | None":
	"""Get previous candidate from the release group"""
	last_active_build = frappe.db.get_value(
		"Bench", {"group": release_group, "status": "Active"}, "build", order_by="creation desc"
	)
	if not last_active_build:
		return None

	deploy_candidate = frappe.db.get_value("Deploy Candidate Build", last_active_build, "deploy_candidate")
	if not deploy_candidate:
		return None

	return frappe.get_doc("Deploy Candidate", deploy_candidate)


def _has_active_benches(previous_candidate: "DeployCandidate") -> bool:
	"""Check if active benches are present in case intel and arm both
	are present in previous candidate check for both benches"""
	intel_bench = arm_bench = None
	if previous_candidate.intel_build:
		intel_bench = frappe.db.get_value(
			"Bench", {"build": previous_candidate.intel_build, "status": "Active"}, "name"
		)
	if previous_candidate.arm_build:
		arm_bench = frappe.db.get_value(
			"Bench", {"build": previous_candidate.arm_build, "status": "Active"}, "name"
		)

	if not intel_bench and not arm_bench:
		return False

	if previous_candidate.intel_build and previous_candidate.arm_build and (not intel_bench or not arm_bench):
		return False

	return True


def _normalize_packages(packages) -> list[tuple[str, str, str, str]]:
	return [
		(
			(package.package_manager or "").strip(),
			(package.package or "").strip(),
			(package.package_prerequisites or "").strip(),
			(package.after_install or "").strip(),
		)
		for package in packages
	]


def _get_app_commit_hash(app) -> str | None:
	if commit := (app.pullable_hash or app.hash):
		return commit
	if release := (app.pullable_release or app.release):
		return frappe.db.get_value("App Release", release, "hash")
	return None


def _patch_state_matches(
	previous_candidate: "DeployCandidate", target: "ReleaseGroup | DeployCandidate"
) -> bool:
	return (
		[app.app for app in previous_candidate.apps] == [app.app for app in target.apps]
		and {app.app: app.source for app in previous_candidate.apps}
		== {app.app: app.source for app in target.apps}
		and {dependency.dependency: dependency.version for dependency in previous_candidate.dependencies}
		== {dependency.dependency: dependency.version for dependency in target.dependencies}
		and _normalize_packages(previous_candidate.packages) == _normalize_packages(target.packages)
		and {variable.key: variable.value for variable in previous_candidate.environment_variables}
		== {variable.key: variable.value for variable in target.environment_variables}
	)


def _app_apt_dependencies_unchanged(
	previous_candidate: "DeployCandidate", candidate: "DeployCandidate"
) -> bool:
	previous_apps = {app.app: app for app in previous_candidate.apps}
	for app in candidate.apps:
		previous_app = previous_apps.get(app.app)
		if not previous_app:
			return False

		previous_hash = _get_app_commit_hash(previous_app)
		current_hash = _get_app_commit_hash(app)
		if not previous_hash or not current_hash:
			return False
		if previous_hash == current_hash:
			continue

		try:
			previous_apt = get_apt_dependencies_from_commit(previous_app.source, previous_hash)
			current_apt = get_apt_dependencies_from_commit(app.source, current_hash)
		except frappe.ValidationError:
			return False

		if set(previous_apt) != set(current_apt):
			return False

	return True


def can_run_patch_build(release_group: str, candidate: "DeployCandidate | None" = None) -> bool:
	if not frappe.db.get_single_value("Press Settings", "allow_patch_builds"):
		return False

	previous_candidate = _get_previous_candidate(release_group)
	if not previous_candidate:
		return False

	if frappe.db.get_value("Release Group", release_group, "public"):
		return False

	release_group_doc = ReleaseGroup("Release Group", release_group)
	if not _patch_state_matches(previous_candidate, release_group_doc):
		return False

	if candidate is not None:
		if not _patch_state_matches(previous_candidate, candidate):
			return False
		if not _app_apt_dependencies_unchanged(previous_candidate, candidate):
			return False

	return _has_active_benches(previous_candidate)
