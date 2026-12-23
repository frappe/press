# Copyright (c) 2019, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import base64
import contextlib
import datetime
import hashlib
import ipaddress
import json
import random
import re
import shlex
import typing
from contextlib import suppress
from datetime import timedelta
from functools import cached_property
from ipaddress import ip_network
from urllib.parse import urlsplit

import boto3
import frappe
import requests
import semantic_version
from frappe import _
from frappe.core.utils import find, find_all
from frappe.installer import subprocess
from frappe.model.document import Document
from frappe.utils.password import get_decrypted_password
from frappe.utils.synchronization import filelock
from frappe.utils.user import is_system_user

from press.access.server_console import check_console_access
from press.access.staff_roles import needs_staff_role, safe_for_readers
from press.agent import Agent
from press.api.account import is_limits_exceeded
from press.api.client import dashboard_whitelist
from press.exceptions import OngoingAgentJob, VolumeResizeLimitError
from press.guards import role_guard, team_guard
from press.overrides import get_permission_query_conditions_for_doctype
from press.press.doctype.add_on_storage_log.add_on_storage_log import (
	disk_space_actions,
	insert_addon_storage_log,
)
from press.press.doctype.ansible_console.ansible_console import AnsibleAdHoc
from press.press.doctype.auto_scale_record.auto_scale_record import (
	create_prometheus_rule_for_scaling,
	is_secondary_ready_for_scale_down,
	update_or_delete_prometheus_rule_for_scaling,
)
from press.press.doctype.communication_info.communication_info import (
	get_communication_info,
)
from press.press.doctype.payment_due_extension.payment_due_extension import teams_with_running_extension
from press.press.doctype.resource_tag.tag_helpers import TagHelpers
from press.press.doctype.server.server_monitoring import RAVEN_SERVER_ALERTS_CHANNEL
from press.press.doctype.server_activity.server_activity import log_server_activity
from press.press.doctype.static_ip_log.static_ip_log import create_static_ip_log
from press.press.doctype.team_change.pending_request import cancel_transfer_requests, transfer_action
from press.press.doctype.team_change.team_change import request_transfer
from press.runner import Ansible
from press.security import fail2ban
from press.utils import docs, fmt_timedelta, log_error
from press.utils.raven import send_raven_message
from press.utils.user import is_desk_user
from press.wazuh import WazuhManager

if typing.TYPE_CHECKING:
	from press.infrastructure.doctype.arm_build_record.arm_build_record import (
		ARMBuildRecord,
	)
	from press.press.doctype.agent_job.agent_job import AgentJob
	from press.press.doctype.ansible_play.ansible_play import AnsiblePlay
	from press.press.doctype.auto_scale_record.auto_scale_record import AutoScaleRecord
	from press.press.doctype.bench.bench import Bench
	from press.press.doctype.cluster.cluster import Cluster
	from press.press.doctype.database_server.database_server import DatabaseServer
	from press.press.doctype.mariadb_variable.mariadb_variable import MariaDBVariable
	from press.press.doctype.nfs_volume_detachment.nfs_volume_detachment import (
		NFSVolumeDetachment,
	)
	from press.press.doctype.on_prem_failover.on_prem_failover import OnPremFailover
	from press.press.doctype.press_job.press_job import PressJob
	from press.press.doctype.release_group.release_group import ReleaseGroup
	from press.press.doctype.server_mount.server_mount import ServerMount
	from press.press.doctype.server_plan.server_plan import ServerPlan
	from press.press.doctype.virtual_machine.virtual_machine import VirtualMachine
	from press.press.doctype.virtual_machine_volume.virtual_machine_volume import (
		VirtualMachineVolume,
	)

from typing import Literal, TypedDict

from frappe.query_builder.functions import Count


class BenchInfoType(TypedDict):
	name: str
	build: str
	candidate: str


class ARMDockerImageType(TypedDict):
	build: str | None
	status: Literal["Pending", "Preparing", "Running", "Failure", "Success"]
	bench: str


class AutoScaleTriggerRow(TypedDict):
	metric: Literal["CPU", "Memory"]
	action: Literal["Scale Up", "Scale Down"]


PUBLIC_SERVER_AUTO_ADD_STORAGE_MIN = 50
MARIADB_DATA_MNT_POINT = "/opt/volumes/mariadb"
BENCH_DATA_MNT_POINT = "/opt/volumes/benches"
DOCKER_DATA_MNT_POINT = "/opt/volumes/docker"
SHARED_SERVER_DOCKER_VOLUME_SIZE = 250  # GB
GLASS_FILE_SIZE = 200 * 1024 * 1024  # /root/glass, see glass_file.yml
DISK_RESIZE_PROVIDERS = ("AWS EC2", "OCI", "Frappe Compute")
# clamscan holds about 1 GB of signatures in memory, too much for small servers
MALWARE_SCAN_MIN_RAM = 8192  # MB


