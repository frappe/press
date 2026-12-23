# Copyright (c) 2025, Frappe and contributors
# For license information, please see license.txt


import datetime
import json
import random
import time
import typing
from dataclasses import dataclass
from enum import Enum

import frappe
import pytz
import requests
from elasticsearch import Elasticsearch
from frappe.core.utils import find
from frappe.model.document import Document
from frappe.utils.password import get_decrypted_password
from prometheus_api_client import MetricRangeDataFrame, PrometheusConnect

from press.exceptions import MonitorServerDown
from press.incident_management.doctype.incident_investigator.utils.incident_pattern_detector import (
	IncidentPatternDetector,
)
from press.runner import Ansible, StepHandler
from press.runner import Status as StepStatus

if typing.TYPE_CHECKING:
	from press.incident_management.doctype.action_step.action_step import ActionStep
	from press.incident_management.doctype.investigation_step.investigation_step import (
		InvestigationStep,
	)
	from press.press.doctype.database_server.database_server import DatabaseServer
	from press.press.doctype.server.server import Server
	from press.press.doctype.virtual_machine.virtual_machine import VirtualMachine


INVESTIGATION_WINDOW = 5  # Use 5m timeframe
DATABASE_RECOVERY_POLL_SECONDS = 30
DATABASE_RECOVERY_TIMEOUT = datetime.timedelta(minutes=10)  # A reboot that takes longer needs a human
REBOOT_CLOCK_MARGIN = datetime.timedelta(minutes=2)  # The reboot step finishes after the reboot starts
# ponytail: stuck Press Jobs stay Running for weeks, so only recent ones pause the actions
RECENT_PRESS_JOB = datetime.timedelta(hours=6)
RESOURCE_CAUSES = ("has_high_cpu_load", "has_high_memory_usage", "has_high_system_load")


class Status(str, Enum):
	PENDING = "Pending"
	INVESTIGATING = "Investigating"
	REACTING = "Reacting"
	COMPLETED = "Completed"


def get_prometheus_client() -> PrometheusConnect:
	"""Get prometheus client"""
	monitor_server = frappe.db.get_single_value("Press Settings", "monitor_server") or "monitor.frappe.cloud"
	password = get_decrypted_password("Monitor Server", monitor_server, "grafana_password")
	return PrometheusConnect(f"https://{monitor_server}/prometheus", auth=("frappe", password))


def get_utc_time(time: datetime.datetime) -> datetime.datetime:
	"""Convert given system time to utc time"""
	system_time_zone = frappe.utils.get_system_timezone()
	return pytz.timezone(system_time_zone).localize(time).astimezone(pytz.utc)


@dataclass
class PrometheusInvestigationHelper:
	"""Helper class to perform prometheus queries"""

	high_system_load_threshold: int
	high_cpu_load_threshold: int
	high_memory_usage_threshold: int
	high_disk_usage_threshold_in_gb: int
	investigation_window_start_time: datetime.datetime
	investigation_window_end_time: datetime.datetime
	prometheus_client: PrometheusConnect = None

	def __post_init__(self):
		if self.prometheus_client is None:
			self.prometheus_client = get_prometheus_client()

	# Define the investigation steps for different servers for prometheus based investigations
	INVESTIGATION_CHECKS: typing.ClassVar = {
		"server_investigation_steps": [
			"has_high_disk_usage",
			"has_high_cpu_load",
			"has_high_memory_usage",
			"has_high_system_load",
		],
		"database_investigation_steps": [
			"has_high_disk_usage",
			"has_high_cpu_load",
			"has_high_memory_usage",
			"has_high_system_load",
			"is_mariadb_down",
		],
	}

	@classmethod
	def load_from_server(
		cls,
		server: str,
		high_cpu_load_threshold: int,
		high_memory_usage_threshold: int,
		high_disk_usage_threshold_in_gb: int,
		investigation_window_start_time: datetime.datetime,
		investigation_window_end_time: datetime.datetime,
	) -> "PrometheusInvestigationHelper":
		"""Initialize PrometheusInvestigationHelper with server-specific thresholds"""
		high_system_load_threshold = (3 * frappe.db.get_value("Virtual Machine", server, "vcpu")) or 4
		return cls(
			high_cpu_load_threshold=high_cpu_load_threshold,
			high_memory_usage_threshold=high_memory_usage_threshold,
			high_disk_usage_threshold_in_gb=high_disk_usage_threshold_in_gb,
			high_system_load_threshold=high_system_load_threshold,
			investigation_window_start_time=investigation_window_start_time,
			investigation_window_end_time=investigation_window_end_time,
		)

	def is_unable_to_investigate(self, step: "InvestigationStep"):
		step.is_unable_to_investigate = True
		step.save()

	def _fetch_with_time_shifts(
		self,
		fetch_fn: typing.Callable,
		shifts: list[int] | int,
		**kwargs,
	):
		"""Fetch range data with retries and shifted time windows in case of missing data"""
		if isinstance(shifts, int):
			shifts = [shifts]

		if 0 not in shifts:
			shifts.insert(0, 0)  # Ensure we check the original window first

		# Return the first metric data found, or None if no data is found
		for shift in shifts:
			shifted_start_time = get_utc_time(
				self.investigation_window_start_time - datetime.timedelta(minutes=shift)
			)
			shifted_end_time = get_utc_time(
				self.investigation_window_end_time - datetime.timedelta(minutes=shift)
			)
			metric_data = fetch_fn(
				start_time=shifted_start_time,
				end_time=shifted_end_time,
				**kwargs,
			)
			if metric_data:
				return metric_data

		return None

	def has_high_system_load(self, instance: str, step: "InvestigationStep"):
		"""Check system load during investigation window"""
		assert self.investigation_window_start_time and self.investigation_window_end_time, (
			"Investigation window not set"
		)

		metric_data = self._fetch_with_time_shifts(
			fetch_fn=self.prometheus_client.get_metric_range_data,
			shifts=[2, 5],
			metric_name="node_load5",
			label_config={"instance": instance, "job": "node"},
			chunk_size=(self.investigation_window_end_time - self.investigation_window_start_time),
		)

		if not metric_data:
			self.is_unable_to_investigate(step)
			return

		metric_data = MetricRangeDataFrame(metric_data, ts_as_datetime=False)
		step.is_likely_cause = float(metric_data.value.mean()) > self.high_system_load_threshold
		step.save()

	def has_high_cpu_load(self, instance: str, step: "InvestigationStep"):
		"""Check high CPU rate during window"""
		query = f'node_cpu_seconds_total{{instance="{instance}",mode="idle"}}'
		assert self.investigation_window_start_time and self.investigation_window_end_time, (
			"Investigation window not set"
		)

		metric_data = self._fetch_with_time_shifts(
			fetch_fn=self.prometheus_client.custom_query_range, shifts=[2, 5], query=query, step="1m"
		)

		if not metric_data or len(metric_data[0]["values"]) < 2:
			self.is_unable_to_investigate(step)
			return

		values = metric_data[0]["values"]
		cpu_idle_rate = (float(values[-1][1]) - float(values[0][1])) / (
			self.investigation_window_end_time - self.investigation_window_start_time
		).total_seconds()
		cpu_busy_percentage = (1 - cpu_idle_rate) * 100

		step.is_likely_cause = cpu_busy_percentage > self.high_cpu_load_threshold
		step.save()

	def has_high_memory_usage(self, instance: str, step: "InvestigationStep"):
		"Determined high memory usage over a period of investigation window"
		query = f"""
				(
					1 - (
						node_memory_MemAvailable_bytes{{instance="{instance}"}}
						/
						node_memory_MemTotal_bytes{{instance="{instance}"}}
					)
				) * 100
				"""

		metric_data = self._fetch_with_time_shifts(
			fetch_fn=self.prometheus_client.custom_query_range,
			shifts=[2, 5],
			query=query,
			step="1m",
		)

		if not metric_data:
			self.is_unable_to_investigate(step)
			return

		metric_data = MetricRangeDataFrame(metric_data, ts_as_datetime=False)
		step.is_likely_cause = float(metric_data.value.mean()) > self.high_memory_usage_threshold
		step.save()

	def has_high_disk_usage(self, instance: str, step: "InvestigationStep"):
		"""Determined if disk is full"""
		is_unreachable = True
		mountpoints = {"/": False, "/opt/volumes/benches": False, "/opt/volumes/mariadb": False}
		virtual_machine: VirtualMachine = frappe.get_cached_doc("Virtual Machine", instance)

		for mountpoint in mountpoints:
			query = f"""node_filesystem_avail_bytes{{instance="{instance}", job="node", mountpoint="{mountpoint}"}}"""
			metric_data = self.prometheus_client.get_current_metric_value(query)
			if metric_data:
				is_unreachable = False  # We need to get metric from at least one mountpoint
				free_space = float(metric_data[0]["value"][-1]) / 1024**3
				mountpoints[mountpoint] = free_space < self.high_disk_usage_threshold_in_gb

		if is_unreachable:
			self.is_unable_to_investigate(step)
			return None

		# We care about non-root mountpoints being full in case of machines without data volumes
		# If there is no data volume then we consider root mountpoint only
		step.is_likely_cause = (
			any([mp for mp, is_full in mountpoints.items() if is_full and mp != "/"])
			if virtual_machine.has_data_volume
			else mountpoints["/"]
		)
		step.save()

		return mountpoints

	def is_mariadb_down(self, instance: str, step: "InvestigationStep"):
		"""Check if MariaDB is down"""
		query = f'mysql_up{{instance="{instance}",job="mariadb"}}'
		metric_data = self.prometheus_client.get_current_metric_value(query)

		if not metric_data:
			self.is_unable_to_investigate(step)
			return

		step.is_likely_cause = float(metric_data[0]["value"][-1]) == 0
		step.save()

	def are_sites_on_proxy_down(self, instance: str, step: "InvestigationStep"):
		"""Randomly sample and ping 10% of sites on proxy"""

		def ping(url: str) -> int:
			try:
				return requests.get(f"https://{url}/api/method/ping", timeout=5).status_code
			except Exception:
				return 502

		Site = frappe.qb.DocType("Site")
		Server = frappe.qb.DocType("Server")

		sites = (
			frappe.qb.from_(Site)
			.select(Site.name)
			.join(Server)
			.on(Site.server == Server.name)
			.where(Server.proxy_server == instance)
			.where(Site.status == "Active")
			.run(pluck=True)
		)
		sample_size = max(1, int(len(sites) * 0.10))

		try:
			sampled_sites = random.sample(sites, sample_size)
		except ValueError:
			self.is_unable_to_investigate(step)
			return

		ping_results = [ping(site) for site in sampled_sites]

		step.is_likely_cause = all(status != 200 for status in ping_results)
		step.save()

	def _get_bench_memory_usage(self, instance: str) -> dict[str, float] | None:
		"""Get the average memory usage over the investigation window."""
		benches = frappe.db.get_all(
			"Bench",
			fields=["name"],
			filters={"server": instance, "status": "Active"},
			pluck="name",
		)
		benches = "|".join(benches)
		total_seconds = int(
			(self.investigation_window_end_time - self.investigation_window_start_time).total_seconds()
		)
		query = f'''
			sum by (name) (
				avg_over_time(
					container_memory_usage_bytes{{job="cadvisor", name=~"{benches}"}}
					[
						{total_seconds}s
					]
				) / 1024 / 1024 / 1024
			)
		'''
		metric_data = self.prometheus_client.custom_query(
			query=query
		)  # Don't want rolling averages (step="1m")
		if not metric_data:
			return None

		return {item["metric"]["name"]: float(item["value"][1]) for item in metric_data}