class BaseServer(Document, TagHelpers):
	dashboard_fields = (
		"title",
		"plan",
		"cluster",
		"provider",
		"status",
		"team",
		"database_server",
		"is_self_hosted",
		"auto_add_storage_min",
		"auto_add_storage_max",
		"auto_increase_storage",
		"auto_purge_binlog_based_on_size",
		"binlog_max_disk_usage_percent",
		"is_monitoring_disabled",
		"is_provisioning_press_job_completed",
		"is_unified_server",
		"enable_on_prem_failover_support",
	)

	@staticmethod
	def get_list_query(query, filters=None, **list_args):
		from press.press.doctype.cluster.cluster import archived_clusters

		Server = frappe.qb.DocType("Server")

		# not a real field, so validate_filters strips it before it reaches the
		# base query; the dashboard labels a server with its title but a server is
		# addressed by its name (the hostname), so search both
		search_term = filters.get("_search")
		if search_term:
			like_term = f"%{search_term}%"
			query = query.where(Server.name.like(like_term) | Server.title.like(like_term))

		status = filters.get("status")
		if status == "Archived":
			query = query.where(Server.status == status)
		else:
			# Show only Active and Installing servers ignore pending (secondary server)
			query = query.where(
				Server.status.isin(["Active", "Installing", "Broken"])
				| ((Server.status == "Pending") & (Server.is_secondary != 1))
			)

		query = query.where(Server.is_for_recovery != 1).where(Server.team == frappe.local.team().name)
		# A server in an archived region cannot be reached, so the dashboard omits it.
		query = query.where(Server.cluster.notin(archived_clusters()))
		results = query.run(as_dict=True)

		for result in results:
			db_plan_name = frappe.db.get_value("Database Server", result.database_server, "plan")
			result.db_plan = (
				frappe.db.get_value(
					"Server Plan",
					db_plan_name,
					["title", "price_inr", "price_usd"],
					as_dict=True,
				)
				if db_plan_name
				else None
			)

		return results

	@property
	def _series(self):
		return self.name[0]

	def create_log(self, action: str, reason: str):
		"""Helper to log server activity"""
		log_server_activity(self._series, self.name, action, reason)

	def dashboard_page_server(self) -> str | None:
		"""The server whose dashboard page shows this server."""
		return self.name

	def publish_storage_update(self):
		"""Tell an open dashboard page to read this server's disk usage again."""
		page_server = self.dashboard_page_server()
		if not page_server:
			return
		frappe.publish_realtime(
			"doc_update",
			{"doctype": "Server", "name": page_server, "storage_updated": self.name},
			doctype="Server",
			docname=page_server,
		)

	def get_doc(self, doc):  # noqa: C901
		from press.api.client import get
		from press.api.server import usage
		from press.press.doctype.alertmanager_webhook_log.alertmanager_webhook_log import disk_full_servers

		warn_at_storage_percentage = 0.8

		if doc.status in ("Active", "Pending") and not doc.is_provisioning_press_job_completed:
			doc.status = "Installing"

		if doc.database_server:
			data = frappe.get_value(
				"Database Server",
				doc.database_server,
				["status", "is_provisioning_press_job_completed"],
				as_dict=True,
			)
			if data and data.status in ("Active", "Pending") and not data.is_provisioning_press_job_completed:
				doc.status = "Installing"

		if self.plan:
			doc.current_plan = get("Server Plan", self.plan)
			if doc.current_plan and not doc.current_plan.get("plan_type"):
				doc.current_plan["plan_type"] = frappe.db.get_single_value(
					"Press Settings", "default_server_plan_type"
				)
		else:
			if virtual_machine := frappe.db.get_value(
				"Virtual Machine",
				self.virtual_machine,
				["vcpu", "ram", "disk_size"],
				as_dict=True,
			):
				doc.current_plan = {
					"vcpu": virtual_machine.vcpu,
					"memory": virtual_machine.ram,
					"disk": virtual_machine.disk_size,
				}

		doc.storage_plan = frappe.db.get_value(
			"Server Storage Plan",
			{"enabled": 1},
			["price_inr", "price_usd"],
			as_dict=True,
		)
		doc.usage = usage(self.name)
		doc.actions = self.get_actions()
		doc.is_server_disk_full = self.name in disk_full_servers()

		if not self.is_self_hosted:
			doc.disk_size = self.get_data_disk_size()

		doc.communication_infos = self.get_communication_infos()

		try:
			doc.recommended_storage_increment = (
				self.size_to_increase_by_for_20_percent_available(
					mountpoint=self.guess_data_disk_mountpoint()
				)
				if (doc.usage.get("disk", 0) >= warn_at_storage_percentage * doc.disk_size)
				else 0
			)
		except TypeError:
			doc.recommended_storage_increment = 0

		doc.replication_server = frappe.db.get_value(
			"Database Server",
			{"primary": doc.database_server, "is_replication_setup": 1},
			"name",
		)
		doc.owner_email = frappe.db.get_value("Team", self.team, "user")

		if self.doctype == "Server":
			doc.secondary_server = self.secondary_server
			doc.scaled_up = self.scaled_up
			doc.malware_scan = self.get_malware_scan_summary()

		return doc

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
		if self.doctype != "Server":
			frappe.throw(
				"Communication info can only be set up on an App Server. Please configure notifications on the app server instead."
			)
			return

		from press.press.doctype.communication_info.communication_info import (
			update_communication_infos as update_infos,
		)

		update_infos("Server", self.name, values)

	@dashboard_whitelist()
	@safe_for_readers
	def get_storage_usage(self):
		"""Get storage usage of the application server"""
		try:
			return self.agent.get("/server/storage-breakdown")
		except Exception:
			frappe.throw("Failed to fetch storage usage. Try again later.")

	@dashboard_whitelist()
	def increase_disk_size_for_server(
		self,
		server: str | Server | DatabaseServer,
		increment: int,
		mountpoint: str | None = None,
		is_auto_triggered: bool = False,
		current_disk_usage: int | None = None,
	) -> None:
		add_on_storage_log = None
		storage_parameters: dict[str, typing.Any] = {
			"doctype": "Add On Storage Log",
			"adding_storage": increment,
			"is_auto_triggered": is_auto_triggered,
		}

		if not isinstance(server, str):
			server = server.name

		storage_price = frappe.db.get_value("Server Storage Plan", {"enabled": 1}, "price_usd") or 0
		if is_limits_exceeded(storage_price * increment):
			frappe.throw(
				f"Increasing storage would exceed your team's spending limit. Please raise your spending limit in billing, then try again. {docs.doc_link(docs.STORAGE_ADDONS)}."
			)

		storage_parameters.update({"database_server" if server[0] == "m" else "server": server})

		if server == self.name:
			mountpoint = mountpoint or self.guess_data_disk_mountpoint()
			storage_parameters.update(
				{
					"available_disk_space": round((self.disk_capacity(mountpoint) / 1024 / 1024 / 1024), 2),
					"current_disk_usage": current_disk_usage
					or round(
						(self.disk_capacity(mountpoint) - self.free_space(mountpoint)) / 1024 / 1024 / 1024,
						2,
					),
					"mountpoint": mountpoint,
				}
			)
			if increment:
				add_on_storage_log = insert_addon_storage_log(
					adding_storage=increment,
					available_disk_space=round((self.disk_capacity(mountpoint) / 1024 / 1024 / 1024), 2),
					current_disk_usage=current_disk_usage
					or round(
						(self.disk_capacity(mountpoint) - self.free_space(mountpoint)) / 1024 / 1024 / 1024,
						2,
					),
					mountpoint=mountpoint,
					is_auto_triggered=is_auto_triggered,
					is_warning=False,
					server=storage_parameters.get("server"),
					database_server=storage_parameters.get("database_server"),
				)

			self.increase_disk_size(
				increment=increment,
				mountpoint=mountpoint,
				log=add_on_storage_log.name if add_on_storage_log else None,
			)
		else:
			server_doc: DatabaseServer = frappe.get_doc("Database Server", server)
			mountpoint = (
				mountpoint or server_doc.guess_data_disk_mountpoint()
			)  # Name will now be changed to m*
			storage_parameters.update(
				{
					"available_disk_space": round((self.disk_capacity(mountpoint) / 1024 / 1024 / 1024), 2),
					"current_disk_usage": current_disk_usage
					or round(
						(self.disk_capacity(mountpoint) - self.free_space(mountpoint)) / 1024 / 1024 / 1024,
						2,
					),
					"mountpoint": mountpoint,
				}
			)
			if increment:
				add_on_storage_log = insert_addon_storage_log(
					adding_storage=increment,
					available_disk_space=round((self.disk_capacity(mountpoint) / 1024 / 1024 / 1024), 2),
					current_disk_usage=current_disk_usage
					or round(
						(self.disk_capacity(mountpoint) - self.free_space(mountpoint)) / 1024 / 1024 / 1024,
						2,
					),
					mountpoint=mountpoint,
					is_auto_triggered=is_auto_triggered,
					is_warning=False,
					server=storage_parameters.get("server"),
					database_server=storage_parameters.get("database_server"),
				)

			server_doc.increase_disk_size(
				increment=increment,
				mountpoint=mountpoint,
				log=add_on_storage_log.name if add_on_storage_log else None,
			)

	@dashboard_whitelist()
	def configure_auto_add_storage(self, server: str, enabled: bool, min: int = 0, max: int = 0) -> None:
		# `self` is always the app server (the dashboard dispatches on $appServer);
		# `server` identifies the actual target, which may be a Database Server.
		# The dashboard API only team-checks `self`, and the disable path below writes via
		# `set_value` (which skips permission hooks), so authorize the resolved target here.
		server_doc = self if server == self.name else frappe.get_doc("Database Server", server)
		server_doc.check_permission("write")

		if not enabled:
			frappe.db.set_value(server_doc.doctype, server_doc.name, "auto_increase_storage", False)
			return

		if min < 0 or max < 0:
			frappe.throw(_("Minimum and maximum storage sizes must be positive"))
		if min > max:
			frappe.throw(_("Minimum storage size must be less than the maximum storage size"))

		server_doc.auto_increase_storage = True
		server_doc.auto_add_storage_min = min
		server_doc.auto_add_storage_max = max
		server_doc.save()

	@staticmethod
	def on_not_found(name):
		# If name is of a db server then redirect to the app server
		app_server = frappe.db.get_value("Server", {"database_server": name}, "name")
		if app_server:
			frappe.response.message = {
				"redirect": f"/dashboard/servers/{app_server}",
			}
		raise

	def _get_clusters_with_autoscale_support(self) -> list[str]:
		"""Get clusters which have autoscaling enabled"""
		return frappe.db.get_all("Cluster", {"enable_autoscaling": 1}, pluck="name")

	@property
	def server_type_for_actions(self) -> str:
		"""What to call this server in action descriptions and action group titles."""
		if self.doctype == "Server":
			return "server" if getattr(self, "is_unified_server", False) else "application server"
		if self.doctype == "Database Server":
			if self.is_replication_setup:
				return "replication server"
			return "database" if getattr(self, "is_unified_server", False) else "database server"
		return ""

	def get_actions(self):
		server_type = self.server_type_for_actions

		actions = [
			{
				"action": "Manage On-Prem Replication",
				"description": "Manage On-Prem Replication &amp; Failover",
				"button_label": "Manage",
				"condition": self.status == "Active"
				and self.doctype == "Server"
				and self.enable_on_prem_failover_support,
				"group": "Application Server Actions",
			},
			{
				"action": "Rename server",
				"description": f"Rename the {server_type}",
				"button_label": "Rename",
				"condition": self.status == "Active",
				"doc_method": "rename",
				"group": f"{server_type.title()} Actions",
			},
			{
				"action": "Reboot server",
				"description": f"Reboot the {server_type}",
				"button_label": "Reboot",
				"condition": self.should_show_reboot(),
				"doc_method": "reboot",
				"group": f"{server_type.title()} Actions",
			},
			{
				"action": "Cleanup Server",
				"description": f"Cleanup unused files on the {server_type}",
				"button_label": "Cleanup",
				"condition": self.status == "Active" and self.doctype == "Server",
				"doc_method": "cleanup_unused_files",
				"group": f"{server_type.title()} Actions",
			},
			# Disabling autoscale temporarily as we are working on improving the stability of this system.
			# Also will rewrite the implementation using the new workflow engine.
			# Some file locking mechanism is broken as well, due to recent lock strategy switches.
			# {
			# 	"action": "Enable Autoscale",
			# 	"description": "Setup a secondary application server to autoscale to during high loads",
			# 	"button_label": "Enable",
			# 	"condition": self.status == "Active"
			# 	and self.doctype == "Server"
			# 	and not self.secondary_server
			# 	and not getattr(self, "is_unified_server", False)
			# 	and self.cluster in self._get_clusters_with_autoscale_support(),
			# 	"group": "Application Server Actions",
			# },
			{
				"action": "Disable Autoscale",
				"description": "Turn off autoscaling and remove the secondary application server.",
				"button_label": "Disable",
				"condition": (
					self.status == "Active"
					and self.doctype == "Server"
					# Only applicable for primary application servers
					and self.secondary_server
					and self.benches_on_shared_volume
				),
				"group": "Application Server Actions",
			},
			{
				"action": "Drop server",
				"description": (
					"Drop both the application and database servers"
					if not getattr(self, "is_unified_server", False)
					else "Drop the unified server"
				),
				"button_label": "Drop",
				"condition": self.status == "Active" and self.doctype == "Server",
				"doc_method": "drop_server",
				"group": "Dangerous Actions",
			},
		]

		for action in actions:
			action["server_doctype"] = self.doctype
			action["server_name"] = self.name

		return [action for action in actions if action.get("condition", True)]

	def should_show_reboot(self) -> bool:
		if self.doctype == "Server":
			return True

		if self.doctype == "Database Server":
			return bool(not getattr(self, "is_unified_server", False))

		return False

	def get_data_disk_size(self) -> int:
		"""Get servers data disk size"""
		mountpoint = self.guess_data_disk_mountpoint()
		volume = self.find_mountpoint_volume(mountpoint)

		if not volume:  # Volume might not be attached as soon as the server is created
			return 0

		return frappe.db.get_value(
			"Virtual Machine Volume",
			{"volume_id": volume.volume_id, "parent": volume.parent},
			"size",
		)

	def _get_app_and_database_servers(self) -> tuple[Server, DatabaseServer]:
		if self.doctype == "Database Server":
			app_server_name = frappe.db.get_value("Server", {"database_server": self.name}, "name")
			app_server = frappe.get_doc("Server", app_server_name)
			return app_server, self

		db_server = frappe.get_doc("Database Server", self.database_server)
		return self, db_server

	@dashboard_whitelist()
	def drop_server(self):
		app_server, db_server = self._get_app_and_database_servers()
		app_server.archive()

		# Don't need to archive db server explicitly if it's a unified server
		if app_server.is_unified_server:
			return

		db_server.archive()

	@dashboard_whitelist()
	def toggle_auto_increase_storage(self, enable: bool):
		"""Toggle auto disk increase."""
		app_server, database_server = self._get_app_and_database_servers()

		app_server.auto_increase_storage = enable
		database_server.auto_increase_storage = enable

		app_server.save()
		database_server.save()

	def autoname(self):
		if not self.domain:
			self.domain = frappe.db.get_single_value("Press Settings", "domain")
		self.name = f"{self.hostname}.{self.domain}"
		if self.doctype in ["Database Server", "Server", "Proxy Server"] and self.is_self_hosted:
			self.name = f"{self.hostname}.{self.self_hosted_server_domain}"

	def validate(self):
		self.validate_cluster()
		self.validate_agent_password()
		if self.doctype == "Database Server" and not self.self_hosted_mariadb_server:
			self.self_hosted_mariadb_server = self.private_ip

		if not self.hostname_abbreviation:
			self._set_hostname_abbreviation()

		self.validate_mounts()

	def _set_hostname_abbreviation(self):
		self.hostname_abbreviation = get_hostname_abbreviation(self.hostname)

	def after_insert(self):
		if self.ip:
			if self.doctype not in ["Database Server", "Server", "Proxy Server"] or not self.is_self_hosted:
				self.create_dns_record()
				self.update_virtual_machine_name()

		elif (
			self.private_ip
			and self.doctype in ["Server", "Database Server"]
			and not self.is_self_hosted
			and not frappe.flags.in_test
		):
			self.create_dns_record()
			self.update_virtual_machine_name()

	@frappe.whitelist()
	def create_dns_record(self):
		try:
			domain = frappe.get_doc("Root Domain", self.domain)

			if domain.generic_dns_provider:
				return

			client = boto3.client(
				"route53",
				aws_access_key_id=domain.aws_access_key_id,
				aws_secret_access_key=domain.get_password("aws_secret_access_key"),
				region_name=domain.aws_region,
			)
			zones = client.list_hosted_zones_by_name()["HostedZones"]
			# list_hosted_zones_by_name returns a lexicographically ordered list of zones
			# i.e. x.example.com comes after example.com
			# Name field has a trailing dot
			hosted_zone = find(reversed(zones), lambda x: domain.name.endswith(x["Name"][:-1]))["Id"]
			client.change_resource_record_sets(
				ChangeBatch={
					"Changes": [
						{
							"Action": "UPSERT",
							"ResourceRecordSet": {
								"Name": self.name,
								"Type": "A",
								"TTL": 3600 if self.doctype == "Proxy Server" else 300,
								"ResourceRecords": [{"Value": self.ip or self.private_ip}],
							},
						}
					]
				},
				HostedZoneId=hosted_zone,
			)
		except Exception:
			log_error("Route 53 Record Creation Error", domain=domain.name, server=self.name)

	def add_to_public_groups(self):
		groups_table = frappe.qb.DocType("Release Group")
		versions_table = frappe.qb.DocType("Frappe Version")
		groups = (
			frappe.qb.from_(groups_table)
			.join(versions_table)
			.on(groups_table.version == versions_table.name)
			.select(groups_table.name)
			.where(groups_table.public == 1)
			.where(groups_table.enabled == 1)
			.where(versions_table.status != "End of Life")  # signup hides these versions
			.run(pluck=True)
		)
		for group_name in groups:
			group: ReleaseGroup = frappe.get_doc("Release Group", group_name)
			with suppress(frappe.ValidationError):
				group.add_server(str(self.name), deploy=True)

	@frappe.whitelist()
	def enable_for_new_benches_and_sites(self):
		if not self.public:
			frappe.throw(
				"This action is only available for public servers. This server is private, so it can't be enabled for new benches and sites."
			)

		server = self.get_server_enabled_for_new_benches_and_sites()
		self.add_to_public_groups()
		if server:
			frappe.msgprint(_("Server {0} is already enabled for new benches and sites").format(server))

		else:
			self.use_for_new_benches = True
			self.use_for_new_sites = True
			self.save()

	def get_server_enabled_for_new_benches_and_sites(self):
		return frappe.db.get_value(
			"Server",
			{
				"name": ("!=", self.name),
				"is_primary": True,
				"status": "Active",
				"use_for_new_benches": True,
				"use_for_new_sites": True,
				"public": True,
				"cluster": self.cluster,
			},
			pluck=True,
		)

	@frappe.whitelist()
	def disable_for_new_benches_and_sites(self):
		self.use_for_new_benches = False
		self.use_for_new_sites = False
		self.save()

	def remove_from_public_groups(self, force=False):
		groups: list[str] = frappe.get_all(
			"Release Group",
			{
				"public": True,
				"enabled": True,
			},
			pluck="name",
		)
		active_benches_groups: list[str] = frappe.get_all(
			"Bench",
			{"status": "Active", "group": ("in", groups), "server": self.name},
			pluck="group",
		)
		parent_filter = {"parent": ("in", groups)}
		if not force:
			parent_filter = {"parent": ("in", set(groups) - set(active_benches_groups))}

		frappe.db.delete(
			"Release Group Server",
			{"server": self.name, **parent_filter},
			pluck="parent",
		)

	def validate_cluster(self):
		if not self.cluster:
			self.cluster = frappe.db.get_value("Root Domain", self.domain, "default_cluster")
		if not self.cluster:
			frappe.throw("Default Cluster not found", frappe.ValidationError)

	def validate_agent_password(self):
		# In case of unified servers the agent password is set during creation of the virtual machine
		if not self.agent_password:
			self.agent_password = frappe.generate_hash(length=32)

	def get_agent_repository_url(self):
		settings = frappe.get_single("Press Settings")
		repository_owner = settings.agent_repository_owner or "frappe"
		return f"https://github.com/{repository_owner}/agent"

	def get_agent_repository_branch(self):
		settings = frappe.get_single("Press Settings")
		return settings.branch or "master"

	@frappe.whitelist()
	@safe_for_readers
	def ping_agent(self):
		agent = Agent(self.name, self.doctype)
		return agent.ping()

	@frappe.whitelist()
	@safe_for_readers
	def ping_mariadb(self) -> bool:
		try:
			agent = Agent(self.name, self.doctype)
			return agent.ping_database(self).get("reachable")
		except Exception:
			return False

	@frappe.whitelist()
	def ping_agent_job(self):
		agent = Agent(self.name, self.doctype)
		return agent.create_agent_job("Ping Job", "ping_job").name

	@frappe.whitelist()
	def update_agent(self):
		agent = Agent(self.name, self.doctype)
		return agent.update()

	@frappe.whitelist()
	def prepare_server(self):
		if self.provider == "Generic":
			self._prepare_server()
		else:
			frappe.enqueue_doc(self.doctype, self.name, "_prepare_server", queue="long", timeout=2400)

	def _prepare_server(self):
		try:
			ansible = None

			if self.provider == "Scaleway":
				ansible = Ansible(
					playbook="scaleway.yml",
					server=self,
					user="ubuntu",
					variables={
						"private_ip": self.private_ip,
						"private_mac_address": self.private_mac_address,
						"private_vlan_id": self.private_vlan_id,
					},
				)
			elif self.provider == "AWS EC2":
				ansible = Ansible(playbook="aws.yml", server=self, user="ubuntu")
			elif self.provider == "OCI":
				ansible = Ansible(playbook="oci.yml", server=self, user="ubuntu")
			elif self.provider == "Vodacom":
				ansible = Ansible(playbook="vodacom.yml", server=self, user="ubuntu")

			if self.provider != "Generic" and ansible:
				ansible.run()

			self.reload()
			self.is_server_prepared = True
			self.save()
		except Exception:
			log_error("Server Preparation Exception", server=self.as_dict())

	@frappe.whitelist()
	def setup_unified_server(self):
		"""Setup both the application server and its associated database server (unified plays on vm)."""
		frappe.enqueue_doc(self.doctype, self.name, "_setup_unified_server", queue="long", timeout=2400)

	def _setup_unified_server(self):
		agent_password = self.get_password("agent_password")
		agent_repository_url = self.get_agent_repository_url()
		agent_branch = self.get_agent_repository_branch()
		certificate = self.get_certificate()
		log_server, kibana_password = self.get_log_server()
		agent_sentry_dsn = frappe.db.get_single_value("Press Settings", "agent_sentry_dsn")
		database_server: DatabaseServer = frappe.get_doc("Database Server", self.database_server)
		database_server_config = database_server._get_config()

		self.status = "Installing"
		database_server.status = "Installing"
		self.save()
		database_server.save()

		try:
			ansible = Ansible(
				playbook="unified_server.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={
					"fail2ban_ignore_ips": fail2ban.ignore_ips(),
					"server": self.name,
					"private_ip": self.private_ip,
					"proxy_ip": self.get_proxy_ip(),
					"workers": "2",
					"agent_password": agent_password,
					"agent_repository_url": agent_repository_url,
					"agent_branch": agent_branch,
					"agent_sentry_dsn": agent_sentry_dsn,
					"monitoring_password": self.get_monitoring_password(),
					"log_server": log_server,
					"kibana_password": kibana_password,
					"certificate_private_key": certificate.get_private_key(),
					"certificate_full_chain": certificate.full_chain,
					"certificate_intermediate_chain": certificate.intermediate_chain,
					"docker_depends_on_mounts": self.docker_depends_on_mounts,
					"docker_data_root": self.docker_data_root,
					"db_port": database_server.db_port,
					"agent_repository_branch_or_commit_ref": self.get_agent_repository_branch(),
					"agent_update_args": " --skip-repo-setup=true",
					"server_id": database_server.server_id,
					"allocator": database_server.memory_allocator.lower(),
					"mariadb_root_password": database_server_config.mariadb_root_password,
					"mariadb_monitor_password": database_server_config.mariadb_monitor_password,
					"mariadb_depends_on_mounts": database_server_config.mariadb_depends_on_mounts,
					"nat_gateway_ip": self.get_nat_gateway_ip(),
					**self.get_mount_variables(),  # Currently same as database server since no volumes
				},
			)
			play = ansible.run()
			self.reload()
			database_server = database_server.reload()

			if play.status == "Success":
				self.status = "Active"
				self.is_server_setup = True
				self.set_auditd_setup_from_base_playbook()
				database_server.status = "Active"
				database_server.is_server_setup = True
				database_server.set_auditd_setup_from_base_playbook()
			else:
				self.status = "Broken"
				database_server.status = "Broken"
		except Exception:
			self.status = "Broken"
			database_server.status = "Broken"
			log_error("Unified Server Setup Exception", server=self.as_dict())

		self.save()
		database_server.save()

	@frappe.whitelist()
	def setup_server(self):
		self.status = "Installing"
		self.save()
		frappe.enqueue_doc(self.doctype, self.name, "_setup_server", queue="long", timeout=2400)

	@frappe.whitelist()
	def install_nginx(self):
		self.status = "Installing"
		self.save()
		frappe.enqueue_doc(self.doctype, self.name, "_install_nginx", queue="long", timeout=1200)

	def _install_nginx(self):
		try:
			ansible = Ansible(
				playbook="nginx.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			play = ansible.run()
			self.reload()
			if play.status == "Success":
				self.status = "Active"
			else:
				self.status = "Broken"
		except Exception:
			self.status = "Broken"
			log_error("NGINX Install Exception", server=self.as_dict())
		self.save()

	@frappe.whitelist()
	def install_filebeat(self):
		frappe.enqueue_doc(self.doctype, self.name, "_install_filebeat", queue="long", timeout=3600)

	def _install_filebeat(self):
		log_server = frappe.db.get_single_value("Press Settings", "log_server")
		if log_server:
			kibana_password = frappe.get_doc("Log Server", log_server).get_password("kibana_password")
		else:
			kibana_password = None

		try:
			ansible = Ansible(
				playbook="filebeat.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={
					"server_type": self.doctype,
					"server": self.name,
					"log_server": log_server,
					"kibana_password": kibana_password,
				},
			)
			ansible.run()
		except Exception:
			log_error("Filebeat Install Exception", server=self.as_dict())

	def install_wazuh_agent_if_configured(self):
		if is_wazuh_configured():
			self.install_wazuh_agent()

	@frappe.whitelist()
	def install_wazuh_agent(self):
		if not is_wazuh_configured():
			frappe.throw("Please configure Wazuh Server and Wazuh Agent Version in Press Settings")
		# Stamped before the enqueue, so a server we cannot even queue still yields its turn.
		# db_set, not frappe.db.set_value, so a later self.save() sees the new modified
		self.db_set("wazuh_install_last_attempt", frappe.utils.now_datetime())
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"_install_wazuh_agent",
			wazuh_server=frappe.db.get_single_value("Press Settings", "wazuh_server"),
			wazuh_agent_version=frappe.db.get_single_value("Press Settings", "wazuh_agent_version"),
			queue="long",
			timeout=3600,
			# The hourly reconcile must not queue a second play while one is still running
			job_id=f"wazuh_install:{self.doctype}:{self.name}",
			deduplicate=True,
		)

	def _install_wazuh_agent(self, wazuh_server: str, wazuh_agent_version: str):
		try:
			ansible = Ansible(
				playbook="wazuh_agent_install.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={
					"wazuh_manager": wazuh_server,
					"wazuh_agent_name": self.name,
					"wazuh_agent_version": wazuh_agent_version,
					# Re-register even if a stale key is left over, the manager has dropped us
					"wazuh_force_enrollment": self.wazuh_agent_status == UNREGISTERED_WAZUH_AGENT_STATUS,
				},
			)
			play = ansible.run()
			if play.status == "Success":
				# Not save(), so an unrelated validation error cannot hide a successful play
				frappe.db.set_value(self.doctype, self.name, "is_wazuh_agent_installed", True)
		except Exception:
			log_error("Wazuh Agent Install Exception", server=self.as_dict())

	@frappe.whitelist()
	def uninstall_wazuh_agent(self):
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"_uninstall_wazuh_agent",
			queue="long",
			timeout=1200,
		)

	def _uninstall_wazuh_agent(self):
		if not self.is_wazuh_agent_installed:
			return
		try:
			ansible = Ansible(
				playbook="wazuh_agent_uninstall.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			play = ansible.run()
			if play.status == "Success":
				frappe.db.set_value(
					self.doctype,
					self.name,
					{"is_wazuh_agent_installed": False, "wazuh_agent_status": None},
				)
		except Exception:
			log_error("Wazuh Agent Uninstall Exception", server=self.as_dict())

	@frappe.whitelist()
	def deregister_wazuh_agent(self):
		frappe.enqueue_doc(self.doctype, self.name, "_deregister_wazuh_agent")

	def _deregister_wazuh_agent(self):
		try:
			WazuhManager().delete_agent(self.name)
			frappe.db.set_value(self.doctype, self.name, "wazuh_agent_status", None)
		except Exception:
			log_error("Wazuh Agent Deregister Exception", server=self.as_dict())

	@frappe.whitelist()
	def install_exporters(self):
		frappe.enqueue_doc(self.doctype, self.name, "_install_exporters", queue="long", timeout=1200)

	@frappe.whitelist()
	def ping_ansible(self) -> AnsiblePlay | None:
		try:
			ansible = Ansible(
				playbook="ping.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			return ansible.run()
		except Exception:
			log_error("Server Ping Exception", server=self.as_dict())
			return None

	@frappe.whitelist()
	def restore_truncated_configs_ansible(self):
		frappe.enqueue_doc(self.doctype, self.name, "restore_truncated_configs", queue="long", timeout=1200)

	def restore_truncated_configs(self, wait_for_reboot: bool = False) -> AnsiblePlay | None:
		"""Restore the config files that a truncated write left unreadable."""
		# Public servers never fill up, and the per-file check on their many sites outlasts the job timeout
		if self.public:
			return None
		ansible = Ansible(
			playbook="restore_truncated_configs.yml",
			server=self,
			user=self._ssh_user(),
			port=self._ssh_port(),
			variables={"wait_for_reboot": wait_for_reboot},
		)
		play = ansible.run()
		if play.status != "Success":
			frappe.throw(f"Failed to restore truncated configs on server: {self.name}")
		return play

	@frappe.whitelist()
	def update_agent_ansible(self):
		self.validate_agent_update_allowed()
		# ponytail: 1h, not the long queue's 1500s — a busy rq worker's warm shutdown alone is 1500s
		frappe.enqueue_doc(self.doctype, self.name, "_update_agent_ansible", queue="long", timeout=3600)

	def validate_agent_update_allowed(self):
		if self.disable_agent_update:
			frappe.throw(f"Agent update is disabled on {self.name}")

	def _update_agent_ansible(self, throw_on_failure: bool = False):
		self.validate_agent_update_allowed()
		try:
			agent_branch = frappe.get_value("Press Settings", "Press Settings", "branch")
			if not agent_branch:
				agent_branch = "upstream/master"
			else:
				agent_branch = f"upstream/{agent_branch}"
			ansible = Ansible(
				playbook="update_agent.yml",
				variables={
					"agent_repository_url": self.get_agent_repository_url(),
					"agent_repository_branch_or_commit_ref": agent_branch,
					"agent_update_args": " --skip-repo-setup=true",
				},
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			play = ansible.run()
			if throw_on_failure and play.status != "Success":
				raise Exception("Failed to update agent")
		except Exception as e:
			if throw_on_failure:
				raise e
			log_error("Agent Update Exception", server=self.as_dict())

	@frappe.whitelist()
	def fetch_keys(self):
		try:
			ansible = Ansible(playbook="keys.yml", server=self)
			ansible.run()
		except Exception:
			log_error("Server Key Fetch Exception", server=self.as_dict())

	@frappe.whitelist()
	def ping_ansible_unprepared(self):
		try:
			if self.provider in ("AWS EC2", "OCI", "Scaleway"):
				ansible = Ansible(
					playbook="ping.yml",
					server=self,
					user="ubuntu",
				)
				ansible.run()
		except Exception:
			log_error("Unprepared Server Ping Exception", server=self.as_dict())

	@dashboard_whitelist()
	@frappe.whitelist()
	def cleanup_unused_files(self, force: bool = True):
		# User-triggered cleanup forces; the scheduled sweep passes force=False.
		if self.running_cleanup_job():
			frappe.throw(
				"A cleanup job is already running on this server. Please wait for it to finish before starting another.",
				OngoingAgentJob,
			)

		self._cleanup_unused_files(force=force)

	@dashboard_whitelist()
	def running_cleanup_job(self) -> str | None:
		"""The cleanup job that blocks a new cleanup. The dashboard links to it."""
		with suppress(frappe.DoesNotExistError):
			cleanup_job: "AgentJob" = frappe.get_last_doc(
				"Agent Job", {"server": self.name, "job_type": "Cleanup Unused Files"}
			)
			if cleanup_job.status in ["Running", "Pending"]:
				return cleanup_job.name
		return None

	def is_build_server(self) -> bool:
		# Not a field in all subclasses
		if getattr(self, "use_for_build", False):
			return True

		name = frappe.db.get_single_value("Press Settings", "build_server")
		if name == self.name:
			return True

		# Whether build_server explicitly set on Release Group
		count = frappe.db.count(
			"Release Group",
			{
				"enabled": True,
				"build_server": self.name,
			},
		)
		if isinstance(count, (int, float)):
			return count > 0
		return False

	def _cleanup_unused_files(self, force: bool = False):
		if self.is_build_server():
			return
		agent = Agent(self.name, self.doctype)
		if not force and agent.should_skip_requests():
			return
		if force and self.agent_disk_full():
			self.break_glass()
		agent.cleanup_unused_files(force)

	def agent_disk_full(self) -> bool:
		# On unified servers the agent shares the data disk; a full data volume starves it.
		return self.free_space("/") < GLASS_FILE_SIZE

	def on_trash(self):
		plays = frappe.get_all("Ansible Play", filters={"server": self.name})
		for play in plays:
			frappe.delete_doc("Ansible Play", play.name)

	def break_glass(self):
		"""
		Remove glass file with simple ssh command to make free space

		Space is required for playbooks to run, growpart command, etc.
		"""
		proxy = frappe.db.get_value("Proxy Server", {"status": "Active", "cluster": self.cluster}, "name")

		try:
			subprocess.check_output(
				shlex.split(
					f"ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -J root@{proxy} root@{self.name} -t rm /root/glass"
				),
				stderr=subprocess.STDOUT,
			)
		except subprocess.CalledProcessError as e:
			frappe.log_error(
				title="Error removing glassfile",
				message=e.output.decode(),
				reference_doctype=self.doctype,
				reference_name=self.name,
			)

	def get_server_from_device(self, device: str) -> "BaseServer":
		if self.provider == "Hetzner":
			volume_id = device.removeprefix("/dev/disk/by-id/scsi-0HC_Volume_")
		else:
			volume_id = device.removeprefix("/dev/disk/by-id/nvme-Amazon_Elastic_Block_Store_")
			if not volume_id.startswith("vol-"):
				volume_id = volume_id.replace("vol", "vol-", 1)

		virtual_machine = frappe.get_value("Virtual Machine Volume", {"volume_id": volume_id}, "parent")

		if virtual_machine == self.virtual_machine:
			return self

		nfs_server_name = frappe.get_value("NFS Server", {"virtual_machine": virtual_machine}, "name")
		return frappe.get_doc("NFS Server", nfs_server_name)

	def extend_ec2_volume(self, device=None, log: str | None = None):
		if self.provider not in ("AWS EC2", "OCI", "Hetzner"):
			return
		# Restart MariaDB if MariaDB disk is full
		mountpoint = self.guess_data_disk_mountpoint()
		restart_mariadb = self.doctype == "Database Server" and self.is_disk_full(
			mountpoint
		)  # check before breaking glass to ensure state of mariadb
		self.break_glass()
		if not device:
			# Try the best guess. Try extending the data volume
			volume = self.find_mountpoint_volume(mountpoint)
			assert volume is not None, "Volume not found"
			assert volume.volume_id is not None, "Volume ID not found"
			device = self.get_device_from_volume_id(volume.volume_id)

		server = self.get_server_from_device(device)

		try:
			ansible = Ansible(
				playbook="extend_ec2_volume.yml",
				server=server,
				user=server._ssh_user(),
				port=server._ssh_port(),
				variables={"restart_mariadb": restart_mariadb, "device": device},
			)
			play = ansible.run()
			if log:
				frappe.db.set_value("Add On Storage Log", log, "extend_ec2_play", play.name)
				frappe.db.commit()
		except Exception:
			log_error("EC2 Volume Extend Exception", server=server.as_dict())
			return
		restore_configs_after_extend(server, play)

	def enqueue_extend_ec2_volume(self, device, log):
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"extend_ec2_volume",
			device=device,
			log=log,
			at_front=True,
			queue="long",
		)

	def extend_frappe_compute_volume(self, device=None, log: str | None = None):
		# Copied over from extend_ec2_volume
		# Restart MariaDB if MariaDB disk is full
		mountpoint = "/"  # Root only for now
		restart_mariadb = self.doctype == "Database Server" and self.is_disk_full(
			mountpoint
		)  # check before breaking glass to ensure state of mariadb
		self.break_glass()

		if not device:
			# Try the best guess. Try extending the data volume
			volume = self.find_mountpoint_volume(mountpoint)
			assert volume is not None, "Volume not found"
			assert volume.volume_id is not None, "Volume ID not found"
			device = volume.device

		try:
			ansible = Ansible(
				playbook="extend_frappe_compute_volume.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={"restart_mariadb": restart_mariadb, "device": device},
			)
			play = ansible.run()
		except Exception:
			log_error("Frappe Compute Volume Extend Exception", server=self.as_dict())
			return
		restore_configs_after_extend(self, play)

	def enqueue_extend_frappe_compute_volume(self, device, log):
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"extend_frappe_compute_volume",
			device=device,
			log=log,
			at_front=True,
			queue="long",
		)

	@cached_property
	def time_to_wait_before_updating_volume(self) -> timedelta | int:
		if self.provider != "AWS EC2":
			return 0

		last_updated_at = frappe.get_value(
			"Virtual Machine Volume",
			{"parent": self.virtual_machine, "idx": 1},  # first volume is likely main
			"last_updated_at",
		)

		if not last_updated_at:
			return 0

		diff = frappe.utils.now_datetime() - last_updated_at
		remaining = timedelta(hours=6) - diff
		return remaining if remaining > timedelta(0) else 0

	@frappe.whitelist()
	def increase_disk_size(self, increment=50, mountpoint=None, log: str | None = None):
		if not mountpoint:
			mountpoint = self.guess_data_disk_mountpoint()
		if self.provider not in DISK_RESIZE_PROVIDERS and not self.is_docker_volume(mountpoint):
			return
		if self.provider == "AWS EC2" and self.time_to_wait_before_updating_volume:
			frappe.throw(
				f"Please wait {fmt_timedelta(self.time_to_wait_before_updating_volume)} before resizing volume",
				VolumeResizeLimitError,
			)

		volume = self.find_mountpoint_volume(mountpoint)
		assert volume is not None, f"Volume not found for mountpoint {mountpoint}"
		# Get the parent of the volume directly instead of guessing.
		assert volume.parent is not None, "Virtual Machine not found for volume"
		assert volume.volume_id is not None, "Volume ID not found"
		virtual_machine: "VirtualMachine" = frappe.get_doc("Virtual Machine", volume.parent)
		virtual_machine.increase_disk_size(volume.volume_id, increment)
		# Hetzner volumes have no partition, so resize2fs in extend_ec2_volume.yml grows them as is
		if self.provider in ("AWS EC2", "Hetzner"):
			device = self.get_device_from_volume_id(volume.volume_id)
			self.enqueue_extend_ec2_volume(device, log)
		elif self.provider == "OCI":
			# TODO: Add support for volumes on OCI
			# Non-boot volumes might not need resize
			self.break_glass()
			self.reboot()
		elif self.provider == "Frappe Compute":
			device = self.get_device_from_volume_id(volume.volume_id)
			self.enqueue_extend_frappe_compute_volume(device, log)

	def guess_data_disk_mountpoint(self) -> str:
		if not hasattr(self, "has_data_volume") or not self.has_data_volume:
			return "/"

		volumes = self.get_volume_mounts()
		if volumes or self.has_data_volume:
			# Adding this condition since this method is called from both server and database server doctypes
			if self.doctype == "Server":
				mountpoint = BENCH_DATA_MNT_POINT
			elif self.doctype == "Database Server":
				mountpoint = MARIADB_DATA_MNT_POINT
		else:
			mountpoint = "/"
		return mountpoint

	def find_mountpoint_volume(self, mountpoint) -> "VirtualMachineVolume" | None:
		volume_id = None
		if self.provider == "Generic":
			return None

		machine: "VirtualMachine" = frappe.get_doc("Virtual Machine", self.virtual_machine)

		if volume_id:
			# Return the volume doc immediately
			return find(machine.volumes, lambda x: x.volume_id == volume_id)

		if len(machine.volumes) == 1:
			# If there is only one volume,
			# then all mountpoints are on the same volume
			return machine.volumes[0]

		volumes = self.get_volume_mounts()
		volume = find(volumes, lambda x: x.mount_point == mountpoint)
		if volume:
			# If the volume is in `mounts`, that means it's a data volume
			return volume
		# Otherwise it's a root volume
		return find(machine.volumes, lambda v: v.device == "/dev/sda1")

	def update_virtual_machine_name(self):
		if not self.virtual_machine:
			return None
		virtual_machine = frappe.get_doc("Virtual Machine", self.virtual_machine)
		return virtual_machine.update_name_tag(self.name)

	def create_subscription(self, plan):
		self._create_initial_plan_change(plan)

	def _create_initial_plan_change(self, plan):
		frappe.get_doc(
			{
				"doctype": "Plan Change",
				"document_type": self.doctype,
				"document_name": self.name,
				"from_plan": "",
				"to_plan": plan,
				"type": "Initial Plan",
				"timestamp": self.creation,
			}
		).insert(ignore_permissions=True)

	@property
	def subscription(self):
		name = frappe.db.get_value(
			"Subscription",
			{
				"document_type": self.doctype,
				"document_name": self.name,
				"plan_type": "Server Plan",
				"plan": self.plan,
			},
		)
		return frappe.get_doc("Subscription", name) if name else None

	@property
	def add_on_storage_subscription(self):
		name = frappe.db.get_value(
			"Subscription",
			{
				"document_type": self.doctype,
				"document_name": self.name,
				"plan_type": "Server Storage Plan",
			},
		)
		return frappe.get_doc("Subscription", name) if name else None

	@frappe.whitelist()
	def rename_server(self):
		self.status = "Installing"
		self.save()
		frappe.enqueue_doc(self.doctype, self.name, "_rename_server", queue="long", timeout=2400)

	def remove_from_release_groups(self):
		"""Remove application server from all enabled release groups.
		This is done to allow successful deploys on the release group post server archival
		"""
		if self.doctype != "Server":
			return

		# Incase function is used independently of archival flow.
		if frappe.get_all(
			"Bench",
			filters={"server": self.name, "status": ("!=", "Archived")},
			ignore_ifnull=True,
		):
			frappe.throw(
				_(
					"Cannot modify bench group. Please drop all active benches from their respective dashboards."
				)
			)

		ReleaseGroup = frappe.qb.DocType("Release Group")
		ReleaseGroupServer = frappe.qb.DocType("Release Group Server")

		release_group_filter = (
			frappe.qb.from_(ReleaseGroupServer)
			.select(ReleaseGroupServer.parent)
			.where(ReleaseGroupServer.server == self.name)
		)

		query = (
			frappe.qb.from_(ReleaseGroup)
			.join(ReleaseGroupServer)
			.on(ReleaseGroupServer.parent == ReleaseGroup.name)
			.select(ReleaseGroup.name, Count(ReleaseGroupServer.server).as_("server_count"))
			.where(ReleaseGroup.enabled == 1)
			.where(ReleaseGroup.name.isin(release_group_filter))
			.groupby(ReleaseGroup.name)
		)

		results = query.run(as_dict=True)

		# Disable all release groups that just had this server in them.
		frappe.db.set_value(
			"Release Group",
			{
				"name": (
					"in",
					[group["name"] for group in results if group["server_count"] == 1],
				)
			},
			"enabled",
			False,
		)

		# Remove server from all other release groups.
		frappe.db.delete(
			"Release Group Server",
			{
				"server": self.name,
				"parent": (
					"in",
					[group["name"] for group in results if group["server_count"] > 1],
				),
			},
		)

	@frappe.whitelist()
	def archive(self, reason=None):  # noqa: C901
		if self.status == "Archived":
			frappe.msgprint(_("Server {0} has already been archived.").format(self.name))
			return

		if frappe.db.exists(
			"Press Job",
			{
				"job_type": "Archive Server",
				"server": self.name,
				"server_type": self.doctype,
				"status": "Success",
			},
		):
			self.status = "Archived"
			self.save()
			frappe.msgprint(_("Server {0} has already been archived.").format(self.name))
			return

		if self.virtual_machine:
			vm_status = frappe.db.get_value("Virtual Machine", self.virtual_machine, "status")
			if vm_status == "Terminated":
				self.status = "Archived"
				self.save()
				self.disable_subscription()
				return

		if frappe.db.exists(
			"Press Job",
			{
				"job_type": "Archive Server",
				"server": self.name,
				"server_type": self.doctype,
				"status": ("in", ("Running", "Pending")),
				"creation": (
					">",
					frappe.utils.add_to_date(frappe.utils.now(), minutes=-30),
				),
			},
		):
			frappe.throw(
				_(
					"Archival of Server {0} is already in progress. Please wait for the current archival process to complete before attempting to archive again."
				).format(self.name)
			)

		if frappe.get_all(
			"Site",
			filters={"server": self.name, "status": ("!=", "Archived")},
			ignore_ifnull=True,
		):
			frappe.throw(
				_(
					"Cannot archive a server with sites on it. Please archive all the sites before performing the drop action."
				)
			)

		self.archive_benches()

		if self.is_wazuh_agent_installed:
			self.uninstall_wazuh_agent()

		if frappe.db.get_single_value("Press Settings", "wazuh_api_url"):
			self.deregister_wazuh_agent()

		self.status = "Pending"
		self.save()
		if self.is_self_hosted:
			self.status = "Archived"
			self.save()

			if self.doctype == "Server":
				frappe.db.set_value("Self Hosted Server", {"server": self.name}, "status", "Archived")

		else:
			frappe.enqueue_doc(
				self.doctype,
				self.name,
				"_archive",
				reason=reason,
				queue="long",
				enqueue_after_commit=True,
			)
		self.disable_subscription()
		self.remove_from_release_groups()

	def archive_benches(self):
		"""Archive the bench records left on the server.

		The server has no sites left and its machine is about to be terminated,
		so nothing has to be removed from it. Asking the user to archive the
		benches first only blocks the drop: a bench that never came up cannot be
		archived through the agent, and the dashboard offers no archive action.
		"""
		from press.press.doctype.bench.bench import Bench

		benches = [
			Bench("Bench", name)
			for name in frappe.get_all(
				"Bench",
				filters={"server": self.name, "status": ("!=", "Archived")},
				pluck="name",
				ignore_ifnull=True,
			)
		]

		# Check every bench before archiving any. check_unarchived_sites commits,
		# so a bench that fails the check halfway would leave the earlier ones
		# archived while the server archive aborts.
		for bench in benches:
			bench.check_unarchived_sites()

		for bench in benches:
			if bench.is_ssh_proxy_setup:
				bench.remove_ssh_user()
			frappe.db.set_value("Bench", bench.name, "status", "Archived")

	def _archive(self, reason=None):
		self.run_press_job("Archive Server", arguments={"reason": reason})

	def mark_provisioning_failed(self):
		"""The machine is gone, so stop billing for a server that cannot come up."""
		frappe.db.set_value(self.doctype, self.name, "status", "Broken")
		self.disable_subscription()

	def disable_subscription(self):
		subscription = self.subscription
		if subscription:
			subscription.disable()

		# disable add-on storage subscription
		add_on_storage_subscription = self.add_on_storage_subscription
		if add_on_storage_subscription:
			add_on_storage_subscription.disable()

	def can_change_plan(  # noqa: C901
		self, ignore_card_setup: bool, new_plan: ServerPlan, upgrade_disk: bool = False
	) -> None:
		if is_system_user(frappe.session.user):
			return

		if ignore_card_setup:
			return

		team = frappe.get_doc("Team", self.team)

		if team.parent_team:
			team = frappe.get_doc("Team", team.parent_team)

		if team.payment_mode == "Paid By Partner" and team.billing_team:
			team = frappe.get_doc("Team", team.billing_team)

		if not (team.default_payment_method or team.get_balance()):
			frappe.throw(
				"Cannot change plan: please add a card or prepaid credits to your billing account on Frappe Cloud."
			)

		# The current plan is already in the team's subscribed amount, so only the increase counts
		price_increase = new_plan.price_usd - (
			frappe.db.get_value("Server Plan", self.plan, "price_usd") or 0
		)
		if is_limits_exceeded(price_increase):
			frappe.throw(
				f"Changing to this plan would push your subscriptions over your team's spending limit. Please raise your spending limit in billing, or choose a cheaper plan. {docs.doc_link(docs.SERVER_PLAN)}."
			)

		cluster: Cluster = frappe.get_doc("Cluster", self.cluster)
		instance_id = frappe.db.get_value("Virtual Machine", self.virtual_machine, "instance_id")
		if not cluster.check_machine_availability(new_plan.instance_type, instance_id):
			frappe.throw(
				f"Cannot change plan right now since the instance type {new_plan.instance_type} is not available. Try again later."
			)
		if not cluster.check_quota(new_plan.instance_type, virtual_machine=self.virtual_machine):
			frappe.throw(
				f"Insufficient quota to resize to {new_plan.instance_type} in this region. Please try again after a few hours or reach out at support.frappe.io."
			)

		if self.provider == "Hetzner" and self.virtual_machine:
			current_machine_type, current_root_disk_size = frappe.db.get_value(
				"Virtual Machine", self.virtual_machine, ["machine_type", "root_disk_size"]
			)
			if current_machine_type == new_plan.instance_type and not upgrade_disk:
				frappe.throw(
					f"Cannot resize: selected plan uses the same server type ({new_plan.instance_type}) as the current server. Choose a different plan or enable disk upgrade."
				)
			if upgrade_disk and current_root_disk_size >= new_plan.disk:
				frappe.throw(
					f"Cannot upgrade disk: selected plan's disk ({new_plan.disk} GB) is not larger than the current disk size ({current_root_disk_size} GB). Choose a plan with a larger disk."
				)

	@dashboard_whitelist()
	def change_plan(self, plan: str, ignore_card_setup=False, upgrade_disk: bool = False):
		plan_doc: ServerPlan = frappe.get_doc("Server Plan", plan)
		self.can_change_plan(ignore_card_setup, new_plan=plan_doc, upgrade_disk=upgrade_disk)
		if plan_doc.name != self.plan:
			# A disk-only upgrade on the same plan is not a plan change
			self._change_plan(plan_doc)
		self.run_press_job(
			"Resize Server",
			{"machine_type": plan_doc.instance_type, "upgrade_disk": upgrade_disk, "disk": plan_doc.disk},
		)

	def _change_plan(self, plan):
		self.ram = plan.memory
		self.save()
		self.reload()
		frappe.get_doc(
			{
				"doctype": "Plan Change",
				"document_type": self.doctype,
				"document_name": self.name,
				"from_plan": self.plan,
				"to_plan": plan.name,
			}
		).insert()

	@frappe.whitelist()
	def create_image(self):
		self.run_press_job("Create Server Snapshot")

	def run_press_job(self, job_name, arguments=None) -> PressJob:
		if arguments is None:
			arguments = {}
		return frappe.get_doc(
			{
				"doctype": "Press Job",
				"job_type": job_name,
				"server_type": self.doctype,
				"server": self.name,
				"virtual_machine": self.virtual_machine,
				"arguments": json.dumps(arguments, indent=2, sort_keys=True),
			}
		).insert(ignore_permissions=True)

	def get_certificate(self):
		certificate_name = frappe.db.get_value(
			"TLS Certificate", {"wildcard": True, "domain": self.domain}, "name"
		)

		if not certificate_name and self.is_self_hosted:
			certificate_name = frappe.db.get_value("TLS Certificate", {"domain": f"{self.name}"}, "name")

			if not certificate_name:
				self_hosted_server = frappe.db.get_value(
					"Self Hosted Server",
					{"server": self.name},
					["hostname", "domain"],
					as_dict=1,
				)

				certificate_name = frappe.db.get_value(
					"TLS Certificate",
					{"domain": f"{self_hosted_server.hostname}.{self_hosted_server.domain}"},
					"name",
				)

		return frappe.get_doc("TLS Certificate", certificate_name)

	def get_log_server(self):
		log_server = frappe.db.get_single_value("Press Settings", "log_server")
		if log_server:
			kibana_password = frappe.get_doc("Log Server", log_server).get_password("kibana_password")
		else:
			kibana_password = None
		return log_server, kibana_password

	def get_monitoring_password(self):
		return frappe.get_doc("Cluster", self.cluster).get_password("monitoring_password")

	@frappe.whitelist()
	def setup_nfs(self):
		"""Allow nfs setup on this server"""
		frappe.enqueue_doc(self.doctype, self.name, "_setup_nfs", queue="long", timeout=1200)

	def _setup_nfs(self):
		try:
			ansible = Ansible(
				playbook="nfs_server.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={"fail2ban_ignore_ips": fail2ban.ignore_ips()},
			)
			ansible.run()
		except Exception:
			log_error("Exception while setting up NFS", doc=self)

	@frappe.whitelist()
	def increase_swap(self, swap_size=4):
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"increase_swap_locked",
			queue="long",
			timeout=1200,
			**{"swap_size": swap_size},
		)

	def _increase_swap(self, swap_size=4, throw_on_failure: bool = False):
		"""Increase swap by size defined"""
		from press.api.server import calculate_swap

		existing_swap_size = calculate_swap(self.name).get("swap", 0)
		# We used to do 4 GB minimum swap files, to avoid conflict, name files accordingly
		swap_file_name = "swap" + str(int((existing_swap_size // 4) + 1))
		try:
			ansible = Ansible(
				playbook="increase_swap.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={
					"swap_size": swap_size,
					"swap_file": swap_file_name,
				},
			)
			play = ansible.run()
			if play.status != "Success" and throw_on_failure:
				raise Exception("Failed to increase swap")
			return play
		except Exception:
			if throw_on_failure:
				raise
			log_error("Increase swap exception", doc=self)
			return None

	def increase_swap_locked(self, swap_size=4, throw_on_failure: bool = False):
		with filelock(f"{self.name}-swap-update"):
			self._increase_swap(swap_size, throw_on_failure=throw_on_failure)

	@frappe.whitelist()
	def reset_swap(self, swap_size=1, now: bool = False):
		"""
		Replace existing swap files with new swap file of given size
		"""
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"reset_swap_locked",
			queue="long",
			timeout=1200,
			**{"swap_size": swap_size},
			now=now,
		)

	def reset_swap_locked(self, swap_size=1):
		with filelock(f"{self.name}-swap-update"):
			self._reset_swap(swap_size)

	def _reset_swap(self, swap_size=1):
		"""Reset swap by removing existing swap files and creating new swap"""
		# list of swap files to remove assuming minimum swap size of 1 GB to be safe. Wrong names are handled in playbook
		swap_files_to_remove = ["swap.default", "swap"]
		swap_files_to_remove += ["swap" + str(i) for i in range(1, 30)]
		try:
			ansible = Ansible(
				playbook="reset_swap.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={
					"swap_size": swap_size,
					"swap_file": "swap",
					"swap_files_to_remove": swap_files_to_remove,
				},
			)
			ansible.run()
		except Exception:
			log_error("Reset swap exception", doc=self)

	def add_glass_file(self):
		frappe.enqueue_doc(self.doctype, self.name, "_add_glass_file")

	def _add_glass_file(self):
		try:
			ansible = Ansible(
				playbook="glass_file.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			return ansible.run()
		except Exception:
			log_error("Add Glass File Exception", doc=self)
			return None

	def restore_glass_file(self):
		frappe.enqueue_doc(self.doctype, self.name, "_restore_glass_file", enqueue_after_commit=True)

	def _restore_glass_file(self):
		play = self._add_glass_file()
		if play and play.status == "Success":
			return
		send_raven_message(
			f"⚠️ Could not restore break-glass file on "
			f"[{self.name}]({frappe.utils.get_url_to_form(self.doctype, self.name)}) "
			f"after cleanup — server has no emergency disk buffer.",
			RAVEN_SERVER_ALERTS_CHANNEL,
		)

	@frappe.whitelist()
	def setup_mysqldump(self):
		frappe.enqueue_doc(self.doctype, self.name, "_setup_mysqldump")

	def _setup_mysqldump(self):
		try:
			ansible = Ansible(
				playbook="mysqldump.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			ansible.run()
		except Exception:
			log_error("MySQLdump Setup Exception", doc=self)

	def setup_iptables(self):
		frappe.enqueue_doc(self.doctype, self.name, "_setup_iptables")

	def _setup_iptables(self):
		try:
			ansible = Ansible(
				playbook="iptables.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			ansible.run()
		except Exception:
			log_error("Iptables Setup Exception", doc=self)

	@frappe.whitelist()
	def set_swappiness(self):
		frappe.enqueue_doc(self.doctype, self.name, "_set_swappiness")

	def _set_swappiness(self):
		try:
			ansible = Ansible(
				playbook="swappiness.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			ansible.run()
		except Exception:
			log_error("Swappiness Setup Exception", doc=self)

	def block_sctp(self):
		frappe.enqueue_doc(self.doctype, self.name, "_block_sctp")

	def _block_sctp(self):
		Ansible(
			playbook="block_sctp.yml",
			server=self,
			user=self._ssh_user(),
			port=self._ssh_port(),
		).run()

	@frappe.whitelist()
	def update_tls_certificate(self, throw_on_failure: bool = False):
		from press.press.doctype.tls_certificate.tls_certificate import (
			update_server_tls_certifcate,
		)

		filters = {"wildcard": True, "status": "Active", "domain": self.domain}

		if (
			hasattr(self, "is_self_hosted")
			and self.is_self_hosted
			and self.domain != self.self_hosted_server_domain
		):
			filters["domain"] = self.name
			del filters["wildcard"]

		certificate = frappe.get_last_doc("TLS Certificate", filters)

		update_server_tls_certifcate(self, certificate, throw_on_failure=throw_on_failure)

	@frappe.whitelist()
	@safe_for_readers
	def show_agent_version(self) -> str:
		return self.agent.get_version()["commit"]

	@frappe.whitelist()
	def show_agent_password(self) -> str:
		frappe.only_for("System Manager")
		return self.get_password("agent_password")

	@property
	def agent(self):
		return Agent(self.name, server_type=self.doctype)

	@frappe.whitelist()
	def fetch_security_updates(self):
		from press.press.doctype.security_update.security_update import SecurityUpdate

		frappe.enqueue(SecurityUpdate.fetch_security_updates, server_obj=self)

	@frappe.whitelist()
	def configure_ssh_logging(self):
		frappe.enqueue_doc(self.doctype, self.name, "_configure_ssh_logging", queue="long", timeout=1200)

	def _configure_ssh_logging(self):
		try:
			ansible = Ansible(
				playbook="configure_ssh_logging.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			ansible.run()
		except Exception:
			log_error("Set SSH Session Logging Exception", server=self.as_dict())

	@frappe.whitelist()
	def setup_auditd(self):
		frappe.enqueue_doc(self.doctype, self.name, "_setup_auditd", queue="long", timeout=1200)

	def _setup_auditd(self):
		try:
			ansible = Ansible(
				playbook="auditd.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			play = ansible.run()
			self.reload()
			if play.status == "Success":
				self.is_auditd_setup = True
				self.save()
		except Exception:
			log_error("Auditd Setup Exception", server=self.as_dict())

	def set_auditd_setup_from_base_playbook(self):
		"""The base setup playbooks (server/database/proxy/unified) bundle the auditd
		role; their self-hosted variants do not. Call after a successful base setup."""
		if not getattr(self, "is_self_hosted", False):
			self.is_auditd_setup = True

	@property
	def real_ram(self):
		"""Ram detected by OS after h/w reservation"""
		real_ram = 0.972 * self.ram - 218

		if hasattr(self, "is_unified_server") and self.is_unified_server:
			return real_ram / 2

		return real_ram

	@frappe.whitelist()
	@needs_staff_role("Press Infrastructure Manager")
	def reboot_with_serial_console(self):
		if self.provider != "AWS EC2":
			raise NotImplementedError
		check_console_access(self.doctype, self.name)
		console = frappe.new_doc("Serial Console Log")
		console.server_type = self.doctype
		console.server = self.name
		console.virtual_machine = self.virtual_machine
		console.action = "reboot"
		# Staff only read their logs, so the console writes the log for them.
		console.save(ignore_permissions=True)
		console.reload()
		console.run_sysrq()
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"restore_truncated_configs",
			wait_for_reboot=True,
			queue="long",
			timeout=1200,
		)

	@dashboard_whitelist()
	def reboot(self):
		if self.provider not in (
			"AWS EC2",
			"OCI",
			"DigitalOcean",
			"Hetzner",
			"Frappe Compute",
		):
			raise NotImplementedError
		virtual_machine = frappe.get_doc("Virtual Machine", self.virtual_machine)
		virtual_machine.reboot()
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"restore_truncated_configs",
			wait_for_reboot=True,
			queue="long",
			timeout=1200,
		)

	@dashboard_whitelist()
	def rename(self, title):
		self.title = title
		self.save()

	@frappe.whitelist()
	def setup_fail2ban(self):
		frappe.enqueue_doc(self.doctype, self.name, "_setup_fail2ban", queue="long", timeout=1200)

	def _setup_fail2ban(self):
		Ansible(
			playbook="fail2ban.yml",
			server=self,
			user=self._ssh_user(),
			port=self._ssh_port(),
			variables={"fail2ban_ignore_ips": fail2ban.ignore_ips()},
		).run()

	@frappe.whitelist()
	def remove_fail2ban(self):
		frappe.enqueue_doc(self.doctype, self.name, "_remove_fail2ban", queue="long", timeout=1200)

	def _remove_fail2ban(self):
		Ansible(
			playbook="fail2ban_remove.yml",
			server=self,
			user=self._ssh_user(),
			port=self._ssh_port(),
		).run()

	def validate_mounts(self):
		if not self.virtual_machine:
			return
		machine = frappe.get_doc("Virtual Machine", self.virtual_machine)
		if machine.data_disk_snapshot and not machine.data_disk_snapshot_attached:
			# The VMI's default data volume is about to be deleted and replaced by the
			# volume created from data_disk_snapshot. Don't seed mounts off the doomed
			# volume — sync_attached_volumes seeds them after the snapshot volume is
			# attached, once data_disk_snapshot_attached is set.
			return
		if machine.has_data_volume and len(machine.volumes) > 1 and not self.mounts:
			self.fetch_volumes_from_virtual_machine()
			self.set_default_mount_points()
			self.set_mount_properties()

	def fetch_volumes_from_virtual_machine(self):
		machine = frappe.get_doc("Virtual Machine", self.virtual_machine)
		for volume in machine.volumes:
			if volume.device == "/dev/sda1" or (self.provider == "Hetzner" and volume.device == "/dev/sda"):
				# Skip root volume. This is for AWS other providers may have different root volume
				continue
			self.append("mounts", {"volume_id": volume.volume_id})

	def set_default_mount_points(self):
		first = self.mounts[0]
		if self.doctype == "Server":
			first.mount_point = BENCH_DATA_MNT_POINT
			self.append(
				"mounts",
				{
					"mount_type": "Bind",
					"mount_point": "/home/frappe/benches",
					"source": f"{BENCH_DATA_MNT_POINT}/home/frappe/benches",
					"mount_point_owner": "frappe",
					"mount_point_group": "frappe",
				},
			)
			self.append(
				"mounts",
				{
					"mount_type": "Bind",
					"mount_point": "/var/lib/docker",
					"source": f"{BENCH_DATA_MNT_POINT}/var/lib/docker",
					"mount_point_owner": "root",
					"mount_point_group": "root",
				},
			)
		elif self.doctype == "Database Server":
			first.mount_point = MARIADB_DATA_MNT_POINT
			self.append(
				"mounts",
				{
					"mount_type": "Bind",
					"mount_point": "/var/lib/mysql",
					"source": f"{MARIADB_DATA_MNT_POINT}/var/lib/mysql",
					"mount_point_owner": "mysql",
					"mount_point_group": "mysql",
				},
			)
			self.append(
				"mounts",
				{
					"mount_type": "Bind",
					"mount_point": "/etc/mysql",
					"source": f"{MARIADB_DATA_MNT_POINT}/etc/mysql",
					"mount_point_owner": "mysql",
					"mount_point_group": "mysql",
				},
			)

	def set_mount_properties(self):
		for mount in self.mounts:
			self.set_properties_of_mount(mount)

	def set_properties_of_mount(self, mount):
		# set_defaults doesn't seem to work on children in a controller hook
		default_fields = find_all(frappe.get_meta("Server Mount").fields, lambda x: x.default)
		for field in default_fields:
			fieldname = field.fieldname
			if not mount.get(fieldname):
				mount.set(fieldname, field.default)

		mount_options = "defaults,nofail"  # Set default mount options
		if mount.mount_options:
			mount_options = f"{mount_options},{mount.mount_options}"

		mount.mount_options = mount_options
		if mount.mount_type == "Bind":
			mount.filesystem = "none"
			mount.mount_options = f"{mount.mount_options},bind"

		if mount.volume_id:
			# EBS volumes are named by their volume id
			# There's likely a better way to do this
			# https://docs.aws.amazon.com/ebs/latest/userguide/ebs-using-volumes.html
			stripped_id = mount.volume_id.replace("-", "")
			mount.source = self.get_device_from_volume_id(mount.volume_id)
			if not mount.mount_point:
				# If we don't know where to mount, mount it in /mnt/<volume_id>
				mount.mount_point = f"/mnt/{stripped_id}"

	def get_device_from_volume_id(self, volume_id):
		if self.provider == "Hetzner":
			return f"/dev/disk/by-id/scsi-0HC_Volume_{volume_id}"

		if self.provider == "Frappe Compute":
			virtual_machine = frappe.get_doc("Virtual Machine", self.virtual_machine)
			volume = find(virtual_machine.volumes, lambda i: i.volume_id == volume_id)
			return volume.device

		stripped_id = volume_id.replace("-", "")
		return f"/dev/disk/by-id/nvme-Amazon_Elastic_Block_Store_{stripped_id}"

	def get_mount_variables(self):
		return {
			"all_mounts_json": json.dumps([mount.as_dict() for mount in self.mounts], indent=4, default=str),
			"volume_mounts_json": json.dumps(
				self.get_volume_mounts(),
				indent=4,
				default=str,
			),
			"bind_mounts_json": json.dumps(
				[mount.as_dict() for mount in self.mounts if mount.mount_type == "Bind"],
				indent=4,
				default=str,
			),
		}

	def get_volume_mounts(self):
		return [mount.as_dict() for mount in self.mounts if mount.mount_type == "Volume"]

	def _create_arm_build(self, build: str) -> str | None:
		from press.press.doctype.deploy_candidate_build.deploy_candidate_build import (
			_create_arm_build as arm_build_util,
		)

		deploy_candidate = frappe.get_value("Deploy Candidate Build", build, "deploy_candidate")

		try:
			return arm_build_util(deploy_candidate)
		except frappe.ValidationError:
			frappe.log_error(
				"Failed to create ARM build",
				message=f"Failed to create arm build for build {build}",
			)
			return None

	def _process_bench(self, bench_info: BenchInfoType) -> ARMDockerImageType:
		candidate = bench_info["candidate"]
		build_id = bench_info["build"]

		arm_build = frappe.get_value("Deploy Candidate", candidate, "arm_build")

		if arm_build:
			return {
				"build": arm_build,
				"status": frappe.get_value("Deploy Candidate Build", arm_build, "status"),
				"bench": bench_info["name"],
			}

		new_arm_build = self._create_arm_build(build_id)
		return {
			"build": new_arm_build,
			"status": "Pending",
			"bench": bench_info["name"],
		}

	def _get_dependency_version(self, candidate: str, dependency: str) -> str:
		return frappe.get_value(
			"Deploy Candidate Dependency",
			{"parent": candidate, "dependency": dependency},
			"version",
		)

	@frappe.whitelist()
	def collect_arm_images(self) -> str:
		"""Collect arm build images of all active benches on VM"""
		# Need to disable all further deployments before collecting arm images.

		def _parse_semantic_version(version_str: str) -> semantic_version.Version:
			try:
				return semantic_version.Version(version_str)
			except ValueError:
				return semantic_version.Version(f"{version_str}.0")

		frappe.db.set_value("Server", self.name, "stop_deployments", 1)
		frappe.db.commit()

		benches = frappe.get_all(
			"Bench",
			{"server": self.name, "status": "Active"},
			["name", "build", "candidate"],
		)

		if not benches:
			frappe.throw(
				f"No active benches found on <a href='/app/server/{self.name}'>Server</a>"
			)  # nosemgrep

		for bench in benches:
			raw_bench_version = self._get_dependency_version(bench["candidate"], "BENCH_VERSION")
			raw_python_version = self._get_dependency_version(bench["candidate"], "PYTHON_VERSION")
			bench_version = _parse_semantic_version(raw_bench_version)
			python_version = _parse_semantic_version(raw_python_version)

			if python_version > semantic_version.Version(
				"3.8.0"
			) and bench_version < semantic_version.Version("5.25.1"):
				frappe.db.set_value(
					"Deploy Candidate Dependency",
					{"parent": bench["candidate"], "dependency": "BENCH_VERSION"},
					"version",
					"5.25.1",
				)

		frappe.db.commit()

		arm_build_record: ARMBuildRecord = frappe.new_doc("ARM Build Record", server=self.name)

		for bench_info in benches:
			arm_build_record.append("arm_images", self._process_bench(bench_info))

		arm_build_record.save()
		return f"<a href=/app/arm-build-record/{arm_build_record.name}> ARM Build Record"

	@frappe.whitelist()
	def install_nat_iptables(self):
		if self.ip:
			frappe.throw(
				"NAT iptables can only be installed on servers without a public IP. This server has a public IP, so it isn't needed."
			)

		if not getattr(self, "nat_server", None):
			frappe.throw("Please set a NAT server on this server before installing NAT iptables.")

		frappe.enqueue_doc(self.doctype, self.name, "_install_nat_iptables")

	def _install_nat_iptables(self):
		vm: VirtualMachine = frappe.get_doc("Virtual Machine", self.virtual_machine)
		cluster: Cluster = frappe.get_doc("Cluster", vm.cluster)

		try:
			ansible = Ansible(
				playbook="nat_iptables.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={
					"nat_gateway_ip": self.get_nat_gateway_ip(),
					"cloud_provider": vm.cloud_provider,
					"network_gateway": (
						str(ip_network(cluster.cidr_block).network_address + 1)
						if vm.cloud_provider == "Hetzner" and cluster.cidr_block
						else ""
					),
				},
			)
			return ansible.run()
		except Exception:
			log_error("NAT Iptables Setup Exception", server=self.as_dict())
			return None

	@frappe.whitelist()
	def remove_nat_iptables(self):
		frappe.enqueue_doc(self.doctype, self.name, "_remove_nat_iptables")

	def _remove_nat_iptables(self):
		try:
			ansible = Ansible(
				playbook="remove_nat_iptables.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			ansible.run()
		except Exception:
			log_error("NAT Iptables Removal Exception", server=self.as_dict())

	@frappe.whitelist()
	def start_active_benches(self):
		benches = frappe.get_all("Bench", {"server": self.name, "status": "Active"}, pluck="name")
		frappe.enqueue_doc(
			self.doctype, self.name, "_start_active_benches", benches=benches, queue="long", timeout=3600
		)

	def _start_active_benches(self, benches: list[str]):
		try:
			ansible = Ansible(
				playbook="start_benches.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={"benches": " ".join(benches)},
			)
			ansible.run()
		except Exception:
			log_error("Start Benches Exception", server=self.as_dict())

	def _stop_active_benches(self):
		try:
			ansible = Ansible(
				playbook="stop_benches.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			ansible.run()
		except Exception:
			log_error("Start Benches Exception", server=self.as_dict())

	@frappe.whitelist()
	def mount_volumes(
		self,
		now: bool | None,
		stop_docker_before_mount: bool | None = None,
		stop_mariadb_before_mount: bool | None = None,
		start_docker_after_mount: bool | None = None,
		start_mariadb_after_mount: bool | None = None,
		cleanup_db_replication_files: bool | None = None,
		rotate_additional_volume_metadata: bool | None = None,
	):
		if not cleanup_db_replication_files:
			cleanup_db_replication_files = False

		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"_mount_volumes",
			queue="long",
			timeout=7200,
			at_front=True,
			now=now or False,
			stop_docker_before_mount=stop_docker_before_mount or False,
			stop_mariadb_before_mount=stop_mariadb_before_mount or False,
			start_docker_after_mount=start_docker_after_mount or False,
			start_mariadb_after_mount=start_mariadb_after_mount or False,
			cleanup_db_replication_files=cleanup_db_replication_files,
			rotate_additional_volume_metadata=rotate_additional_volume_metadata or False,
		)

	def _mount_volumes(
		self,
		stop_docker_before_mount: bool = False,
		stop_mariadb_before_mount: bool = False,
		start_docker_after_mount: bool = False,
		start_mariadb_after_mount: bool = False,
		cleanup_db_replication_files: bool = False,
		rotate_additional_volume_metadata: bool = False,
	):
		try:
			variables = {
				"stop_docker_before_mount": self.doctype == "Server" and stop_docker_before_mount,
				"stop_mariadb_before_mount": self.doctype == "Database Server" and stop_mariadb_before_mount,
				"start_docker_after_mount": self.doctype == "Server" and start_docker_after_mount,
				"start_mariadb_after_mount": self.doctype == "Database Server" and start_mariadb_after_mount,
				# If other services are stopped, we can skip filebeat restart
				"stop_filebeat_before_mount": stop_docker_before_mount or stop_mariadb_before_mount,
				"start_filebeat_after_mount": stop_docker_before_mount or stop_mariadb_before_mount,
				"cleanup_db_replication_files": cleanup_db_replication_files,
				"rotate_additional_volume_metadata": rotate_additional_volume_metadata,
				"hetzner_cloud": self.provider == "Hetzner",
				**self.get_mount_variables(),
			}
			if self.provider != "Generic" and (
				self.doctype == "Database Server" or getattr(self, "has_unified_volume", False)
			):
				variables["mariadb_bind_address"] = frappe.get_value(
					"Virtual Machine", self.virtual_machine, "private_ip_address"
				)

			ansible = Ansible(
				playbook="mount.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables=variables,
			)
			play = ansible.run()
			self.reload()
			if self._set_mount_status(play):
				self.save()
		except Exception:
			log_error("Server Mount Exception", server=self.as_dict())

	def _set_mount_status(self, play):  # noqa: C901
		tasks = frappe.get_all(
			"Ansible Task",
			["result", "task"],
			{
				"play": play.name,
				"status": ("in", ("Success", "Failure")),
				"task": (
					"in",
					("Mount Volumes", "Mount Bind Mounts", "Show Block Device UUIDs"),
				),
			},
		)
		mounts_changed = False
		for task in tasks:
			result = json.loads(task.result)
			for row in result.get("results", []):
				mount = find(self.mounts, lambda x: x.name == row.get("item", {}).get("name"))
				if not mount:
					mount = find(
						self.mounts,
						lambda x: x.name == row.get("item", {}).get("original_item", {}).get("name"),
					)
				if not mount:
					mount = find(
						self.mounts,
						lambda x: x.name == row.get("item", {}).get("item", {}).get("name"),
					)
				if not mount:
					mount = find(
						self.mounts,
						lambda x: (
							x.name == row.get("item", {}).get("item", {}).get("original_item", {}).get("name")
						),
					)
				if not mount:
					continue
				if task.task == "Show Block Device UUIDs":
					mount.uuid = row.get("stdout", "").strip()
					mounts_changed = True
				else:
					mount_status = {True: "Failure", False: "Success"}[row.get("failed", False)]
					if mount.status != mount_status:
						mount.status = mount_status
						mounts_changed = True
		return mounts_changed

	def wait_for_cloud_init(self):
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"_wait_for_cloud_init",
			queue="short",
		)

	def _wait_for_cloud_init(self):
		try:
			ansible = Ansible(
				playbook="wait_for_cloud_init.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			ansible.run()
		except Exception:
			log_error("Cloud Init Wait Exception", server=self.as_dict())

	def free_space(self, mountpoint: str) -> int:
		from press.api.server import prometheus_query

		response = prometheus_query(
			f"""node_filesystem_avail_bytes{{instance="{self.name}", job="node", mountpoint="{mountpoint}"}}""",
			lambda x: x["mountpoint"],
			"Asia/Kolkata",
			60,
			60,
		)["datasets"]
		value = _latest_prometheus_bytes(response)
		if value is not None:
			return value
		return 50 * 1024 * 1024 * 1024  # Assume 50GB free space

	def is_disk_full(self, mountpoint: str) -> bool:
		return self.free_space(mountpoint) == 0

	def space_available_in_6_hours(self, mountpoint: str) -> int:
		from press.api.server import prometheus_query

		response = prometheus_query(
			f"""predict_linear(
node_filesystem_avail_bytes{{instance="{self.name}", mountpoint="{mountpoint}"}}[3h], 6*3600
            )""",
			lambda x: x["mountpoint"],
			"Asia/Kolkata",
			120,
			120,
		)["datasets"]
		value = _latest_prometheus_bytes(response)
		if value is None:
			return -20 * 1024 * 1024 * 1024
		return value

	def disk_capacity(self, mountpoint: str) -> int:
		from press.api.server import prometheus_query

		response = prometheus_query(
			f"""node_filesystem_size_bytes{{instance="{self.name}", job="node", mountpoint="{mountpoint}"}}""",
			lambda x: x["mountpoint"],
			"Asia/Kolkata",
			120,
			120,
		)["datasets"]
		value = _latest_prometheus_bytes(response)
		if value is not None:
			return value
		return frappe.db.get_value("Virtual Machine", self.virtual_machine, "disk_size") * 1024 * 1024 * 1024

	def size_to_increase_by_for_20_percent_available(self, mountpoint: str):  # min 50 GB, max 250 GB
		projected_usage = self.disk_capacity(mountpoint) - self.space_available_in_6_hours(mountpoint) * 5
		projected_growth_gb = abs(projected_usage) / (4 * 1024 * 1024 * 1024)

		if mountpoint == "/" and self.guess_data_disk_mountpoint() != "/":
			# Ingore limits set in case of mountpoint being /
			return int(projected_growth_gb)

		return int(
			max(
				self.auto_add_storage_min,
				min(projected_growth_gb, self.auto_add_storage_max),
			)
		)

	def recommend_disk_increase(self, mountpoint: str):
		"""
		Send disk expansion email to users with disabled auto addon storage at 80% capacity
		Calculate the disk usage over a 30 hour period and take 25 percent of that
		"""
		server: Server | DatabaseServer = frappe.get_doc(self.doctype, self.name)  # type: ignore
		if server.auto_increase_storage:
			return

		disk_capacity = self.disk_capacity(mountpoint)
		current_disk_usage = disk_capacity - self.free_space(mountpoint)
		recommended_increase = (
			abs(self.disk_capacity(mountpoint) - self.space_available_in_6_hours(mountpoint) * 5)
			/ 4
			/ 1024
			/ 1024
			/ 1024
		)

		current_disk_usage_flt = round(current_disk_usage / 1024 / 1024 / 1024, 2)
		disk_capacity_flt = round(disk_capacity / 1024 / 1024 / 1024, 2)

		frappe.sendmail(
			recipients=get_communication_info("Email", "Incident", self.doctype, self.name),
			subject=f"Important: Server {server.name} has used 80% of the available space",
			template="disabled_auto_disk_expansion",
			args={
				"server": server.name,
				"current_disk_usage": f"{current_disk_usage_flt} Gib",
				"available_disk_space": f"{disk_capacity_flt} GiB",
				"used_storage_percentage": "80%",
				"increase_by": f"{recommended_increase} GiB",
				"actions": disk_space_actions(server),
			},
		)

	def can_auto_increase_storage(self, mountpoint: str | None) -> bool:
		"""Whether a disk alert on this mountpoint should resize it without asking the team"""
		if self.is_docker_volume(mountpoint):
			return True
		if self.provider not in DISK_RESIZE_PROVIDERS:
			return False
		return bool(self.auto_increase_storage or (self.has_data_volume and mountpoint == "/"))

	def is_docker_volume(self, mountpoint: str | None) -> bool:
		return bool(getattr(self, "has_docker_volume", False)) and mountpoint == DOCKER_DATA_MNT_POINT

	def calculated_increase_disk_size(
		self,
		mountpoint: str,
		additional: int = 0,
	) -> bool:
		"""
		Calculate required disk increase for servers and handle notifications accordingly.
		Returns True if the disk was increased, False if it was left as is.
				- For servers with `auto_increase_storage` enabled, on a provider Press can resize:
					- Compute the required storage increase.
					- Automatically apply the increase.
					- Send an email notification about the auto-added storage.
				- For servers with `auto_increase_storage` disabled:
					- If disk usage exceeds 90%, send a warning email.
					- We have also sent them emails at 80% if they haven't enabled auto add on yet then send here again.
					- Notify the user to manually increase disk space.
		"""

		buffer = self.size_to_increase_by_for_20_percent_available(mountpoint)
		server: Server | DatabaseServer = frappe.get_doc(self.doctype, self.name)
		disk_capacity = self.disk_capacity(mountpoint)

		current_disk_usage = round((disk_capacity - self.free_space(mountpoint)) / 1024 / 1024 / 1024, 2)

		if not server.can_auto_increase_storage(mountpoint):
			insert_addon_storage_log(
				adding_storage=additional + buffer,
				available_disk_space=round((self.disk_capacity(mountpoint) / 1024 / 1024 / 1024), 2),
				current_disk_usage=current_disk_usage
				or round(
					(self.disk_capacity(mountpoint) - self.free_space(mountpoint)) / 1024 / 1024 / 1024,
					2,
				),
				mountpoint=mountpoint or self.guess_data_disk_mountpoint(),
				is_auto_triggered=True,
				is_warning=True,
				database_server=server.name if server.name[0] == "m" else None,
				server=server.name if server.name[0] == "f" else None,
			)

			return False

		self.increase_disk_size_for_server(
			self.name,
			buffer + additional,
			mountpoint,
			is_auto_triggered=True,
			current_disk_usage=current_disk_usage,
		)
		return True

	def prune_docker_system(self):
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"_prune_docker_system",
			queue="long",
			timeout=8000,
		)

	def _prune_docker_system(self, throw_on_failure: bool = False):
		try:
			ansible = Ansible(
				playbook="docker_system_prune.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			play = ansible.run()
			if play.status != "Success" and throw_on_failure:
				frappe.throw("Failed to prune docker system")  # nosemgrep
			return play
		except Exception:
			log_error("Prune Docker System Exception", doc=self)
			if throw_on_failure:
				frappe.throw("Failed to prune docker system")  # nosemgrep
			return None

	def get_nat_gateway_ip(self):
		if hasattr(self, "nat_server") and self.nat_server:
			nat_private_ips = frappe.db.get_value(
				"NAT Server",
				self.nat_server,
				("private_ip", "secondary_private_ip"),
				as_dict=True,
			)
			return nat_private_ips.secondary_private_ip or nat_private_ips.private_ip
		return None

	@frappe.whitelist()
	def set_docker_mtu(self):
		frappe.enqueue_doc(self.doctype, self.name, "_set_docker_mtu", queue="long", timeout=1200)

	def _set_docker_mtu(self, throw_on_failure: bool = False):
		ansible = Ansible(
			playbook="docker_mtu.yml",
			server=self,
			user=self._ssh_user(),
			port=self._ssh_port(),
		)
		play = ansible.run()
		if play.status != "Success" and throw_on_failure:
			frappe.throw("Failed to set docker MTU")  # nosemgrep
		return play

	@frappe.whitelist()
	def reload_nginx(self):
		agent = Agent(self.name, server_type=self.doctype)
		agent.reload_nginx()

	def _ssh_user(self):
		if not hasattr(self, "ssh_user"):
			return "root"
		return self.ssh_user or "root"

	def _ssh_port(self):
		if not hasattr(self, "ssh_port"):
			return 22
		return self.ssh_port or 22

	@dashboard_whitelist()
	def get_ssh_command(self):
		"""SSH command that hops through the press server and the cluster's proxy."""
		if not is_desk_user():
			frappe.throw("Only system users can get the SSH command", frappe.PermissionError)

		port = "" if self._ssh_port() == 22 else f" -p {self._ssh_port()}"
		command = f"ssh{self._jump_through_proxy()} {self._ssh_user()}@{self.name}{port}"
		return f"ssh frappe@{frappe.db.get_single_value('Press Settings', 'domain')} -t '{command}'"

	def _jump_through_proxy(self):
		"""Servers are reachable only through their proxy server."""
		proxy = self.get("proxy_server") or frappe.db.get_value(
			"Proxy Server", {"status": "Active", "cluster": self.cluster}, "name"
		)
		if not proxy or proxy == self.name:
			return ""
		return f" -J root@{proxy}"

	def get_primary_frappe_public_key(self):
		if primary_public_key := frappe.db.get_value(self.doctype, self.primary, "frappe_public_key"):
			return primary_public_key

		primary = frappe.get_doc(self.doctype, self.primary)
		ansible = Ansible(
			playbook="fetch_frappe_public_key.yml",
			server=primary,
			user=primary._ssh_user(),
			port=primary._ssh_port(),
		)
		play = ansible.run()
		if play.status == "Success":
			return frappe.db.get_value(self.doctype, self.primary, "frappe_public_key")
		frappe.throw(f"Failed to fetch {primary.name}'s Frappe public key")  # nosemgrep
		return None

	def copy_files(self, source, destination, extra_options=None):
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"_copy_files",
			source=source,
			destination=destination,
			extra_options=extra_options,
			queue="long",
			timeout=7200,
		)

	def _copy_files(self, source, destination, extra_options=None):
		try:
			ansible = Ansible(
				playbook="copy.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={
					"source": source,
					"destination": destination,
					"extra_options": extra_options,
				},
			)
			ansible.run()
		except Exception:
			log_error("Sever File Copy Exception", server=self.as_dict())

	@frappe.whitelist()
	def setup_logrotate(self):
		"""Setup monitor json & mariadb logrotate"""
		frappe.enqueue_doc(self.doctype, self.name, "_setup_logrotate", queue="long", timeout=1200)

	@frappe.whitelist()
	def install_cadvisor(self):
		frappe.enqueue_doc(self.doctype, self.name, "_install_cadvisor")

	def _install_cadvisor(self):
		try:
			ansible = Ansible(
				playbook="install_cadvisor.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			ansible.run()
		except Exception:
			log_error("Cadvisor Install Exception", server=self.as_dict())

	def set_additional_unified_config(self):
		"""Set both `Server` and `Database Server` additional config for Unified Servers"""
		# Common config for both Server and Database Server
		self.set_swappiness()
		self.block_sctp()
		self.add_glass_file()
		self.install_filebeat()

		# Server specific config
		self.setup_mysqldump()
		self.install_earlyoom()
		self.install_wazuh_agent_if_configured()
		self.setup_ncdu()
		self.setup_iptables()
		self.install_cadvisor()
		self.setup_logrotate()  # Logrotate monitor json

		# Database Server specific config
		database_server: DatabaseServer = frappe.get_doc("Database Server", self.database_server)
		default_variables = frappe.get_all("MariaDB Variable", {"set_on_new_servers": 1}, pluck="name")
		for var_name in default_variables:
			var: MariaDBVariable = frappe.get_doc("MariaDB Variable", var_name)
			var.set_on_server(database_server)

		database_server.adjust_memory_config()
		database_server.provide_frappe_user_du_and_find_permission()
		database_server.provide_frappe_user_mariadb_table_usage_permission()
		database_server.setup_logrotate()  # Logrotate mariadb logs
		database_server.setup_user_lingering()

		self.validate_mounts()
		self.save(ignore_permissions=True)

	@frappe.whitelist()
	def set_additional_config(self):  # noqa: C901
		"""
		Corresponds to Set additional config step in Create Server Press Job
		"""

		if hasattr(self, "is_unified_server") and self.is_unified_server:
			self.set_additional_unified_config()
			return

		if self.doctype == "Database Server":
			default_variables = frappe.get_all("MariaDB Variable", {"set_on_new_servers": 1}, pluck="name")
			for var_name in default_variables:
				var: MariaDBVariable = frappe.get_doc("MariaDB Variable", var_name)
				var.set_on_server(self)
			if self.has_data_volume:
				self.add_or_update_mariadb_variable("tmpdir", "value_str", "/opt/volumes/mariadb/tmp")

		self.set_swappiness()
		self.block_sctp()
		self.add_glass_file()
		self.install_filebeat()
		self.install_wazuh_agent_if_configured()
		self.setup_logrotate()

		if self.doctype == "Server":
			self.install_nfs_common()
			self.setup_mysqldump()
			self.install_earlyoom()
			self.setup_ncdu()
			self.setup_iptables()

			if self.has_data_volume:
				self.setup_archived_folder()

			self.install_cadvisor()

			if self.is_secondary:
				frappe.db.set_value(
					"Server", {"secondary_server": self.name}, "status", self.status
				)  # Update the status of the primary server
				frappe.db.commit()

		if self.doctype == "Database Server":
			self.adjust_memory_config()
			self.provide_frappe_user_du_and_find_permission()
			self.provide_frappe_user_mariadb_table_usage_permission()
			self.setup_user_lingering()

			if self.has_data_volume:
				self.setup_binlog_indexes_folder()

		if self.doctype == "Proxy Server":
			self.setup_wildcard_hosts()

		self.validate_mounts()
		self.save(ignore_permissions=True)

	def get_wildcard_domains(self):
		wildcard_domains = []
		for domain in self.domains:
			if domain.domain == self.domain and self.doctype == "Proxy Server":
				# self.domain certs are symlinks
				continue
			certificate_name = frappe.db.get_value(
				"TLS Certificate", {"wildcard": True, "domain": domain.domain}, "name"
			)
			certificate = frappe.get_doc("TLS Certificate", certificate_name)
			wildcard_domains.append(
				{
					"domain": domain.domain,
					"certificate": {
						"privkey.pem": certificate.get_private_key(),
						"fullchain.pem": certificate.full_chain,
						"chain.pem": certificate.intermediate_chain,
					},
					"code_server": domain.code_server,
				}
			)
		return wildcard_domains

	@frappe.whitelist()
	def setup_wildcard_hosts(self):
		agent = Agent(self.name, server_type=self.doctype)
		wildcards = self.get_wildcard_domains()
		return agent.setup_wildcard_hosts(wildcards)

	@property
	def bastion_host(self):
		if self.bastion_server:
			return frappe.get_cached_value(
				"Bastion Server",
				self.bastion_server,
				["ssh_user", "ssh_port", "ip"],
				as_dict=True,
			)

		# if bastion server is not found and server doesnt have public ip, use proxy server as bastion/jump server
		if not self.ip and self.private_ip:
			return frappe.db.get_value(
				"Proxy Server",
				{"status": "Active", "cluster": self.cluster},
				["ssh_user", "ssh_port", "name as ip"],
				as_dict=True,
			)

		return None

	@frappe.whitelist()
	def get_static_ip(self):
		if self.provider == "AWS EC2":
			frappe.enqueue_doc(
				self.doctype,
				self.name,
				"get_aws_static_ip",
				timeout=1200,
				deduplicate=True,
				job_id=f"get_static_ip||{self.doctype}||{self.name}",
			)
			return "Queued the static IP job. The IP shows here once it finishes. Check Ansible Plays if not."
		if self.provider == "OCI":
			return self.get_oci_static_ip()

		frappe.throw(f"Not implemented for {self.provider} provider")
		return None

	def get_aws_static_ip(self):
		try:
			self._get_aws_static_ip()
		except Exception as e:
			# Queued job: a comment on the form is where staff see the failure
			self.add_comment(text=f"Get Static IP failed: {e}")
			frappe.db.commit()
			raise

	def _get_aws_static_ip(self):
		cluster_doc = frappe.get_doc("Cluster", self.cluster)
		region_name = cluster_doc.region
		aws_access_key_id = cluster_doc.aws_access_key_id
		aws_secret_access_key = get_decrypted_password(
			"Cluster", self.cluster, fieldname="aws_secret_access_key"
		)

		vm_doc = frappe.get_doc("Virtual Machine", self.virtual_machine)
		instance_id = vm_doc.instance_id

		# Initialize EC2 client
		ec2_client = boto3.client(
			"ec2",
			aws_access_key_id=aws_access_key_id,
			aws_secret_access_key=aws_secret_access_key,
			region_name=region_name,
		)

		allocation_id, association_id = self._attach_elastic_ip(ec2_client, instance_id)

		# Before the sync saves the IP, so Ansible still connects over the private IP
		if getattr(self, "nat_server", None):
			self._remove_nat_route_for_static_ip(ec2_client, allocation_id, association_id)

		# Trigger VM sync
		vm_doc.sync()

	def _attach_elastic_ip(self, ec2_client, instance_id: str) -> tuple[str, str]:
		"""Reuse an Elastic IP that a failed earlier run left attached, else allocate one."""
		addresses = ec2_client.describe_addresses(Filters=[{"Name": "instance-id", "Values": [instance_id]}])
		if addresses["Addresses"]:
			address = addresses["Addresses"][0]
			return address["AllocationId"], address["AssociationId"]

		allocation_id = ec2_client.allocate_address(Domain="vpc")["AllocationId"]
		association = ec2_client.associate_address(InstanceId=instance_id, AllocationId=allocation_id)
		return allocation_id, association["AssociationId"]

	def _remove_nat_route_for_static_ip(self, ec2_client, allocation_id: str, association_id: str):
		"""Send replies out through the new static IP, not the NAT server."""
		play = Ansible(
			playbook="remove_nat_iptables.yml",
			server=self,
			user=self._ssh_user(),
			port=self._ssh_port(),
		).run()
		if play.status != "Success":
			self._restore_nat_route_and_release_static_ip(ec2_client, allocation_id, association_id, play)

		for doctype in ("Server", "Database Server"):
			frappe.db.set_value(doctype, {"virtual_machine": self.virtual_machine}, "nat_server", None)

	def _restore_nat_route_and_release_static_ip(
		self, ec2_client, allocation_id: str, association_id: str, failed_play
	):
		"""Release the static IP only once the NAT route is surely back, so the server keeps egress."""
		restore_play = self._install_nat_iptables()
		if not restore_play or restore_play.status != "Success":
			frappe.throw(
				f"Could not remove the NAT route (Ansible Play {failed_play.name}) or restore it. "
				"Kept the static IP attached so the server keeps outbound traffic."
			)

		ec2_client.disassociate_address(AssociationId=association_id)
		ec2_client.release_address(AllocationId=allocation_id)
		frappe.throw(
			f"Could not remove the NAT route (Ansible Play {failed_play.name}). "
			"Restored the NAT route and released the static IP."
		)

	@frappe.whitelist()
	def add_hetzner_public_ip(self, primary_ip=None):
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"_add_hetzner_public_ip",
			queue="long",
			timeout=3600,
			primary_ip=primary_ip,
		)

	def _add_hetzner_public_ip(self, primary_ip=None):
		vm_doc: VirtualMachine = frappe.get_doc("Virtual Machine", self.virtual_machine)
		vm_doc.associate_hetzner_public_ip(primary_ip)

		try:
			ansible = Ansible(
				playbook="hetzner_public_ip.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={
					"cloud_provider": vm_doc.cloud_provider,
				},
			)
			play = ansible.run()
			self.reload()

			if play.status == "Success":
				self.nat_server = None
				self.save()
			else:
				log_error(
					"Hetzner Public IP Ansible Playbook Failed",
					server=self.as_dict(),
				)
				frappe.throw("Failed to add Hetzner public IP. Please check the logs.")

		except Exception:
			log_error(
				"Hetzner Public IP Exception",
				server=self.as_dict(),
			)
			raise

	def get_oci_static_ip(self):
		import oci

		vm_doc = frappe.get_doc("Virtual Machine", self.virtual_machine)
		cluster_doc: Cluster = frappe.get_doc("Cluster", self.cluster)
		config = cluster_doc.get_oci_config()

		compute_client = oci.core.ComputeClient(config)
		network_client = oci.core.VirtualNetworkClient(config)

		# 1. Get VNIC ID (Compute instances can have multiple, we'll take the primary)
		vnic_attachments = compute_client.list_vnic_attachments(
			compartment_id=cluster_doc.oci_tenancy, instance_id=vm_doc.instance_id
		).data

		if not vnic_attachments:
			frappe.throw("No VNIC found for this OCI instance.")  # nosemgrep

		vnic_id = vnic_attachments[0].vnic_id

		# 2. Find the Primary Private IP ID (Public IPs are linked to Private IPs in OCI)
		private_ips = network_client.list_private_ips(vnic_id=vnic_id).data
		primary_private_ip = next((ip for ip in private_ips if ip.is_primary), None)

		if not primary_private_ip:
			frappe.throw("Primary Private IP not found.")  # nosemgrep

		# 3. Check for existing Public IP and remove it if it exists
		from oci.exceptions import ServiceError

		try:
			existing_public_ip = network_client.get_public_ip_by_private_ip_id(
				get_public_ip_by_private_ip_id_details=oci.core.models.GetPublicIpByPrivateIpIdDetails(
					private_ip_id=primary_private_ip.id
				)
			).data
		except ServiceError as e:
			if e.status == 404:
				existing_public_ip = None
			else:
				raise

		if existing_public_ip:
			# If it's ephemeral, we can just delete/detach it
			network_client.delete_public_ip(existing_public_ip.id)

		# 4. Create (Allocate) a Reserved Public IP
		reserved_ip_details = oci.core.models.CreatePublicIpDetails(
			compartment_id=cluster_doc.oci_tenancy,
			lifetime="RESERVED",
			private_ip_id=primary_private_ip.id,  # This assigns it immediately
		)

		reserved_ip_response = network_client.create_public_ip(reserved_ip_details).data

		# 5. Update VNIC route table to the default one (if its a private VM) - this call is idempotent
		cluster_doc.attach_route_table_to_instance_vnic_oci(vm_doc, cluster_doc.route_table_id)

		vm_doc.sync()
		return f"Static IP {reserved_ip_response.ip_address} allotted to the VM (OCID: {reserved_ip_response.id})"

	@frappe.whitelist()
	def migrate_to_cgroup_v2(self):
		frappe.enqueue_doc(self.doctype, self.name, "_migrate_to_cgroup_v2")

	def _migrate_to_cgroup_v2(self):
		try:
			ansible = Ansible(
				playbook="migrate_to_cgroup_v2.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			ansible.run()
		except Exception:
			log_error("Cgroup v2 Migration Exception", server=self.as_dict())

	def _create_static_ip_log(self):
		if not self.team or not frappe.db.get_value(
			"Static IP Plan", {"provider": self.provider, "enabled": 1}, cache=True
		):
			return

		if frappe.db.get_value("Team", self.team, "free_account"):
			return

		if (previous := self.get_doc_before_save()) and self.has_value_changed("is_static_ip"):
			if self.is_static_ip:
				create_static_ip_log(self.name, self.doctype, self.ip)
			else:
				create_static_ip_log(self.name, self.doctype, previous.ip, "Detached")


class Server(BaseServer):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from press.press.doctype.auto_scale_trigger.auto_scale_trigger import AutoScaleTrigger
		from press.press.doctype.communication_info.communication_info import CommunicationInfo
		from press.press.doctype.resource_tag.resource_tag import ResourceTag
		from press.press.doctype.server_mount.server_mount import ServerMount

		agent_password: DF.Password | None
		auto_add_storage_max: DF.Int
		auto_add_storage_min: DF.Int
		auto_increase_storage: DF.Check
		auto_scale_trigger: DF.Table[AutoScaleTrigger]
		bastion_server: DF.Link | None
		benches_on_shared_volume: DF.Check
		cluster: DF.Link | None
		communication_infos: DF.Table[CommunicationInfo]
		database_server: DF.Link | None
		db_healthcheck_token: DF.Password | None
		disable_agent_job_auto_retry: DF.Check
		disable_agent_update: DF.Check
		domain: DF.Link | None
		enable_logical_replication_during_site_update: DF.Check
		enable_malware_scan: DF.Check
		enable_on_prem_failover_support: DF.Check
		exclude_for_scheduling: DF.Check
		frappe_public_key: DF.Code | None
		frappe_user_password: DF.Password | None
		halt_agent_jobs: DF.Check
		has_data_volume: DF.Check
		has_docker_volume: DF.Check
		hostname: DF.Data
		hostname_abbreviation: DF.Data | None
		ignore_incidents_till: DF.Datetime | None
		ip: DF.Data | None
		ipv6: DF.Data | None
		is_auditd_setup: DF.Check
		is_for_recovery: DF.Check
		is_managed_database: DF.Check
		is_monitoring_disabled: DF.Check
		is_primary: DF.Check
		is_provisioning_press_job_completed: DF.Check
		is_pyspy_setup: DF.Check
		is_replication_setup: DF.Check
		is_secondary: DF.Check
		is_self_hosted: DF.Check
		is_build_only: DF.Check
		build_agent_endpoint: DF.Data | None
		build_agent_port: DF.Int | None
		build_agent_bind_address: DF.Data | None
		build_ssh_host_public_key: DF.Data | None
		build_agent_repository_url: DF.Data | None
		build_agent_repository_ref: DF.Data | None
		build_cpu_quota_percent: DF.Int | None
		build_docker_host: DF.Data | None
		build_docker_root: DF.Data | None
		build_docker_service: DF.Data | None
		build_io_weight: DF.Int | None
		build_memory_limit_mb: DF.Int | None
		build_storage_limit_gib: DF.Int | None
		build_storage_mount: DF.Data | None
		is_server_prepared: DF.Check
		is_server_renamed: DF.Check
		is_server_setup: DF.Check
		is_standalone: DF.Check
		is_standalone_setup: DF.Check
		is_static_ip: DF.Check
		is_unified_server: DF.Check
		is_upstream_setup: DF.Check
		is_wazuh_agent_installed: DF.Check
		wazuh_agent_status: DF.Data | None
		wazuh_install_last_attempt: DF.Datetime | None
		keep_files_on_server_in_offsite_backup: DF.Check
		managed_database_service: DF.Link | None
		mounts: DF.Table[ServerMount]
		nat_server: DF.Link | None
		new_worker_allocation: DF.Check
		plan: DF.Link | None
		platform: DF.Literal["x86_64", "arm64"]
		primary: DF.Link | None
		private_ip: DF.Data | None
		private_mac_address: DF.Data | None
		private_vlan_id: DF.Data | None
		provider: DF.Literal[
			"Generic", "Scaleway", "AWS EC2", "OCI", "Hetzner", "Vodacom", "DigitalOcean", "Frappe Compute"
		]
		proxy_server: DF.Link | None
		public: DF.Check
		ram: DF.Float
		root_public_key: DF.Code | None
		scaled_up: DF.Check
		secondary_server: DF.Link | None
		self_hosted_mariadb_root_password: DF.Password | None
		self_hosted_mariadb_server: DF.Data | None
		self_hosted_server_domain: DF.Data | None
		set_bench_memory_limits: DF.Check
		site_warranty_change_cooldown: DF.Int
		skip_scheduled_backups: DF.Check
		ssh_port: DF.Int
		ssh_user: DF.Data | None
		staging: DF.Check
		status: DF.Literal["Pending", "Installing", "Active", "Broken", "Archived"]
		stop_deployments: DF.Check
		stop_incident_actions: DF.Check
		stream_backups: DF.Check
		supported_site_quota: DF.Int
		tags: DF.Table[ResourceTag]
		team: DF.Link | None
		title: DF.Data | None
		tls_certificate_renewal_failed: DF.Check
		use_agent_job_callbacks: DF.Check
		use_for_build: DF.Check
		use_for_new_benches: DF.Check
		use_for_new_sites: DF.Check
		skip_standby_site_creation: DF.Check
		virtual_machine: DF.Link | None
	# end: auto-generated types

	GUNICORN_MEMORY = 150  # avg ram usage of 1 gunicorn worker
	BACKGROUND_JOB_MEMORY = 3 * 80  # avg ram usage of 3 sets of bg workers

	@role_guard.action()
	def validate(self):
		super().validate()
		self.validate_build_only_configuration()
		self.set_db_healthcheck_token()
		self.validate_managed_database_service()
		self.validate_malware_scan_ram()

	def validate_build_only_configuration(self):
		if not self.is_build_only:
			return

		if not self.is_self_hosted:
			frappe.throw("Build-only servers must be registered as self-hosted Servers")
		if (
			self.database_server
			or self.managed_database_service
			or self.proxy_server
			or self.primary
			or self.secondary_server
			or self.is_secondary
			or self.is_unified_server
			or self.is_standalone
		):
			frappe.throw("Build-only Servers cannot be attached to database, proxy, or bench-server roles")
		if not self.use_for_build:
			frappe.throw("Enable Use For Build for a build-only Server")
		if self.public or self.use_for_new_benches or self.use_for_new_sites or self.staging:
			frappe.throw("Build-only Servers cannot host benches, sites, public groups, or staging sites")
		if frappe.db.exists("Bench", {"server": self.name, "status": ("!=", "Archived")}):
			frappe.throw("A Server with existing benches cannot be converted to build-only")

		docker_host = (self.build_docker_host or "").strip()
		if not docker_host.startswith("unix://"):
			frappe.throw("Build-only Docker Host must be a Unix socket")
		socket_path = docker_host.removeprefix("unix://")
		if not socket_path.startswith("/") or socket_path in {"/run/docker.sock", "/var/run/docker.sock"}:
			frappe.throw("Build-only Docker Host must use a dedicated non-default socket")
		if not self.build_docker_root or not self.build_docker_root.startswith("/"):
			frappe.throw("Build-only Docker Data Root must be an absolute dedicated path")
		if self.build_docker_root in {"/var/lib/docker", "/var/lib/containerd"}:
			frappe.throw("Build-only Docker Data Root cannot point to the host Docker data")

		ssh_host = self.ip or self.private_ip
		try:
			ssh_host_ip = ipaddress.ip_address(ssh_host or "")
		except ValueError:
			frappe.throw("Build-only SSH must target the server's Tailnet IPv4 address")
		if ssh_host_ip.version != 4 or ssh_host_ip not in ip_network("100.64.0.0/10"):
			frappe.throw("Build-only SSH must use a Tailnet IPv4 address")

		ssh_key_parts = (self.build_ssh_host_public_key or "").strip().split()
		if len(ssh_key_parts) != 2:
			frappe.throw("Build-only Server requires a verified SSH host public key")
		key_type, encoded_key = ssh_key_parts
		try:
			key_blob = base64.b64decode(encoded_key, validate=True)
			key_type_length = int.from_bytes(key_blob[:4], "big")
			key_type_from_blob = key_blob[4 : 4 + key_type_length].decode()
		except (ValueError, UnicodeDecodeError):
			frappe.throw("Build-only SSH host public key is invalid")
		if not key_type or key_type_from_blob != key_type or len(key_blob) <= 4 + key_type_length:
			frappe.throw("Build-only SSH host public key is invalid")

		if not 1024 <= (self.build_agent_port or 0) <= 65535:
			frappe.throw("Build Agent Port must be between 1024 and 65535")
		try:
			bind_address = ipaddress.ip_address((self.build_agent_bind_address or "").strip())
		except ValueError:
			frappe.throw("Build Agent Bind Address must be a specific Tailnet IPv4 address")
		if bind_address.version != 4 or bind_address.is_unspecified or bind_address.is_loopback:
			frappe.throw("Build Agent Bind Address cannot be wildcard, loopback, or non-IPv4")
		if bind_address not in ip_network("100.64.0.0/10"):
			frappe.throw("Build Agent Bind Address must be within the Tailscale CGNAT range")
		try:
			endpoint = urlsplit((self.build_agent_endpoint or "").strip())
			endpoint_port = endpoint.port
		except ValueError:
			frappe.throw("Build Agent Endpoint is not a valid HTTPS URL")
		if (
			endpoint.scheme != "https"
			or endpoint.hostname != self.name.lower()
			or endpoint_port != self.build_agent_port
			or endpoint.username
			or endpoint.password
			or endpoint.path
			or endpoint.query
			or endpoint.fragment
		):
			frappe.throw("Build Agent Endpoint must be the Server's HTTPS hostname and configured port")
		if not self.build_agent_repository_url or not self.build_agent_repository_ref:
			frappe.throw("Build-only Server requires a pinned Agent repository and commit SHA")
		try:
			agent_repository = urlsplit(self.build_agent_repository_url)
			agent_repository_host = agent_repository.hostname
		except ValueError:
			frappe.throw("Build Agent Repository must be a valid HTTPS GitHub URL")
		if (
			agent_repository.scheme != "https"
			or agent_repository_host != "github.com"
			or agent_repository.username
			or agent_repository.password
			or not agent_repository.path.strip("/")
			or agent_repository.query
			or agent_repository.fragment
		):
			frappe.throw("Build Agent Repository must be an HTTPS GitHub URL without credentials")
		if not re.fullmatch(r"[0-9a-f]{40}", self.build_agent_repository_ref):
			frappe.throw("Build Agent Repository Ref must be a full 40-character commit SHA")

		if not self.build_docker_service or not re.fullmatch(
			r"(?:albasar-build|press-build)-[a-z0-9-]+\.service", self.build_docker_service
		):
			frappe.throw("Isolated Docker Service must use the albasar-build- or press-build- service prefix")
		if not 1 <= (self.build_cpu_quota_percent or 0) <= 800:
			frappe.throw("Build CPU quota must be between 1 and 800 percent")
		if not 512 <= (self.build_memory_limit_mb or 0) <= 65536:
			frappe.throw("Build memory limit must be between 512 and 65536 MiB")
		if not 10 <= (self.build_io_weight or 0) <= 1000:
			frappe.throw("Build I/O weight must be between 10 and 1000")
		if not self.build_storage_mount or not self.build_storage_mount.startswith("/") or self.build_storage_mount == "/":
			frappe.throw("Build storage mount must be a dedicated absolute mount point")
		if not 1 <= (self.build_storage_limit_gib or 0) <= 4096:
			frappe.throw("Build storage capacity must be between 1 and 4096 GiB")

	def set_db_healthcheck_token(self):
		if not self.db_healthcheck_token:
			self.db_healthcheck_token = frappe.generate_hash(length=64)

	def validate_managed_database_service(self):
		if getattr(self, "is_managed_database", 0):
			if not self.managed_database_service:
				frappe.throw(_("Please select Managed Database Service"))  # nosemgrep
			self.database_server = ""
		else:
			self.managed_database_service = ""

	def validate_malware_scan_ram(self):
		turned_on = self.has_value_changed("enable_malware_scan") and self.enable_malware_scan
		if turned_on and (self.ram or 0) < MALWARE_SCAN_MIN_RAM:
			frappe.throw(_("Malware scan needs a server with at least 8 GB of RAM"))

	def on_update(self):  # noqa: C901
		# If Database Server is changed for the server then change it for all the benches
		if self.has_value_changed("database_server") or self.has_value_changed("managed_database_service"):
			benches = frappe.get_all("Bench", {"server": self.name, "status": ("!=", "Archived")})
			for bench in benches:
				bench = frappe.get_doc("Bench", bench)
				bench.database_server = self.database_server
				bench.managed_database_service = self.managed_database_service
				bench.save()

		if self.database_server:
			database_server_public = frappe.db.get_value("Database Server", self.database_server, "public")
			if database_server_public != self.public:
				frappe.db.set_value("Database Server", self.database_server, "public", self.public)

		self._create_static_ip_log()

		if self.has_value_changed("team"):
			self.update_subscription()
			self.update_db_server()

		if self.public:
			self.auto_add_storage_min = max(self.auto_add_storage_min, PUBLIC_SERVER_AUTO_ADD_STORAGE_MIN)
			if self.exclude_for_scheduling:
				self.use_for_new_benches = self.use_for_new_sites = 0

		self.set_bench_memory_limits_if_needed(save=False)
		self.validate_public_server_exists_for_site_or_bench_placement()

		if (
			self.has_value_changed("enable_logical_replication_during_site_update")
			and self.enable_logical_replication_during_site_update
			and frappe.db.count("Site", {"server": self.name, "status": ("!=", "Archived")}) > 1
		):
			# Throw error if multiple sites are present on the server
			frappe.throw(
				"Cannot enable logical replication during site update if multiple sites are present on the server. Please drop the sites in order to enable logical replication."
			)

		if self.is_new() and is_dedicated_server(self.name):
			self.set_dedicated_server_site_warranty_quota_and_cooldown()

		if self.has_value_changed("enable_malware_scan") and self.enable_malware_scan:
			self.scan_for_malware()

	def scan_for_malware(self):
		from press.press.doctype.malware_scan.malware_scan import is_scan_active

		if is_scan_active(self.name):
			return
		# Only staff roles can create Malware Scan, and team members start scans from the dashboard
		frappe.get_doc({"doctype": "Malware Scan", "server_type": self.doctype, "server": self.name}).insert(
			ignore_permissions=True
		)

	@dashboard_whitelist()
	def toggle_malware_scan(self, enable: bool):
		self.enable_malware_scan = enable
		self.save()

	def get_malware_scan_summary(self) -> dict:
		last_scan = frappe.db.get_value(
			"Malware Scan",
			{"server": self.name},
			["status", "modified", "scanned_files"],
			as_dict=True,
			order_by="creation desc",
		)
		return {
			"enabled": self.enable_malware_scan,
			"has_enough_ram": (self.ram or 0) >= MALWARE_SCAN_MIN_RAM,
			"last_scan": last_scan,
		}

	def update_db_server(self):
		if not self.database_server:
			return
		db_server = frappe.get_doc("Database Server", self.database_server)
		if self.team == db_server.team:
			return

		db_server.team = self.team
		db_server.save()

	def set_bench_memory_limits_if_needed(self, save: bool = False):
		# Enable bench memory limits for public servers
		if self.public:
			self.set_bench_memory_limits = True
		else:
			self.set_bench_memory_limits = False

		if save:
			self.save()

	def get_actions(self):
		server_actions = super().get_actions()
		group = "Application Server Actions" if not self.is_unified_server else "Server Actions"

		actions = [
			{
				"action": "Notification Settings",
				"description": "Manage notification channels",
				"button_label": "Manage",
				"doc_method": "dummy",
				"group": group,
				"server_doctype": "Server",
				"server_name": self.name,
			},
			*server_actions,
		]
		transfer = transfer_action(
			self,
			{
				"action": "Transfer server",
				"description": "Transfer ownership of this server to another team",
				"button_label": "Transfer",
				"doc_method": "send_change_team_request",
				"group": group,
				"server_doctype": "Server",
				"server_name": self.name,
			},
		)
		# A pending request can always be cancelled, even once the server can't be transferred
		is_cancel_row = transfer["doc_method"] == "cancel_change_team_request"
		if is_cancel_row or (self.status == "Active" and not self.is_self_hosted):
			actions.append(transfer)
		return actions

	@dashboard_whitelist()
	@team_guard.only_admin()
	def send_change_team_request(self, team_mail_id: str, reason: str | None = None):
		"""Send email to team to accept server transfer request"""
		request_transfer(self, team_mail_id, reason, title=self.title or self.name)

	@dashboard_whitelist()
	@team_guard.only_admin()
	def cancel_change_team_request(self):
		"""Withdraw the transfer request before the receiving team accepts it"""
		cancel_transfer_requests(self)

	def update_subscription(self):
		subscription = self.subscription
		if subscription:
			if sub := frappe.db.get_value(
				"Subscription",
				{
					"document_type": self.doctype,
					"document_name": self.name,
					"team": self.team,
					"plan_type": "Server Plan",
					"plan": self.plan,
				},
			):
				frappe.db.set_value("Subscription", sub, "enabled", 1)
				subscription.disable()
			else:
				frappe.db.set_value("Subscription", subscription.name, {"team": self.team, "enabled": 1})
		else:
			try:
				# create new subscription
				if self.plan:
					self.create_subscription(self.plan)
			except Exception:
				frappe.log_error("Server Subscription Creation Error")

		add_on_storage_subscription = self.add_on_storage_subscription
		if add_on_storage_subscription:
			if existing_subscription := frappe.db.get_value(
				"Subscription",
				filters={
					"document_type": self.doctype,
					"document_name": self.name,
					"team": self.team,
					"plan_type": "Server Storage Plan",
				},
			):
				frappe.db.set_value(
					"Subscription",
					existing_subscription,
					{
						"enabled": 1,
						"additional_storage": add_on_storage_subscription.additional_storage,
					},
				)
				add_on_storage_subscription.disable()
			else:
				frappe.db.set_value(
					"Subscription",
					add_on_storage_subscription.name,
					{"team": self.team, "enabled": 1},
				)

	def set_dedicated_server_site_warranty_quota_and_cooldown(self):
		self.supported_site_quota = frappe.get_value(
			"Press Settings", None, "default_dedicated_server_site_warranty_quota"
		)
		self.site_warranty_change_cooldown = frappe.get_value(
			"Press Settings",
			None,
			"default_dedicated_server_site_warranty_change_cooldown",
		)

	def create_secondary_server(self, plan_name: str) -> None:
		"""Create a secondary server for this server"""
		plan: ServerPlan = frappe.get_cached_doc("Server Plan", plan_name)
		team_name = frappe.db.get_value("Server", self.name, "team", "name")
		cluster: "Cluster" = frappe.get_cached_doc("Cluster", self.cluster)
		server_title = f"Secondary - {self.title or self.name}"

		# This is horrible code, however it seems to be the standard
		# https://github.com/frappe/press/blob/28c9ba67b15b5d8ba64e302d084d3289ea744c39/press/api/server.py/#L228-L229
		cluster.database_server = self.database_server
		cluster.proxy_server = self.proxy_server

		secondary_server, _ = cluster.create_server(
			"Server",
			server_title,
			plan,
			team=team_name,
			auto_increase_storage=self.auto_increase_storage,
			is_secondary=True,
			primary=self.name,
		)

		self.secondary_server = secondary_server.name
		self.save()

	def drop_secondary_server(self) -> None:
		"""Drop secondary server"""
		server: "Server" = frappe.get_doc("Server", self.secondary_server)
		server.archive()

	def _setup_logrotate(self):
		try:
			ansible = Ansible(
				playbook="rotate_monitor_json_logs.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			ansible.run()
		except Exception:
			log_error("Logrotate Setup Exception", server=self.as_dict())

	def validate_public_server_exists_for_site_or_bench_placement(self) -> None:
		"""When this server leaves the public scheduling pool, ensure another public
		server in the cluster can still take new sites and benches.

		use_for_new_sites / use_for_new_benches are maintained by the
		refresh_new_bench_and_site_server_pool background job. Validating here stops
		a cluster being left with no usable public server before that job runs.
		"""

		if self.flags.in_insert:
			return

		became_private = not self.public and self.has_value_changed("public")
		excluded_from_scheduling = (
			self.public and self.exclude_for_scheduling and self.has_value_changed("exclude_for_scheduling")
		)
		if not (became_private or excluded_from_scheduling):
			return

		servers = frappe.get_all(
			"Server",
			filters={
				"name": ("!=", self.name),
				"status": "Active",
				"cluster": self.cluster,
				"public": 1,
				"exclude_for_scheduling": 0,
			},
			fields=["use_for_new_sites", "use_for_new_benches"],
		)

		has_site_server = any(s.use_for_new_sites for s in servers)
		has_bench_server = any(s.use_for_new_benches for s in servers)
		if has_site_server and has_bench_server:
			return

		messages = []
		if not has_site_server:
			messages.append(
				"There are no public servers in this cluster with <b>Use For New Sites</b> enabled."
			)
		if not has_bench_server:
			messages.append(
				"There are no public servers in this cluster with <b>Use For New Benches</b> enabled."
			)
		if messages:
			frappe.throw(
				" ".join(messages)
				+ " Enable these flags to allow site creation and bench deployment on shared servers in this cluster."
			)

	@dashboard_whitelist()
	@frappe.whitelist()
	def setup_secondary_server(self, server_plan: str):
		"""Setup secondary server"""
		if self.doctype == "Database Server" or self.is_secondary:
			return

		self.setup_nfs()  # Setup nfs when creating a secondary server
		self.status = "Installing"
		self.save()

		self.create_secondary_server(server_plan)

	@dashboard_whitelist()
	@frappe.whitelist()
	def teardown_secondary_server(self):
		if self.secondary_server:
			nfs_volume_detachment: "NFSVolumeDetachment" = frappe.get_doc(
				{"doctype": "NFS Volume Detachment", "primary_server": self.name}
			)
			nfs_volume_detachment.insert(ignore_permissions=True)

	@frappe.whitelist()
	def setup_ncdu(self):
		frappe.enqueue_doc(self.doctype, self.name, "_setup_ncdu", queue="long", timeout=3600)

	@frappe.whitelist()
	def setup_agent_volume(self):
		# The play only checks the live mount, so an unmounted data volume would slip past it
		if self.has_data_volume:
			frappe.throw("This server has a data volume. It does not need an agent volume.")
		self.run_press_job("Setup Agent Volume")

	def _setup_agent_volume(self):
		self._run_agent_volume_play("agent_volume.yml")

	@frappe.whitelist()
	def reset_agent_volume(self, size: float = 5):
		size = float(size)
		if size < 1:
			frappe.throw("The agent volume must be 1 GB or more. Enter a size in GB, such as 2.5.")
		frappe.enqueue_doc(self.doctype, self.name, "_reset_agent_volume", size_in_mib=int(size * 1024))

	def _reset_agent_volume(self, size_in_mib: int):
		self._run_agent_volume_play("reset_agent_volume.yml", {"agent_volume_size": size_in_mib})

	def _restore_agent_directory(self):
		self._run_agent_volume_play("restore_agent_directory.yml")

	def _run_agent_volume_play(self, playbook: str, variables: dict | None = None):
		# Raises, so the Create Server job and the enqueued job both fail with the play
		play = Ansible(
			playbook=playbook,
			server=self,
			user=self._ssh_user(),
			port=self._ssh_port(),
			variables=variables,
		).run()
		if play.status != "Success":
			raise Exception(f"{playbook} failed on {self.name}. See Ansible Play {play.name}.")

	@frappe.whitelist()
	def setup_rclone(self):
		frappe.enqueue_doc(self.doctype, self.name, "_setup_rclone", queue="long", timeout=1200)

	@frappe.whitelist()
	def install_nfs_common(self):
		"""Install nfs common on this server"""
		frappe.enqueue_doc(self.doctype, self.name, "_install_nfs_common", queue="long", timeout=3600)

	def _install_nfs_common(self):
		try:
			ansible = Ansible(
				playbook="install_nfs_common.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			ansible.run()
		except Exception:
			log_error("Unable to install nfs common", server=self.as_dict())

	def _setup_ncdu(self):
		try:
			ansible = Ansible(
				playbook="install_and_setup_ncdu.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			ansible.run()
		except Exception:
			log_error("Install and ncdu Setup Exception", server=self.as_dict())

	def _setup_rclone(self) -> AnsiblePlay | None:
		try:
			ansible = Ansible(
				playbook="install_rclone.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			return ansible.run()
		except Exception:
			log_error("Install Rclone Exception", server=self.as_dict())
			return None

	def enable_backup_streaming(self):
		"""Install rclone, then let this server stream offsite backups.

		The agent rejects a streamed backup when rclone is missing, so the flag
		must not be set until the play has actually succeeded.
		"""
		play = self._setup_rclone()
		if play and play.status == "Success":
			self.db_set("stream_backups", True)

	@frappe.whitelist()
	def add_upstream_to_proxy(self):
		agent = Agent(self.proxy_server, server_type="Proxy Server")
		agent.new_server(self.name)

	def ansible_run(self, command: str) -> dict[str, str]:
		inventory = f"{self.name},"
		return AnsibleAdHoc(sources=inventory).run(command, self.name)[0]

	def setup_docker(self, now: bool | None = None, throw_on_failure: bool = False):
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"_setup_docker",
			timeout=1200,
			now=now or False,
			throw_on_failure=throw_on_failure,
		)

	def _setup_docker(self, throw_on_failure: bool = False):
		try:
			play = Ansible(
				playbook="docker.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={"docker_data_root": self.docker_data_root},
			).run()
		except Exception:
			log_error("Docker Setup Exception", server=self.as_dict())
			if throw_on_failure:
				raise
			return

		if play.status != "Success" and throw_on_failure:
			frappe.throw(f"docker.yml failed on {self.name}. See Ansible Play {play.name}.")  # nosemgrep

	def setup_archived_folder(self):
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"_setup_archived_folder",
			queue="short",
			timeout=1200,
		)

	def _setup_archived_folder(self):
		try:
			ansible = Ansible(
				playbook="setup_archived_folder.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			ansible.run()
		except Exception:
			log_error("Archived folder setup error", server=self.as_dict())

	def _setup_server(self):
		agent_password = self.get_password("agent_password")
		agent_repository_url = self.get_agent_repository_url()
		agent_branch = self.get_agent_repository_branch()
		certificate = self.get_certificate()
		log_server, kibana_password = self.get_log_server()
		agent_sentry_dsn = frappe.db.get_single_value("Press Settings", "agent_sentry_dsn")

		# If database server is set, then define db port under configuration
		db_port = (
			frappe.db.get_value("Database Server", self.database_server, "db_port")
			if self.database_server
			else None
		)

		cluster: Cluster = frappe.get_doc("Cluster", self.cluster)

		try:
			ansible = Ansible(
				playbook=(
					"build_only.yml"
					if self.is_build_only
					else "self_hosted.yml"
					if getattr(self, "is_self_hosted", False)
					else "server.yml"
				),
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={
					"fail2ban_ignore_ips": fail2ban.ignore_ips(),
					"server": self.name,
					"private_ip": self.private_ip,
					"proxy_ip": None if self.is_build_only else self.get_proxy_ip(),
					"workers": "2",
					"agent_password": agent_password,
					"agent_repository_url": agent_repository_url,
					"agent_branch": agent_branch,
					"agent_sentry_dsn": agent_sentry_dsn,
					"monitoring_password": self.get_monitoring_password(),
					"log_server": log_server,
					"kibana_password": kibana_password,
					"certificate_private_key": certificate.get_private_key(),
					"certificate_full_chain": certificate.full_chain,
					"certificate_intermediate_chain": certificate.intermediate_chain,
					"docker_depends_on_mounts": self.docker_depends_on_mounts,
					"docker_data_root": self.docker_data_root,
					"db_port": db_port,
					"agent_repository_branch_or_commit_ref": self.get_agent_repository_branch(),
					"agent_update_args": " --skip-repo-setup=true",
					"build_only": self.is_build_only,
					"build_docker_host": self.build_docker_host,
					"build_docker_root": self.build_docker_root,
					"build_agent_endpoint": self.build_agent_endpoint,
					"build_agent_port": self.build_agent_port,
					"build_agent_bind_address": self.build_agent_bind_address,
					"build_agent_repository_url": self.build_agent_repository_url,
					"build_agent_repository_ref": self.build_agent_repository_ref,
					"build_docker_service": self.build_docker_service,
					"build_cpu_quota_percent": self.build_cpu_quota_percent,
					"build_memory_limit_mb": self.build_memory_limit_mb,
					"build_io_weight": self.build_io_weight,
					"build_storage_mount": self.build_storage_mount,
					"build_storage_limit_gib": self.build_storage_limit_gib,
					"press_url": frappe.utils.get_url(),
					"nat_gateway_ip": self.get_nat_gateway_ip(),
					"cloud_provider": self.provider,
					"network_gateway": (
						str(ip_network(cluster.cidr_block).network_address + 1)
						if self.provider == "Hetzner" and cluster.cidr_block
						else ""
					),
					**self.get_mount_variables(),
				},
			)
			play = ansible.run()
			self.reload()
			self._set_mount_status(play)
			if play.status == "Success":
				if self.is_build_only:
					response = Agent(self.name).get("/ping")
					if response.get("message") != "pong":
						frappe.throw("Build-only Agent health check did not return pong")
				else:
					self.set_auditd_setup_from_base_playbook()
				self.status = "Active"
				self.is_server_setup = True
				if not self.is_build_only and self.provider == "DigitalOcean":
					# To adjust docker permissions
					self.reboot()
			else:
				self.status = "Broken"
		except Exception:
			self.status = "Broken"
			log_error("Server Setup Exception", server=self.as_dict())
		self.save()

	def get_proxy_ip(self):
		# In case of standalone setup, proxy is not required.
		if self.is_standalone:
			return self.ip
		private_ip = frappe.db.get_value("Proxy Server", self.proxy_server, "private_ip")
		with_mask = private_ip + "/24"
		return str(ipaddress.ip_network(with_mask, strict=False))

	@frappe.whitelist()
	def setup_standalone(self):
		frappe.enqueue_doc(self.doctype, self.name, "_setup_standalone", queue="short", timeout=1200)

	def _setup_standalone(self):
		try:
			ansible = Ansible(
				playbook="standalone.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={
					"server": self.name,
					"domain": self.domain,
				},
			)
			play = ansible.run()
			self.reload()
			if play.status == "Success":
				self.is_standalone_setup = True
				self.setup_wildcard_hosts()
				self.update_benches_nginx()
		except Exception:
			log_error("Standalone Server Setup Exception", server=self.as_dict())
		self.save()

	def get_db_healthcheck_token(self):
		if not self.db_healthcheck_token:
			self.set_db_healthcheck_token()
			self.save()
		return self.get_password("db_healthcheck_token")

	@frappe.whitelist()
	def update_benches_nginx(self):
		"""Update benches config for all benches in the server"""
		benches = frappe.get_all("Bench", "name", {"server": self.name, "status": "Active"}, pluck="name")
		for bench_name in benches:
			bench: Bench = frappe.get_doc("Bench", bench_name)
			bench.generate_nginx_config()

	@frappe.whitelist()
	def setup_agent_sentry(self):
		frappe.enqueue_doc(self.doctype, self.name, "_setup_agent_sentry")

	def _setup_agent_sentry(self):
		agent_sentry_dsn = frappe.db.get_single_value("Press Settings", "agent_sentry_dsn")
		try:
			ansible = Ansible(
				playbook="agent_sentry.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={"agent_sentry_dsn": agent_sentry_dsn},
			)
			ansible.run()
		except Exception:
			log_error("Agent Sentry Setup Exception", server=self.as_dict())

	@frappe.whitelist()
	def agent_set_proxy_ip(self):
		frappe.enqueue_doc(self.doctype, self.name, "_agent_set_proxy_ip", queue="short", timeout=1200)

	def _agent_set_proxy_ip(self):
		agent_password = self.get_password("agent_password")

		try:
			ansible = Ansible(
				playbook="agent_set_proxy_ip.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={
					"server": self.name,
					"proxy_ip": self.get_proxy_ip(),
					"workers": "2",
					"agent_password": agent_password,
				},
			)
			ansible.run()
		except Exception:
			log_error("Agent Proxy IP Setup Exception", server=self.as_dict())
		self.save()

	@frappe.whitelist()
	def setup_pyspy(self):
		frappe.enqueue_doc(self.doctype, self.name, "_setup_pyspy", queue="long")

	def _setup_pyspy(self):
		try:
			ansible = Ansible(
				playbook="setup_pyspy.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			play: AnsiblePlay = ansible.run()
			self.is_pyspy_setup = play.status == "Success"
			self.save()
		except Exception:
			log_error("Setup PySpy Exception", server=self.as_dict())

	@frappe.whitelist()
	def setup_replication(self):
		self.status = "Installing"
		self.save()
		frappe.enqueue_doc(self.doctype, self.name, "_setup_replication", queue="long", timeout=1200)

	def _setup_replication(self):
		self._setup_secondary()
		if self.status == "Active":
			primary = frappe.get_doc("Server", self.primary)
			primary._setup_primary(self.name)
			if primary.status == "Active":
				self.is_replication_setup = True
				self.save()

	def _setup_primary(self, secondary):
		secondary_private_ip, secondary_ssh_port = frappe.db.get_value(
			"Server", secondary, ("private_ip", "ssh_port")
		)
		try:
			ansible = Ansible(
				playbook="primary_app.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={
					"secondary_private_ip": secondary_private_ip,
					"secondary_ssh_port": secondary_ssh_port,
				},
			)
			play = ansible.run()
			self.reload()
			if play.status == "Success":
				self.status = "Active"
			else:
				self.status = "Broken"
		except Exception:
			self.status = "Broken"
			log_error("Primary Server Setup Exception", server=self.as_dict())
		self.save()

	def _setup_secondary(self):
		try:
			ansible = Ansible(
				playbook="secondary_app.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={"primary_public_key": self.get_primary_frappe_public_key()},
			)
			play = ansible.run()
			self.reload()

			if play.status == "Success":
				self.status = "Active"
			else:
				self.status = "Broken"
		except Exception:
			self.status = "Broken"
			log_error("Secondary Server Setup Exception", server=self.as_dict())
		self.save()

	def _install_exporters(self):
		monitoring_password = frappe.get_doc("Cluster", self.cluster).get_password("monitoring_password")
		try:
			ansible = Ansible(
				playbook="server_exporters.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={
					"private_ip": self.private_ip,
					"monitoring_password": monitoring_password,
				},
			)
			ansible.run()
		except Exception:
			log_error("Exporters Install Exception", server=self.as_dict())

	@classmethod
	def get_all_primary_prod(cls) -> list[str]:
		"""Active primary prod servers."""
		return frappe.get_all("Server", {"status": "Active", "is_primary": True}, pluck="name")

	@classmethod
	def get_all_staging(cls, **kwargs) -> list[str]:
		"""Active staging servers."""
		return frappe.get_all("Server", {"status": "Active", "staging": True}, pluck="name", **kwargs)

	@classmethod
	def get_one_staging(cls) -> str:
		return cls.get_all_staging(limit=1)[0]

	@classmethod
	def get_prod_for_new_bench(cls, extra_filters=None) -> str | None:
		filters = {"status": "Active", "use_for_new_benches": True}
		if extra_filters:
			filters.update(extra_filters)
		servers = frappe.get_all("Server", {**filters}, pluck="name", limit=1)
		if servers:
			return servers[0]
		return None

	def _rename_server(self):
		agent_password = self.get_password("agent_password")
		agent_repository_url = self.get_agent_repository_url()
		certificate_name = frappe.db.get_value(
			"TLS Certificate", {"wildcard": True, "domain": self.domain}, "name"
		)
		certificate = frappe.get_doc("TLS Certificate", certificate_name)
		monitoring_password = frappe.get_doc("Cluster", self.cluster).get_password("monitoring_password")
		log_server = frappe.db.get_single_value("Press Settings", "log_server")
		if log_server:
			kibana_password = frappe.get_doc("Log Server", log_server).get_password("kibana_password")
		else:
			kibana_password = None

		try:
			ansible = Ansible(
				playbook="rename.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={
					"server": self.name,
					"private_ip": self.private_ip,
					"proxy_ip": self.get_proxy_ip(),
					"workers": "2",
					"agent_password": agent_password,
					"agent_repository_url": agent_repository_url,
					"monitoring_password": monitoring_password,
					"log_server": log_server,
					"kibana_password": kibana_password,
					"certificate_private_key": certificate.get_private_key(),
					"certificate_full_chain": certificate.full_chain,
					"certificate_intermediate_chain": certificate.intermediate_chain,
				},
			)
			play = ansible.run()
			self.reload()
			if play.status == "Success":
				self.status = "Active"
				self.is_server_renamed = True
			else:
				self.status = "Broken"
		except Exception:
			self.status = "Broken"
			log_error("Server Rename Exception", server=self.as_dict())
		self.save()

	def get_existing_on_prem_failover(self):
		if not self.enable_on_prem_failover_support:
			return None

		return frappe.db.exists(
			"On-Prem Failover",
			{
				"enabled": True,
				"app_server": self.name,
			},
		)

	@dashboard_whitelist()
	@needs_staff_role("Press Infrastructure Manager")
	def generate_on_prem_failover_config(self):
		if not self.enable_on_prem_failover_support:
			frappe.throw("On-Prem Failover support is not enabled for this server.")  # nosemgrep
			return None

		existsing_on_prem_failover = self.get_existing_on_prem_failover()

		if not existsing_on_prem_failover:
			on_prem_failover: OnPremFailover = frappe.get_doc(
				{
					"doctype": "On-Prem Failover",
					"enabled": True,
					"app_server": self.name,
					"primary_server": self.primary if self.is_secondary else self.name,
					"secondary_server": (self.secondary_server if self.is_primary else self.name),
					"benches_base_directory": "/root/frappe-cloud/benches",
					"database_base_directory": "/root/frappe-cloud/database",
				}
			)
			on_prem_failover.insert(ignore_permissions=True)
		else:
			on_prem_failover: OnPremFailover = frappe.get_doc("On-Prem Failover", existsing_on_prem_failover)

		# Find last 2 press-job
		press_jobs = frappe.get_all(
			"Press Job",
			filters={"job_type": "Setup On-Prem Failover", "server": self.name},
			fields=[
				"name",
				"job_type",
				"status",
				"creation",
				"start",
				"end",
				"duration",
			],
			order_by="creation desc",
			limit=2,
		)
		running_press_job = next((job for job in press_jobs if job.status in ("Pending", "Running")), None)
		if press_jobs:
			for press_job in press_jobs:
				press_job["steps"] = []
				with contextlib.suppress(frappe.DoesNotExistError):
					press_job["steps"] = frappe.get_doc("Press Job", press_job.name).steps

		return {
			"running_press_job_type": (running_press_job.job_type if running_press_job else None),
			"status": {
				"app_server": {
					"id": on_prem_failover.app_server.split(".")[0],
					"setup_completed": on_prem_failover.is_app_server_failover_setup,
					"wireguard_setup_completed": on_prem_failover.is_app_server_wireguard_setup,
					"on_prem_server_reachable": on_prem_failover.is_on_prem_server_reachable_from_app_server,
					"on_prem_server_ssh_access": on_prem_failover.is_on_prem_server_ssh_from_app_server_working,
				},
				"db_server": {
					"id": on_prem_failover.database_server.split(".")[0],
					"setup_completed": on_prem_failover.is_db_server_failover_setup,
					"wireguard_setup_completed": on_prem_failover.is_db_server_wireguard_setup,
					"on_prem_server_reachable": on_prem_failover.is_on_prem_server_reachable_from_db_server,
					"on_prem_server_ssh_access": on_prem_failover.is_on_prem_server_ssh_from_db_server_working,
				},
			},
			"wireguard_config": on_prem_failover.generate_on_prem_server_wireguard_config(),
			"authorized_ssh_keys": on_prem_failover.generate_ssh_authorized_keys_to_add(),
			"jobs": press_jobs,
		}

	@dashboard_whitelist()
	def start_on_prem_server_replication(self):
		existsing_on_prem_failover = self.get_existing_on_prem_failover()
		if not existsing_on_prem_failover:
			frappe.throw("On-Prem Failover is not configured for this server.")  # nosemgrep
			return

		current_user = frappe.session.user
		session_data = frappe.session.data
		try:
			frappe.set_user("Administrator")
			frappe.get_doc("On-Prem Failover", existsing_on_prem_failover).setup_failover()
		finally:
			frappe.set_user(current_user)
			frappe.session.data = session_data

	@dashboard_whitelist()
	def stop_on_prem_server_replication(self):
		existsing_on_prem_failover = self.get_existing_on_prem_failover()
		if not existsing_on_prem_failover:
			frappe.throw("On-Prem Failover is not configured for this server.")  # nosemgrep
			return

		current_user = frappe.session.user
		session_data = frappe.session.data
		try:
			frappe.set_user("Administrator")
			frappe.get_doc("On-Prem Failover", existsing_on_prem_failover).teardown_failover()
		finally:
			frappe.set_user(current_user)
			frappe.session.data = session_data

	@frappe.whitelist()
	def auto_scale_workers(self, commit=True):
		if self.new_worker_allocation:
			self._auto_scale_workers_new(commit)
		else:
			self._auto_scale_workers_old()

	@cached_property
	def bench_workloads(self) -> dict["Bench", int]:
		bench_workloads = {}
		benches = frappe.get_all(
			"Bench",
			filters={
				"server": self.name,
				"status": "Active",
				"auto_scale_workers": True,
			},
			pluck="name",
		)
		for bench_name in benches:
			bench = frappe.get_doc("Bench", bench_name)
			bench_workloads[bench] = bench.workload
		return bench_workloads

	@cached_property
	def workload(self) -> int:
		return sum(self.bench_workloads.values())

	@cached_property
	def usable_ram(self) -> float:
		return max(self.ram - 3000, self.ram * 0.75)  # in MB (leaving some for disk cache + others)

	@cached_property
	def max_gunicorn_workers(self) -> float:
		usable_ram_for_gunicorn = 0.6 * self.usable_ram  # 60% of usable ram
		return usable_ram_for_gunicorn / self.GUNICORN_MEMORY

	@cached_property
	def max_bg_workers(self) -> float:
		usable_ram_for_bg = 0.4 * self.usable_ram  # 40% of usable ram
		return usable_ram_for_bg / self.BACKGROUND_JOB_MEMORY

	def _auto_scale_workers_new(self, commit):
		for bench in self.bench_workloads:
			try:
				bench.reload()
				bench.allocate_workers(
					self.workload,
					self.max_gunicorn_workers,
					self.max_bg_workers,
					self.set_bench_memory_limits,
					self.GUNICORN_MEMORY,
					self.BACKGROUND_JOB_MEMORY,
				)
				if commit:
					frappe.db.commit()
			except frappe.TimestampMismatchError:
				if commit:
					frappe.db.rollback()
				continue
			except Exception:
				log_error(
					"Bench Auto Scale Worker Error",
					bench=bench,
					workload=self.bench_workloads[bench],
				)
				if commit:
					frappe.db.rollback()

	def _auto_scale_workers_old(self):  # noqa: C901
		benches = frappe.get_all(
			"Bench",
			filters={
				"server": self.name,
				"status": "Active",
				"auto_scale_workers": True,
			},
			pluck="name",
		)
		for bench_name in benches:
			bench = frappe.get_doc("Bench", bench_name)
			workload = bench.workload

			if workload <= 10:
				background_workers, gunicorn_workers = 1, 2
			elif workload <= 20:
				background_workers, gunicorn_workers = 2, 4
			elif workload <= 30:
				background_workers, gunicorn_workers = 3, 6
			elif workload <= 50:
				background_workers, gunicorn_workers = 4, 8
			elif workload <= 100:
				background_workers, gunicorn_workers = 6, 12
			elif workload <= 250:
				background_workers, gunicorn_workers = 8, 16
			elif workload <= 500:
				background_workers, gunicorn_workers = 16, 32
			else:
				background_workers, gunicorn_workers = 24, 48

			if (bench.background_workers, bench.gunicorn_workers) != (
				background_workers,
				gunicorn_workers,
			):
				bench = frappe.get_doc("Bench", bench.name)
				bench.background_workers, bench.gunicorn_workers = (
					background_workers,
					gunicorn_workers,
				)
				bench.save()

	@frappe.whitelist()
	def reset_sites_usage(self):
		sites = frappe.get_all(
			"Site",
			filters={"server": self.name, "status": "Active"},
			pluck="name",
		)
		for site_name in sites:
			site = frappe.get_doc("Site", site_name)
			site.reset_site_usage()

	def install_earlyoom(self):
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"_install_earlyoom",
			queue="long",
			timeout=3600,
		)

	def _install_earlyoom(self):
		try:
			ansible = Ansible(
				playbook="server_memory_limits.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			ansible.run()
		except Exception:
			log_error("Earlyoom Install Exception", server=self.as_dict())

	@property
	def docker_depends_on_mounts(self):
		mount_points = set(mount.mount_point for mount in self.mounts)
		bench_mount_points = set(["/home/frappe/benches"])
		return bench_mount_points.issubset(mount_points)

	@property
	def docker_data_root(self) -> str:
		if find(self.mounts, lambda mount: mount.mount_point == DOCKER_DATA_MNT_POINT):
			return DOCKER_DATA_MNT_POINT
		return ""

	def add_docker_mount(self, volume_id: str):
		"""Add a mount at DOCKER_DATA_MNT_POINT. The docker role then uses it as the data root."""
		mount = self.append("mounts", {"volume_id": volume_id, "mount_point": DOCKER_DATA_MNT_POINT})
		self.set_properties_of_mount(mount)
		self.save()

	def mount_docker_volume(self):
		# Only this mount: a run with all mounts copies stale root disk files over the bind mount sources
		mount = find(self.mounts, lambda mount: mount.mount_point == DOCKER_DATA_MNT_POINT)
		mounts_json = json.dumps([mount.as_dict()], indent=4, default=str)
		play = Ansible(
			playbook="mount.yml",
			server=self,
			user=self._ssh_user(),
			port=self._ssh_port(),
			variables={
				"all_mounts_json": mounts_json,
				"volume_mounts_json": mounts_json,
				"bind_mounts_json": "[]",
			},
		).run()
		self.reload()
		if self._set_mount_status(play):
			self.save()
		if play.status != "Success":
			raise Exception(f"mount.yml failed on {self.name}. See Ansible Play {play.name}.")

	@dashboard_whitelist()
	def create_snapshot(self, consistent: bool = False) -> str:
		return self._create_snapshot(consistent)

	def _create_snapshot(
		self,
		consistent: bool = False,
		expire_at: datetime.datetime | None = None,
		free: bool = False,
	) -> str:
		doc = frappe.get_doc(
			{
				"doctype": "Server Snapshot",
				"app_server": self.name,
				"consistent": consistent,
				"expire_at": expire_at,
				"free": free,
			}
		).insert(ignore_permissions=True)
		frappe.msgprint(
			f"Snapshot created successfully. <a href='/app/server-snapshot/{doc.name}' target='_blank'>Check Here</a>"
		)
		return doc.name

	@dashboard_whitelist()
	def delete_snapshot(self, snapshot_name: str) -> None:
		doc = frappe.get_doc("Server Snapshot", snapshot_name)
		if doc.app_server != self.name:
			frappe.throw("Snapshot does not belong to this server")  # nosemgrep
		doc.delete_snapshots()

	@dashboard_whitelist()
	def lock_snapshot(self, snapshot_name: str) -> None:
		doc = frappe.get_doc("Server Snapshot", snapshot_name)
		if doc.app_server != self.name:
			frappe.throw("Snapshot does not belong to this server")  # nosemgrep
		doc.lock()

	@dashboard_whitelist()
	def unlock_snapshot(self, snapshot_name: str) -> None:
		doc = frappe.get_doc("Server Snapshot", snapshot_name)
		if doc.app_server != self.name:
			frappe.throw("Snapshot does not belong to this server")  # nosemgrep
		doc.unlock()

	def validate_bench_status_before_scaling(self) -> bool:
		"Ensures no new bench job is pending/running before scaling"
		return bool(
			frappe.db.get_value(
				"Bench",
				{
					"server": self.name,
					"status": ("IN", ["Pending", "Installing", "Updating"]),
				},
			)
		)

	def validate_scale(self):
		"""
		Check if the server can auto scale, the following parameters before creating a scale record
				- Benches being modified
				- Server is configured for auto scale.
				- Was the last auto scale modified before the cool of period (don't create new auto scale).
				- There is a auto scale operation running on the server.
				- There are no active sites on the server.
				- Check if there are active deployments on primary server
		"""
		if not self.can_scale:
			frappe.throw("Server is not configured for auto scaling", frappe.ValidationError)

		if self.validate_bench_status_before_scaling():
			frappe.throw(
				"Cannot scale server while jobs are still running on the server. Please wait for all bench related jobs to complete before scaling the server.",
			)

		last_auto_scale_at = frappe.db.get_value(
			"Auto Scale Record",
			{"primary_server": self.name, "status": "Success"},
			"modified",
		)
		cool_off_period = frappe.db.get_single_value("Press Settings", "cool_off_period")
		time_diff = (
			(frappe.utils.now_datetime() - last_auto_scale_at)
			if last_auto_scale_at
			else timedelta(seconds=cool_off_period + 1)
		)

		running_auto_scale = frappe.db.get_value(
			"Auto Scale Record", {"primary_server": self.name, "status": "Running"}
		)

		if running_auto_scale:
			frappe.throw("Auto scale is already running", frappe.ValidationError)  # nosemgrep

		if time_diff < timedelta(seconds=cool_off_period or 300):
			frappe.throw(
				f"Please wait for {fmt_timedelta(timedelta(seconds=cool_off_period or 300) - time_diff)} before scaling again",  # nosemgrep
				frappe.ValidationError,
			)

		active_sites_on_primary = frappe.db.get_value(
			"Site", {"server": self.name, "status": "Active"}, pluck="name"
		)
		active_sites_on_secondary = frappe.db.get_value(
			"Site", {"server": self.secondary_server, "status": "Active"}, pluck="name"
		)

		if not active_sites_on_primary and not active_sites_on_secondary:
			frappe.throw("There are no active sites on this server!", frappe.ValidationError)

		active_deployments = frappe.db.get_value(
			"Bench", {"server": self.name, "status": ("in", ["Installing", "Pending"])}
		)

		if active_deployments:
			frappe.throw(
				"Cannot autoscale due to active deployments on the server. Please wait for all active deployments to complete before scaling the server.",
			)

	@dashboard_whitelist()
	@frappe.whitelist()
	def remove_automated_scaling_triggers(self, triggers: list[str]):
		"""Currently we need to remove both since we can't support scaling up trigger without a scaling down trigger"""
		trigger_filters = {"parent": self.name, "name": ("in", triggers)}
		matching_triggers: list[AutoScaleTriggerRow] = frappe.db.get_values(
			"Auto Scale Trigger", trigger_filters, ["metric", "action"], as_dict=True
		)
		frappe.db.delete("Auto Scale Trigger", trigger_filters)

		for trigger in matching_triggers:
			update_or_delete_prometheus_rule_for_scaling(
				self.name, metric=trigger["metric"], action=trigger["action"]
			)

	@dashboard_whitelist()
	@frappe.whitelist()
	def add_automated_scaling_triggers(
		self,
		metric: Literal["CPU", "Memory"],
		action: Literal["Scale Up", "Scale Down"],
		threshold: float,
	):
		"""Configure automated scaling based on cpu loads"""

		if not self.secondary_server:
			frappe.throw(
				"Can't autoscale without a secondary server setup. Please setup a secondary server in the Actions tab of your Server's dashboard.",
				frappe.ValidationError,
			)

		threshold = round(threshold, 2)
		existing_trigger = frappe.db.get_value(
			"Auto Scale Trigger",
			{"action": action, "parent": self.name, "metric": metric},
		)

		if existing_trigger:
			frappe.db.set_value(
				"Auto Scale Trigger",
				existing_trigger,
				{"action": action, "threshold": threshold, "metric": metric},
			)
		else:
			self.append(
				"auto_scale_trigger",
				{"metric": metric, "threshold": threshold, "action": action},
			)
			self.save()

		create_prometheus_rule_for_scaling(
			self.name,
			metric=metric,
			threshold=threshold,
			action=action,
		)

	@dashboard_whitelist()
	@frappe.whitelist()
	def scale_up(self, is_automatically_triggered: bool = False):
		if self.scaled_up:
			frappe.throw("Server is already scaled up", frappe.ValidationError)

		self.validate_scale()

		auto_scale_record = self._create_auto_scale_record(action="Scale Up")
		auto_scale_record.is_automatically_triggered = is_automatically_triggered
		auto_scale_record.insert()

	@dashboard_whitelist()
	@frappe.whitelist()
	def scale_down(self, is_automatically_triggered: bool = False):
		if not self.scaled_up:
			frappe.throw("Server is already scaled down", frappe.ValidationError)

		self.validate_scale()

		if is_automatically_triggered and not is_secondary_ready_for_scale_down(self):
			return

		auto_scale_record = self._create_auto_scale_record(action="Scale Down")
		auto_scale_record.is_automatically_triggered = is_automatically_triggered
		auto_scale_record.insert()

	@property
	def can_scale(self) -> bool:
		"""
		Check if server is configured for auto scaling
		and all release groups on this server have a password
		"""
		has_release_groups_without_redis_password = bool(
			frappe.db.get_all(
				"Release Group",
				{"server": self.name, "enabled": 1, "redis_password": ("LIKE", "")},
			)
		)
		return self.benches_on_shared_volume and not has_release_groups_without_redis_password

	def _create_auto_scale_record(self, action: Literal["Scale Up", "Scale Down"]) -> AutoScaleRecord:
		"""Create up/down scale record"""
		return frappe.get_doc(
			{
				"doctype": "Auto Scale Record",
				"primary_server": self.name,
				"action": action,
			}
		)

	@property
	def domains(self):
		filters = {}
		if (
			self.is_self_hosted
		):  # to avoid pushing certificates to self hosted servers on setup_wildcard_hosts
			filters = {"name": self.name}
		return [
			frappe._dict({"domain": domain.name, "code_server": False})
			for domain in frappe.get_all(
				"Root Domain",
				filters={"enabled": 1} | filters,
				fields=["name"],
			)
		]  # To avoid adding child table in server doc

	def get_next_plan(self, requires_cpu: bool = False, requires_memory: bool = False) -> ServerPlan:
		"""Depending on the requirements get the next server plan for scaling up.
		In case we require more CPU but not more memory, we will try to find a plan with higher CPU and same memory,
		if not found we will relax the memory requirement to find a plan with higher CPU and higher memory.
		"""
		if not requires_cpu and not requires_memory:
			frappe.throw("Specify CPU and/or memory requirements", frappe.ValidationError)

		current_plan: frappe._dict = frappe.db.get_value(
			"Server Plan",
			self.plan,
			["vcpu", "memory", "enabled", "legacy_plan"],
			as_dict=True,
		)
		base_filters = {
			"vcpu": (">", current_plan.vcpu) if requires_cpu else current_plan.vcpu,
			"memory": ((">", current_plan.memory) if requires_memory else current_plan.memory),
			"cluster": self.cluster,
			"server_type": self.doctype,
			"enabled": current_plan.enabled,
			"legacy_plan": current_plan.legacy_plan,
		}

		next_plan = frappe.db.get_value(
			"Server Plan",
			filters=base_filters,
			order_by="vcpu asc, memory asc",
		)

		# If no plan is found and only CPU is required, relax the memory requirement since we mostly won't have a plan, with higher CPU and same memory
		if not next_plan and requires_cpu and not requires_memory:
			base_filters["memory"] = (">", current_plan.memory)
			next_plan = frappe.db.get_value(
				"Server Plan",
				filters=base_filters,
				order_by="vcpu asc, memory asc",
			)

		if not next_plan:
			frappe.throw(
				"No higher server plan available with the specified requirements",
				frappe.ValidationError,
			)

		# Return the next server plan document
		return frappe.get_doc("Server Plan", next_plan)

	def teams_with_active_sites(self) -> dict[str, list[str]]:
		"""Map each team to the names of its non-archived sites on this server.

		Suspended sites are included: suspending only disables a site, its files and database
		stay on the server, so it is lost when the server is decommissioned unless it is moved
		or archived first. Only archived sites (already dropped from the server) are excluded.
		"""
		sites = frappe.get_all(
			"Site",
			filters={"server": self.name, "status": ("!=", "Archived")},
			fields=["name", "team"],
		)
		teams: dict[str, list[str]] = {}
		for site in sites:
			if site.team:
				teams.setdefault(site.team, []).append(site.name)
		return teams

	def decommission_notice_message_id(self, team: str, args: dict) -> str:
		"""Deterministic Message-Id for the notice, unique per team and set of parameters.

		Used as the idempotency key: the same notice with the same parameters to the same team
		yields the same id, so a re-run finds the earlier Email Queue row and skips, while any
		changed parameter (e.g. a new deadline) yields a new id that sends again.
		"""
		return notice_message_id("decommission-notice", team, args)

	def check_duplicate_dispatch_within_days(self, message_id: str, days: int) -> frappe._dict | None:
		return find_recent_notice_dispatch(message_id, days)

	def notify_teams_before_decommission(
		self,
		deadline: str,
		migration_window: str,
		migration_start_time: str,
		expected_downtime: str,
		reason: str = "It runs on DigitalOcean and has reached its disk capacity limits.",
		recommended_destination: str | None = None,
		action_url: str = "https://cloud.frappe.io/dashboard",
		duplicate_window_days: int = 15,
		verbose: bool = False,
	):
		"""Email every team with active sites here that this server is being decommissioned.

		Meant to be run from the console for a shared server that is going away, so that
		customers can migrate their sites before the automatic migration window. Idempotent
		within duplicate_window_days: a team already sent the same notice in that window is skipped.
		Pass verbose=True to print progress per team.
		"""
		subject = f"We're moving your site off {self.name} to a new server"
		args = {
			"server": self.name,
			"action_url": action_url,
			"deadline": deadline,
			"migration_window": migration_window,
			"migration_start_time": migration_start_time,
			"expected_downtime": expected_downtime,
			"reason": reason,
			"recommended_destination": recommended_destination,
		}
		teams = self.teams_with_active_sites()
		if verbose:
			print(f"Notifying {len(teams)} team(s) with active sites on {self.name}")
		for team, sites in teams.items():
			message_id = self.decommission_notice_message_id(team, args)
			duplicate = self.check_duplicate_dispatch_within_days(message_id, duplicate_window_days)
			if duplicate:
				if verbose:
					sent_on = frappe.utils.formatdate(duplicate.creation)
					link = frappe.utils.get_url_to_form("Email Queue", duplicate.name)
					print(f"  {team}: not sending this as already sent on ({sent_on}) [{link}]")
				continue
			recipients = get_communication_info("Email", "General", "Team", team)
			if not recipients:
				if verbose:
					print(f"  skipped {team}: no recipients for {len(sites)} site(s)")
				continue
			frappe.sendmail(
				recipients=recipients,
				subject=subject,
				template="server_decommission_migration",
				args={**args, "site_name": ", ".join(sites), "site_count": len(sites)},
				reference_doctype="Team",
				reference_name=team,
				message_id=message_id,
			)
			if verbose:
				print(f"  queued {team}: {len(sites)} site(s) -> {', '.join(recipients)}")


def notice_message_id(kind: str, team: str, args: dict) -> str:
	"""Deterministic Message-Id for a console-sent notice, unique per kind, team and parameters."""
	payload = json.dumps({"team": team, **args}, sort_keys=True, default=str)
	digest = hashlib.sha256(payload.encode()).hexdigest()[:24]
	return f"{kind}-{digest}@frappecloud.com"


def find_recent_notice_dispatch(message_id: str, days: int) -> frappe._dict | None:
	"""Most recent sent or in-flight Email Queue row with this Message-Id within `days`, else None.
	A failed ("Error") send does not count, so it doesn't suppress a retry."""
	since = frappe.utils.add_days(frappe.utils.now_datetime(), -days)
	dispatches = frappe.get_all(
		"Email Queue",
		filters={
			"message_id": message_id,
			"status": ("in", ["Not Sent", "Sending", "Sent", "Partially Sent"]),
			"creation": (">", since),
		},
		fields=["name", "creation"],
		order_by="creation desc",
		limit=1,
	)
	return dispatches[0] if dispatches else None


def scale_workers(now=False):
	servers = frappe.get_all("Server", {"status": "Active", "is_primary": True})
	for server in servers:
		try:
			if now:
				frappe.get_doc("Server", server.name).auto_scale_workers()
			else:
				frappe.enqueue_doc(
					"Server",
					server.name,
					method="auto_scale_workers",
					job_id=f"auto_scale_workers:{server.name}",
					deduplicate=True,
					queue="long",
					enqueue_after_commit=True,
				)
			frappe.db.commit()
		except Exception:
			log_error("Auto Scale Worker Error", server=server)
			frappe.db.rollback()


def process_new_server_job_update(job):
	if job.status == "Success":
		frappe.db.set_value("Server", job.upstream, "is_upstream_setup", True)


def cleanup_unused_files():
	servers = frappe.get_all("Server", fields=["name"], filters={"status": "Active"})
	for server in servers:
		try:
			frappe.get_doc("Server", server.name)._cleanup_unused_files(force=False)
		except Exception:
			log_error("Server File Cleanup Error", server=server)


def process_cleanup_unused_files_job_update(job):
	# A forced cleanup breaks glass for room; restore the buffer once it settles.
	if job.status not in ("Success", "Failure"):
		return
	server = frappe.get_doc(job.server_type, job.server)
	# A failed cleanup can still free some space.
	server.publish_storage_update()
	if not json.loads(job.request_data or "{}").get("force"):
		return
	server.restore_glass_file()


WAZUH_SERVER_TYPES = (
	"Server",
	"Database Server",
	"Proxy Server",
	"Monitor Server",
	"Log Server",
	"Registry Server",
	"Analytics Server",
	"Trace Server",
	"NAT Server",
	"NFS Server",
)
WAZUH_INSTALL_BATCH_SIZE = 20
# The manager holds no record of the agent, so the install never registered it. A "never_connected"
# agent is registered and simply cannot reach the manager, which no re-install repairs.
UNREGISTERED_WAZUH_AGENT_STATUS = "unknown"


def is_wazuh_configured() -> bool:
	return bool(
		frappe.db.get_single_value("Press Settings", "wazuh_server")
		and frappe.db.get_single_value("Press Settings", "wazuh_agent_version")
	)


def install_missing_wazuh_agents():
	"""Install the Wazuh agent on the active servers that have waited longest for a working one."""
	if not is_wazuh_configured():
		return
	for server_type, name in servers_needing_wazuh_agent()[:WAZUH_INSTALL_BATCH_SIZE]:
		try:
			frappe.get_doc(server_type, name).install_wazuh_agent()
		except Exception:
			# A full queue or one broken server must not take the rest of the batch with it
			log_error("Wazuh Agent Enqueue Exception", server_type=server_type, server=name)


def servers_needing_wazuh_agent() -> list[tuple[str, str]]:
	"""Active servers with no agent, and those the manager has no record of despite the flag."""
	return longest_waiting_servers(
		"wazuh_install_last_attempt",
		or_filters={
			"is_wazuh_agent_installed": 0,
			"wazuh_agent_status": UNREGISTERED_WAZUH_AGENT_STATUS,
		},
	)


def longest_waiting_servers(
	attempt_field: str, filters: dict | None = None, or_filters: dict | None = None
) -> list[tuple[str, str]]:
	"""Active servers matching the filters, the ones waiting longest for their turn first.

	Longest wait first, so a server that keeps failing cannot outrank one never tried.
	"""
	candidates = []
	for server_type in WAZUH_SERVER_TYPES:
		server_filters = {"status": "Active", "is_server_setup": 1} | (filters or {})
		if frappe.get_meta(server_type).has_field("is_self_hosted"):
			server_filters["is_self_hosted"] = 0
		candidates += [
			(server.get(attempt_field), server_type, server.name)
			for server in frappe.get_all(
				server_type,
				filters=server_filters,
				or_filters=or_filters,
				fields=["name", attempt_field],
				order_by=f"{attempt_field} asc",
				limit=WAZUH_INSTALL_BATCH_SIZE,
			)
		]
	# Every server starts with no attempt recorded, and a stable sort would leave those ties in
	# WAZUH_SERVER_TYPES order, letting "Server" take every batch until it runs out.
	random.shuffle(candidates)
	# Never attempted first, then the longest wait. None does not compare to a datetime.
	candidates.sort(key=lambda candidate: (candidate[0] is not None, candidate[0]))
	return [(server_type, name) for _, server_type, name in candidates]


def sync_wazuh_agent_status():
	"""Reconcile each server's Wazuh agent connection status from the manager."""
	if not frappe.db.get_single_value("Press Settings", "wazuh_api_url"):
		return
	try:
		statuses = WazuhManager().agent_statuses()
	except Exception:
		log_error("Wazuh Agent Status Sync Exception")
		return
	for server_type in WAZUH_SERVER_TYPES:
		filters = {"is_wazuh_agent_installed": 1, "status": ("!=", "Archived")}
		for name in frappe.get_all(server_type, filters=filters, pluck="name"):
			frappe.db.set_value(server_type, name, "wazuh_agent_status", statuses.get(name, "unknown"))


def process_running_benches_on_server():
	"""Trigger cron job to identify and kill zombie benches on active servers."""
	servers = frappe.get_all("Server", filters={"status": "Active"}, pluck="name")
	for server in servers:
		frappe.enqueue(
			"press.press.doctype.server.server._process_running_benches_on_server",
			server=server,
			job_id=f"zombie-benches:{server}",
			deduplicate=True,
		)


def _process_running_benches_on_server(server: str):
	"""Identify and kill zombie benches on the specified server."""
	from press.press.doctype.bench.bench import identify_and_kill_zombie_benches

	try:
		running_benches = Agent(server).get("/server/running-benches").get("benches", [])
		identify_and_kill_zombie_benches(server, running_benches)
	except Exception as e:
		log_error("Error Processing Running Benches On Server", server=server, exception=e)


get_permission_query_conditions = get_permission_query_conditions_for_doctype("Server")


def get_hostname_abbreviation(hostname):
	hostname_parts = hostname.split("-")

	abbr = hostname_parts[0]

	for part in hostname_parts[1:]:
		if part:
			abbr += part[0]

	return abbr


def is_dedicated_server(server_name):
	if not isinstance(server_name, str):
		frappe.throw("A server name is required and must be text. Please pass a valid server name.")
	is_public = frappe.db.get_value("Server", server_name, "public")
	return not is_public


def get_teams_with_unpaid_invoices_over_threshold():
	from press.press.doctype.site.site import ARCHIVE_AFTER_SUSPEND_DAYS
	from press.press.doctype.team.suspend_sites import SUSPENSION_DAYS

	threshold = frappe.utils.add_days(frappe.utils.getdate(), -(SUSPENSION_DAYS + ARCHIVE_AFTER_SUSPEND_DAYS))

	invoice = frappe.qb.DocType("Invoice")
	team = frappe.qb.DocType("Team")
	server = frappe.qb.DocType("Server")
	db_server = frappe.qb.DocType("Database Server")

	teams = (
		frappe.qb.from_(invoice)
		.inner_join(team)
		.on(invoice.team == team.name)
		.inner_join(server)
		.on(server.team == team.name)
		.inner_join(db_server)
		.on(db_server.team == team.name)
		.where(
			(team.enabled == 1)
			& (team.free_account == 0)
			& (team.name.notin(teams_with_running_extension()))
			& (invoice.status == "Unpaid")
			& (invoice.docstatus < 2)
			& (invoice.type == "Subscription")
			& (invoice.period_end < threshold)
			& ((server.status != "Archived") | (db_server.status != "Archived"))
		)
		.select(invoice.team)
		.distinct()
	).run(as_dict=True)

	return {d.team for d in teams}


def archive_servers_with_unpaid_invoices():  # noqa: C901
	def _archive_server(server):
		try:
			server.archive(reason="Archived due to unpaid invoices")
			frappe.db.commit()
			return True
		except Exception:
			frappe.log_error(title="Server Archival Error")
			frappe.db.rollback()
			return False

	teams = get_teams_with_unpaid_invoices_over_threshold()
	if not teams:
		return

	db_servers_to_skip = []
	servers = frappe.get_all(
		"Server",
		{"status": ("!=", "Archived"), "team": ("in", teams)},
		pluck="name",
	)
	for server in servers:
		# TODO: cleanup to not do so many db calls
		if frappe.db.exists("Site", {"status": ("!=", "Archived"), "server": server}):
			continue

		if frappe.db.exists("Bench", {"status": ("!=", "Archived"), "server": server}):
			continue

		_server = frappe.get_doc("Server", server)
		if not _archive_server(_server):
			continue

		if _server.database_server:
			if not _server.is_unified_server and _server.database_server not in db_servers_to_skip:
				_archive_server(frappe.get_doc("Database Server", _server.database_server))

			db_servers_to_skip.append(_server.database_server)

	# if say db server was left behind for some reason
	database_servers = frappe.get_all(
		"Database Server",
		{
			"name": ("not in", db_servers_to_skip),
			"status": ("!=", "Archived"),
			"team": ("in", teams),
		},
		pluck="name",
	)
	for db_server in database_servers:
		if frappe.db.exists("Server", {"status": ("!=", "Archived"), "database_server": db_server}):
			continue

		_archive_server(frappe.get_doc("Database Server", db_server))


def refresh_new_bench_and_site_server_pool() -> None:
	"""Refresh `use_for_new_benches` and `use_for_new_sites` flags for public clusters
	1. Consider active, public primary servers for each cluster
	2. Fetch available memory and available vCPU for all servers in bulk from Prometheus
	3. Mark the server with most memory for new benches and the one with most vCPU for new sites
	"""
	server_names, servers_by_cluster = _get_public_primary_servers_by_cluster()
	if not server_names:
		return

	memory_map, vcpu_map = _get_public_server_available_resources(server_names)
	if not memory_map and not vcpu_map:
		return

	if memory_map:
		_refresh_bench_pool_and_raise_capacity_incidents(
			server_names=server_names,
			servers_by_cluster=servers_by_cluster,
			memory_map=memory_map,
		)

	if vcpu_map:
		selected_site_servers = {
			_get_server_with_most_resource(cluster_servers, vcpu_map)
			for cluster_servers in servers_by_cluster.values()
			if cluster_servers
		}
		other_servers = list(set(server_names) - selected_site_servers)
		if other_servers:
			frappe.db.set_value(
				"Server",
				{"name": ["in", other_servers]},
				{"use_for_new_sites": 0},
				update_modified=False,
			)
		frappe.db.set_value(
			"Server",
			{"name": ["in", list(selected_site_servers)]},
			{"use_for_new_sites": 1},
			update_modified=False,
		)


def _refresh_bench_pool_and_raise_capacity_incidents(
	server_names: list[str],
	servers_by_cluster: dict[str, list[str]],
	memory_map: dict[str, float],
) -> None:
	minimum_bench_memory_bytes = 300 * 1024 * 1024
	selected_bench_server_by_cluster = {
		cluster: _get_server_with_most_resource(cluster_servers, memory_map)
		for cluster, cluster_servers in servers_by_cluster.items()
		if cluster_servers
	}
	selected_bench_servers = set(selected_bench_server_by_cluster.values())
	other_servers = list(set(server_names) - selected_bench_servers)
	if other_servers:
		frappe.db.set_value(
			"Server",
			{"name": ["in", other_servers]},
			{"use_for_new_benches": 0},
			update_modified=False,
		)
	frappe.db.set_value(
		"Server",
		{"name": ["in", list(selected_bench_servers)]},
		{"use_for_new_benches": 1},
		update_modified=False,
	)

	for cluster, selected_server in selected_bench_server_by_cluster.items():
		available_memory = memory_map.get(selected_server, 0.0)
		if available_memory < minimum_bench_memory_bytes:
			_create_capacity_incident_for_cluster(
				cluster=cluster,
				server=selected_server,
				available_memory_bytes=available_memory,
				minimum_required_memory_bytes=minimum_bench_memory_bytes,
			)


def _latest_prometheus_bytes(datasets: list[dict]) -> int | None:
	"""Return the newest byte value of the first series, or None if there is no sample.

	prometheus_query fills empty time slots with None. The last slot is often
	empty because the query window can end after the newest scrape.
	"""
	if not datasets:
		return None
	value = next((v for v in reversed(datasets[0]["values"]) if v is not None), None)
	return None if value is None else int(value)


def _get_public_primary_servers_by_cluster() -> tuple[list[str], dict[str, list[str]]]:
	servers = frappe.get_all(
		"Server",
		filters={"status": "Active", "is_primary": True, "public": True, "exclude_for_scheduling": False},
		fields=["name", "cluster"],
	)
	server_names = [server.name for server in servers]
	servers_by_cluster: dict[str, list[str]] = {}
	for server in servers:
		servers_by_cluster.setdefault(server.cluster, []).append(server.name)
	return server_names, servers_by_cluster


def _get_server_with_most_resource(server_names: list[str], resource_map: dict[str, float]) -> str:
	return max(
		sorted(server_names),
		key=lambda name: resource_map.get(name, 0.0),
	)


def _get_public_server_available_resources(
	server_names: list[str],
) -> tuple[dict[str, float] | None, dict[str, float] | None]:
	"""Fetch available memory and vCPU for servers from Prometheus"""
	if not server_names:
		return None, None

	monitor_server = frappe.db.get_single_value("Press Settings", "monitor_server")
	if not monitor_server:
		return None, None

	url = f"https://{monitor_server}/prometheus/api/v1/query"
	password = get_decrypted_password("Monitor Server", monitor_server, "grafana_password")
	auth = ("frappe", str(password))

	instance_matcher = "|".join(name.replace(".", "[.]") for name in server_names)

	memory_query = f'avg_over_time(node_memory_MemAvailable_bytes{{instance=~"^({instance_matcher})$", job="node"}}[60m])'
	vcpu_query = f'sum by (instance) (rate(node_cpu_seconds_total{{instance=~"^({instance_matcher})$", job="node", mode="idle"}}[60m]))'

	memory_results = _query_prometheus_vector(memory_query, url, auth)
	vcpu_results = _query_prometheus_vector(vcpu_query, url, auth)

	def _build_server_map(results: list[dict] | None) -> dict[str, float] | None:
		if results is None:
			return None
		server_map: dict[str, float] = {name: 0.0 for name in server_names}
		for result in results:
			instance = result.get("metric", {}).get("instance")
			if not instance or instance not in server_map:
				continue
			with suppress(KeyError, TypeError, ValueError):
				server_map[instance] = float(result["value"][1])
		return server_map

	return _build_server_map(memory_results), _build_server_map(vcpu_results)


def _query_prometheus_vector(query: str, url: str, auth: tuple[str, str]) -> list[dict] | None:
	try:
		response = requests.get(url, params={"query": query}, auth=auth).json()
	except requests.exceptions.RequestException as exc:
		log_error("Public Server Pool Prometheus Query Failed", query=query, exception=exc)
		return None

	if response.get("status") != "success":
		log_error("Public Server Pool Prometheus Query Failed", query=query, response=response)
		return None

	return response.get("data", {}).get("result")


def _create_capacity_incident_for_cluster(
	cluster: str,
	server: str,
	available_memory_bytes: float,
	minimum_required_memory_bytes: int,
) -> None:
	"""Create an incident when selected bench server has insufficient memory capacity"""

	subject = f"Insufficient bench capacity in cluster {cluster}"

	open_incident_exists = frappe.db.exists(
		"Incident",
		{
			"cluster": cluster,
			"server": server,
			"subject": subject,
			"status": ["not in", ["Resolved", "Auto-Resolved", "Press-Resolved"]],
		},
	)
	if open_incident_exists:
		return

	available_memory_mb = round(available_memory_bytes / 1024 / 1024, 2)
	minimum_required_memory_mb = round(minimum_required_memory_bytes / 1024 / 1024, 2)

	description = (
		"Public server pool capacity check detected insufficient memory for new bench placement. "
		f"Selected server: {server}. "
		f"Available memory: {available_memory_mb} MiB. "
		f"Minimum required per bench: {minimum_required_memory_mb} MiB. "
		"Action required: provision a new server in this cluster or increase capacity of existing servers."
	)

	try:
		incident = frappe.get_doc(
			{
				"doctype": "Incident",
				"server": server,
				"cluster": cluster,
				"type": "Server Down",
				"subject": subject,
				"description": description,
			}
		)
		incident.insert(ignore_permissions=True)
	except Exception as exc:
		log_error(
			"Failed to create cluster bench capacity incident",
			cluster=cluster,
			server=server,
			exception=exc,
		)


def restore_configs_after_extend(server: BaseServer, play: AnsiblePlay):
	# A dashboard disk increase runs no press job, so nothing else restores what a full disk truncated
	if play.status == "Success" and server.doctype == "Server":
		server.restore_truncated_configs()