class DatabaseInvestigationActions:
	def __init__(
		self,
		investigator: "IncidentInvestigator",
	):
		self.investigator = investigator

	def capture_process_list(self, step: "ActionStep"):
		"""Try to capture process list on database server"""
		step.status = StepStatus.Running
		step.save()

		database_server = frappe.db.get_value("Server", self.investigator.server, "database_server")
		database_server_doc: DatabaseServer = frappe.get_cached_doc("Database Server", database_server)

		try:
			ansible = Ansible(
				playbook="capture_process_list.yml",
				server=database_server_doc,
				user=database_server_doc._ssh_user(),
				port=database_server_doc._ssh_port(),
				variables={"timeout": 10},  # Try this for 10 seconds
			)
			self.investigator.handle_ansible_play(step, ansible)
		except Exception as e:
			self.investigator._fail_ansible_step(step, ansible, e)
			# Don't raise here since it might fail due to timeout or CPU freeze

	def initiate_database_reboot(self, step: "ActionStep"):
		"""Reboot database server in case of unreachable/missing metrics"""
		step.status = StepStatus.Running
		step.save()

		database_server = frappe.db.get_value("Server", self.investigator.server, "database_server")
		virtual_machine = frappe.db.get_value("Database Server", database_server, "virtual_machine")
		provider = frappe.db.get_value("Virtual Machine", virtual_machine, "cloud_provider")

		virtual_machine_doc: VirtualMachine = frappe.get_cached_doc("Virtual Machine", virtual_machine)
		try:
			if provider == "AWS EC2":
				virtual_machine_doc.reboot_with_serial_console()
			else:
				virtual_machine_doc.reboot()
			step.status = StepStatus.Success
			step.finished_at = frappe.utils.now_datetime()
		except Exception as e:
			step.status = StepStatus.Failure
			step.output = str(e)

		step.save()

	def wait_for_database(self, step: "ActionStep"):
		"""Wait for MariaDB to come back after the reboot"""
		reboot = self._action_step(self.initiate_database_reboot)
		if reboot.status == StepStatus.Failure:
			step.status = StepStatus.Failure
			step.output = "The reboot failed, so MariaDB will not come back"
			step.save()
			return
		if not reboot.finished_at:  # Rebooted before this field existed, so the wait has no start
			step.status = StepStatus.Failure
			step.output = "The time of the reboot is not known, so the wait cannot end"
			step.save()
			return

		time.sleep(DATABASE_RECOVERY_POLL_SECONDS)
		step.is_waiting = True
		step.attempt = (step.attempt or 0) + 1
		step.status = StepStatus.Running
		if self._database_is_back_since(reboot.finished_at):
			step.status = StepStatus.Success
		elif frappe.utils.now_datetime() - reboot.finished_at > DATABASE_RECOVERY_TIMEOUT:
			step.status = StepStatus.Failure
			step.output = "MariaDB did not come back within the wait time"
		step.save()

	def _database_is_back_since(self, rebooted_at: datetime.datetime) -> bool:
		# A mysql_up of 1 can be from the scrape before the reboot, so also ask for a new boot
		from press.api.server import prometheus_instant_value

		database_server = self._database_server()
		try:
			booted_at = prometheus_instant_value(
				f'node_boot_time_seconds{{instance="{database_server.virtual_machine}",job="node"}}'
			)
		except MonitorServerDown:
			return False  # Keep waiting, so the timeout calls a human at once
		earliest_boot = get_utc_time(rebooted_at) - REBOOT_CLOCK_MARGIN
		return (
			booted_at is not None
			and booted_at > earliest_boot.timestamp()
			and database_server.is_mariadb_up()
		)

	def _action_step(self, method: typing.Callable) -> "frappe._dict":
		# The investigator copy held here is from before the steps ran, so read the step fresh
		return frappe.db.get_value(
			"Action Step",
			{"parent": self.investigator.name, "method_name": method.__name__},
			["status", "finished_at"],
			as_dict=True,
		)

	def _database_server(self) -> "DatabaseServer":
		database_server = frappe.db.get_value("Server", self.investigator.server, "database_server")
		return frappe.get_cached_doc("Database Server", database_server)

	def restart_benches(self, step: "ActionStep"):
		"""Restart benches to establish connection after reboot"""
		wait = self._action_step(self.wait_for_database)
		if wait and wait.status == StepStatus.Failure:
			step.status = StepStatus.Skipped
			step.output = "MariaDB is not back, so the benches cannot connect"
			step.save()
			return

		step.status = StepStatus.Running
		step.save()

		server: Server = frappe.get_cached_doc("Server", self.investigator.server)
		benches = frappe.get_all("Bench", {"server": server.name, "status": "Active"}, pluck="name")

		try:
			ansible = Ansible(
				playbook="start_benches.yml",
				server=server,
				user=server._ssh_user(),
				port=server._ssh_port(),
				variables={"benches": " ".join(benches)},
			)
			self.investigator.handle_ansible_play(step, ansible)
		except Exception as e:
			self.investigator._fail_ansible_step(step, ansible, e)

	def add_database_server_investigation_actions(self):
		"""
		In case of database incidents we do the following
			- Unreachable or missing metrics from promethues results in a database server reboot
			- Busy resources or a down MariaDB result in a reboot post a process list capture.
		Benches restart only after MariaDB is back, so that they reconnect to a running database.
		"""
		if self._all_database_metrics_missing():
			actions = [self.initiate_database_reboot]  # Without metrics, a wait for MariaDB cannot end
		elif self._needs_reboot():
			actions = self._reboot_actions()
		else:
			actions = []

		for step in self.investigator.get_steps(actions):
			self.investigator.append("action_steps", step)
		self.investigator.save()

	def _all_database_metrics_missing(self) -> bool:
		not_resource_checks = (
			PrometheusInvestigationHelper.has_high_disk_usage.__name__,
			PrometheusInvestigationHelper.is_mariadb_down.__name__,
		)
		steps = self.investigator.database_investigation_steps
		return all(step.is_unable_to_investigate for step in steps if step.method not in not_resource_checks)

	def _needs_reboot(self) -> bool:
		causes = set(self.investigator.likely_causes["database"])
		if causes.intersection(RESOURCE_CAUSES):
			return True
		# A full disk keeps MariaDB down after a reboot too
		return (
			PrometheusInvestigationHelper.is_mariadb_down.__name__ in causes
			and PrometheusInvestigationHelper.has_high_disk_usage.__name__ not in causes
		)

	def _reboot_actions(self) -> list[typing.Callable]:
		mariadb_check = find(
			self.investigator.database_investigation_steps,
			lambda s: s.method == PrometheusInvestigationHelper.is_mariadb_down.__name__,
		)
		if mariadb_check.is_unable_to_investigate:  # Without mysql_up, a wait for MariaDB cannot end
			return [self.capture_process_list, self.initiate_database_reboot, self.restart_benches]
		return [
			self.capture_process_list,
			self.initiate_database_reboot,
			self.wait_for_database,
			self.restart_benches,
		]


class AppServerInvestigationActions:
	def __init__(self, investigator: "IncidentInvestigator"):
		self.investigator = investigator

	# The following might look like investigations but they are more of actions taken to gather more data
	# And assertain our responsibility boundaries
	def get_bench_memory_usage_data(self, step: "ActionStep"):
		"""Get memory usage data and do something with it"""
		step.status = StepStatus.Running
		step.save()

		memory_usage_data = self.investigator.prometheus_investigation_helper._get_bench_memory_usage(
			instance=self.investigator.server
		)

		if memory_usage_data is None:
			step.status = StepStatus.Failure
			step.save()
			return

		server_doc: Server = frappe.get_doc("Server", self.investigator.server)
		memory_pressure_due_to_benches = (sum(memory_usage_data.values()) / server_doc.real_ram) * 100

		step.output = json.dumps(
			{
				"memory_usage_data": memory_usage_data,
				"memory_pressure_due_to_benches": memory_pressure_due_to_benches,
			},
			indent=2,
		)
		step.status = StepStatus.Success
		step.save()

	def get_oom_kill_events(self, step: "ActionStep"):
		"""Get OOM kill events data"""
		step.status = StepStatus.Running
		step.save()

		# Mypy won't be happy otherwise
		assert (
			self.investigator.investigation_window_start_time
			and self.investigator.investigation_window_end_time
		), "Investigation window not set"

		log_server = frappe.db.get_single_value("Press Settings", "log_server")

		if not log_server:
			step.status = StepStatus.Failure
			step.output = "Unable to fetch OOM kill events since log server is not configured"
			step.save()
			return

		password = get_decrypted_password("Log Server", log_server, "kibana_password")

		es = Elasticsearch(
			f"https://{log_server}/elasticsearch", basic_auth=("frappe", password), request_timeout=120
		)

		instance = frappe.get_value("Server", self.investigator.server, "virtual_machine")
		start_time = (
			get_utc_time(
				frappe.utils.add_to_date(
					self.investigator.investigation_window_start_time, minutes=-INVESTIGATION_WINDOW * 6
				)
			)
			.isoformat()
			.replace("+00:00", "Z")
		)  # We are looking at a larger window since we want to capture any OOM events leading up to the incident (30m?)
		end_time = (
			get_utc_time(self.investigator.investigation_window_end_time).isoformat().replace("+00:00", "Z")
		)

		query = {
			"size": 1000,
			"_source": ["@timestamp", "message", "process.pid", "process.name", "host.name"],
			"query": {
				"bool": {
					"filter": [
						{"term": {"process.name": "earlyoom"}},
						{"term": {"host.name": instance}},
						{"range": {"@timestamp": {"gte": start_time, "lte": end_time}}},
					]
				}
			},
			"sort": [{"@timestamp": {"order": "asc"}}],
		}

		try:
			response = es.search(index="filebeat-*", body=query)
		except Exception:
			step.status = StepStatus.Failure
			step.output = "Unable to fetch OOM kill events from Elasticsearch"
			step.save()
			return

		oom_events = [hit["_source"] for hit in response["hits"]["hits"]]

		if not oom_events:
			step.status = StepStatus.Failure
			step.output = "No OOM kill events found in the investigation window"
			step.save()
			return

		for event in oom_events:
			if "killing process" in event["message"] or "low memory" in event["message"]:
				timestamped_message = f"{event['@timestamp']}: {event['message']}"
				step.output = (
					timestamped_message if not step.output else step.output + "\n" + timestamped_message
				)

		step.status = StepStatus.Success
		step.save()

	def get_recent_agent_jobs(self, step: "ActionStep"):
		"""Get agent jobs running during in the larger investigation window"""
		# This again is a data gathering step we need to do something with this as well later on?
		step.status = StepStatus.Running
		step.save()

		# Looking at a larger window here as well since we want to capture any jobs leading up to the incident which might have caused resource contention (30m?)
		start_time = frappe.utils.add_to_date(self.investigator.investigation_window_start_time, minutes=-30)
		end_time = self.investigator.investigation_window_end_time

		agent_jobs_on_server = frappe.db.get_all(
			"Agent Job",
			["name", "job_type", "status", "creation", "duration"],
			{
				"server": self.investigator.server,
				"creation": [
					"between",
					(start_time, end_time),
				],
			},
			order_by="creation desc",
		)
		step.output = (
			json.dumps(agent_jobs_on_server, default=str, indent=2)
			if agent_jobs_on_server
			else "No agent jobs found in the investigation window"
		)
		step.status = StepStatus.Success
		step.save()

	def add_app_server_investigation_actions(self):
		"""In case of app server incidents we do the following
		- Memory or CPU spikes
			- Inform customers directly of application server issues, with upgrade options.
			- Not a lot can be done here?

		- Disk issues
			Addressed by common actions

		"""
		resource_causes = {
			PrometheusInvestigationHelper.has_high_cpu_load.__name__,
			PrometheusInvestigationHelper.has_high_memory_usage.__name__,
			PrometheusInvestigationHelper.has_high_system_load.__name__,
		}

		app_server_likely_causes = set(self.investigator.likely_causes["server"])

		if app_server_likely_causes and app_server_likely_causes.intersection(resource_causes):
			for step in self.investigator.get_steps(
				[
					self.get_bench_memory_usage_data,
					self.get_oom_kill_events,
					self.get_recent_agent_jobs,
				]
			):
				self.investigator.append("action_steps", step)

		self.investigator.save()


class CommonInvestigationActions:
	def __init__(self, investigator: "IncidentInvestigator"):
		self.investigator = investigator

	def add_common_investigation_actions(self):
		"""Mute incidents in case of common causes like high disk issue on either app and database
		server, and ensure that this is the only cause and nothing else was found to be a likely cause.
		"""
		...


class IncidentInvestigator(Document, StepHandler):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from press.incident_management.doctype.action_step.action_step import ActionStep
		from press.incident_management.doctype.investigation_step.investigation_step import InvestigationStep

		action_steps: DF.Table[ActionStep]
		cool_off_period: DF.Float
		database_investigation_steps: DF.Table[InvestigationStep]
		high_cpu_load_threshold: DF.Int
		high_disk_usage_threshold_in_gb: DF.Int
		high_memory_usage_threshold: DF.Int
		high_system_load_threshold: DF.Int
		incident: DF.Link | None
		investigation_findings: DF.JSON | None
		investigation_window_end_time: DF.Datetime | None
		investigation_window_start_time: DF.Datetime | None
		proxy_investigation_steps: DF.Table[InvestigationStep]
		server: DF.Link | None
		server_investigation_steps: DF.Table[InvestigationStep]
		status: DF.Literal["Pending", "Investigating", "Reacting", "Completed"]
	# end: auto-generated types

	def set_status(self, status: str):
		"Set/Update investigation status"
		self.status = status
		self.save()

	def add_investigation_findings(self, step: "ActionStep"):
		"""Add investigation findings from each step"""
		step.status = StepStatus.Running
		step.save()

		findings = []
		is_unified_server = frappe.db.get_value("Server", self.server, "is_unified_server")
		investigation_steps = (
			self.server_investigation_steps
			if is_unified_server
			else self.server_investigation_steps + self.database_investigation_steps
		)

		for investigation_step in investigation_steps:
			step_type = "Server" if investigation_step in self.server_investigation_steps else "Database"
			findings.append(
				{
					"step_type": step_type,
					"step_name": investigation_step.step_name,
					"method": investigation_step.method,
					"is_likely_cause": bool(investigation_step.is_likely_cause),
					"is_unable_to_investigate": bool(investigation_step.is_unable_to_investigate),
				}
			)

		frappe.db.set_value(
			self.doctype,
			self.name,
			"investigation_findings",
			json.dumps(findings, indent=2),
		)

		step.status = StepStatus.Success
		step.save()

	@property
	def database_did_not_recover(self) -> bool:
		"""Whether the wait for MariaDB after the reboot ended in failure"""
		wait_for_database = DatabaseInvestigationActions.wait_for_database.__name__
		step = find(self.action_steps, lambda s: s.method_name == wait_for_database)
		return bool(step and step.status == StepStatus.Failure)

	### Some helper methods for initiating investigation steps
	@property
	def likely_causes(self):
		"""Return likely causes for database and server from investigation"""
		return {
			"database": [step.method for step in self.database_investigation_steps if step.is_likely_cause],
			"server": [step.method for step in self.server_investigation_steps if step.is_likely_cause],
			"proxy": [step.method for step in self.proxy_investigation_steps if step.is_likely_cause],
		}

	def is_cluster_spam(self) -> bool:
		"""Check if another server in the same cluster has been effected"""
		Server = frappe.qb.DocType("Server")
		Investigator = frappe.qb.DocType("Incident Investigator")
		incident_cluster = frappe.db.get_value("Server", self.server, "cluster")

		# Getting the last reported incident on the cluster created in the last minute
		return bool(
			frappe.qb.from_(Investigator)
			.join(Server)
			.on(Server.name == Investigator.server)
			.select(Investigator.name)
			.where(Server.cluster == incident_cluster)
			.where(Investigator.creation[frappe.utils.add_to_date(minutes=-1) : frappe.utils.now()])
			.run(pluck=True)
		)

	def is_disk_resize_running(self) -> bool:
		"""A resize stops services and copies data, so it looks like an incident. A reboot kills the copy."""
		database_server = frappe.db.get_value("Server", self.server, "database_server")
		virtual_machines = [
			frappe.db.get_value("Server", self.server, "virtual_machine"),
			frappe.db.get_value("Database Server", database_server, "virtual_machine"),
		]
		return bool(
			frappe.db.exists(
				"Virtual Disk Resize", {"virtual_machine": ("in", virtual_machines), "status": "Running"}
			)
		)

	def is_press_job_running(self) -> bool:
		"""Jobs like Snapshot Disk and Resize Server stop MariaDB on purpose. A reboot breaks the job."""
		database_server = frappe.db.get_value("Server", self.server, "database_server")
		return bool(
			frappe.db.exists(
				"Press Job",
				{
					"server": ("in", [self.server, database_server]),
					"status": ("in", ["Pending", "Running"]),
					"creation": (">", frappe.utils.now_datetime() - RECENT_PRESS_JOB),
				},
			)
		)

	def add_investigation_steps(self):
		"""Add Investigation steps for [f/m/n] server"""
		for step_key, methods in PrometheusInvestigationHelper.INVESTIGATION_CHECKS.items():
			for method in methods:
				step_name = getattr(PrometheusInvestigationHelper, method).__doc__
				self.append(
					step_key,
					{
						"step_name": step_name,
						"method": method,
						"is_likely_cause": False,
						"is_unable_to_investigate": False,
					},
				)

	def before_insert(self):
		"""
		Do not trigger investigation on the same server if cool off period has not passed
		Do not trigger investigation on self hosted servers
		Do not trigger investigation if same cluster spams
		"""
		if frappe.get_value("Server", self.server, "is_self_hosted"):
			frappe.throw(
				f"Ignoring investigation for self hosted server {self.server}", frappe.ValidationError
			)

		if self.is_cluster_spam():
			cluster = frappe.db.get_value("Server", self.server, "cluster")
			frappe.throw(
				f"Investigation for {cluster} is in a cool off period",
				frappe.ValidationError,
			)

		last_created_investigation = frappe.get_value(
			"Incident Investigator", {"server": self.server}, "creation"
		)

		if not last_created_investigation:
			return

		time_since_last_investigation: datetime.timedelta = (
			frappe.utils.now_datetime() - last_created_investigation
		)
		if time_since_last_investigation.total_seconds() < self.cool_off_period:
			frappe.throw(
				f"Investigation for {self.server} is in a cool off period",
				frappe.ValidationError,
			)

	def after_insert(self):
		self.investigation_window_start_time = frappe.utils.add_to_date(
			frappe.utils.now_datetime(), minutes=-INVESTIGATION_WINDOW
		)
		self.investigation_window_end_time = frappe.utils.now_datetime()

		# For unified servers we set memory threshold to 80% (based on incidents data)
		self.high_memory_usage_threshold = (
			85
			if frappe.db.get_value("Server", self.server, "is_unified_server")
			else self.high_memory_usage_threshold
		)

		self.add_investigation_steps()
		self.action_steps = []  # Ensure no action steps are already set
		self.status = Status.INVESTIGATING
		self.save()

		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"investigate",
			queue="long",
			enqueue_after_commit=True,
		)

	def investigate(self):
		"""Main method to execute investigation steps in order"""
		virtual_machine = frappe.get_value("Server", self.server, "virtual_machine")
		self.prometheus_investigation_helper = PrometheusInvestigationHelper.load_from_server(
			server=virtual_machine,
			high_cpu_load_threshold=self.high_cpu_load_threshold,
			high_memory_usage_threshold=self.high_memory_usage_threshold,
			high_disk_usage_threshold_in_gb=self.high_disk_usage_threshold_in_gb,
			investigation_window_start_time=self.investigation_window_start_time,
			investigation_window_end_time=self.investigation_window_end_time,
		)

		for step_key, methods in PrometheusInvestigationHelper.INVESTIGATION_CHECKS.items():
			for method in methods:
				investigation_method = getattr(self.prometheus_investigation_helper, method)
				if step_key == "server_investigation_steps":
					investigation_method(
						instance=virtual_machine,
						step=find(self.server_investigation_steps, lambda s: s.method == method),
					)
				elif step_key == "database_investigation_steps":
					database_server = frappe.db.get_value("Server", self.server, "database_server")
					database_virtual_machine = frappe.db.get_value(
						"Database Server", database_server, "virtual_machine"
					)
					investigation_method(
						instance=database_virtual_machine,
						step=find(self.database_investigation_steps, lambda s: s.method == method),
					)
				elif step_key == "proxy_investigation_steps":
					proxy_server = frappe.db.get_value("Server", self.server, "proxy_server")
					proxy_virtual_machine = frappe.db.get_value("Server", proxy_server, "virtual_machine")
					investigation_method(
						instance=proxy_virtual_machine,
						step=find(self.proxy_investigation_steps, lambda s: s.method == method),
					)

		self.post_investigation()

	def post_investigation(self):
		"""Perform post-investigation actions"""
		database_investigation_actions = DatabaseInvestigationActions(self)
		database_investigation_actions.add_database_server_investigation_actions()

		app_server_investigation_actions = AppServerInvestigationActions(self)
		app_server_investigation_actions.add_app_server_investigation_actions()

		execute_action_steps = frappe.db.get_single_value(
			"Press Settings", "execute_incident_action", cache=True
		)
		stop_incident_actions = (
			frappe.db.get_value("Server", self.server, "stop_incident_actions")
			or self.is_disk_resize_running()
			or self.is_press_job_running()
		)

		pattern_detector = IncidentPatternDetector(self)

		if self.action_steps and execute_action_steps and not stop_incident_actions:
			for terminal_step in self.get_steps(
				[self.add_investigation_findings, pattern_detector.detect_patterns]
			):
				self.append("action_steps", terminal_step)

			self.save()

			frappe.enqueue_doc(
				self.doctype,
				self.name,
				"_execute_steps",
				method_objects=[
					database_investigation_actions,
					app_server_investigation_actions,
					pattern_detector,
				],
				start_status=Status.REACTING,
				success_status=Status.COMPLETED,
				failure_status=Status.COMPLETED,  # We mark any failed step also as completed investigation
				steps=self.action_steps,
				queue="long",
				at_front=True,
				enqueue_after_commit=True,
			)

		if not execute_action_steps or not self.action_steps or stop_incident_actions:
			self.set_status(Status.COMPLETED)

	@frappe.whitelist()
	def start_investigation(self):
		if self.status == "Pending" or self.status == "Completed":
			self.action_steps = []
			self.save()
			frappe.enqueue_doc(self.doctype, self.name, "investigate", queue="long")
