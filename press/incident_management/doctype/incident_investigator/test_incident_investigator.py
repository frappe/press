# Copyright (c) 2025, Frappe and Contributors
# See license.txt


import re
import time
import typing
from contextlib import contextmanager
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from prometheus_api_client import PrometheusConnect

from press.exceptions import MonitorServerDown
from press.incident_management.doctype.incident_investigator.incident_investigator import (
	DatabaseInvestigationActions,
	IncidentInvestigator,
)
from press.incident_management.doctype.incident_investigator.utils.incident_pattern_detector import (
	IncidentPatternDetector,
)
from press.incident_management.doctype.incident_pattern.incident_pattern import (
	IncidentPattern,
)
from press.press.doctype.database_server.database_server import DatabaseServer
from press.press.doctype.incident.incident import Incident
from press.press.doctype.server.test_server import (
	create_test_database_server,
	create_test_proxy_server,
	create_test_server,
)
from press.press.doctype.virtual_machine.test_virtual_machine import (
	create_test_virtual_machine,
)
from press.press.doctype.virtual_machine.virtual_machine import VirtualMachine
from press.utils.test import foreground_enqueue_doc

if typing.TYPE_CHECKING:
	from collections.abc import Callable

	from press.incident_management.doctype.action_step.action_step import ActionStep


class MockStep(frappe._dict):
	def save(self):
		pass


def create_test_incident(server: str = "f1-mumbai.frappe.cloud") -> Incident:
	return frappe.get_doc({"doctype": "Incident", "alertname": "Test Alert", "server": server}).insert()


def get_mock_prometheus_client() -> PrometheusConnect:
	monitor_server = "monitor.frappe.cloud"
	password = frappe.mock("password")
	return PrometheusConnect(url=f"https://{monitor_server}/prometheus", auth=("frappe", password))


def mock_prometheus_connection(*args, **kwargs):
	return None


def mock_disk_usage(is_high: bool = False, mountpoint: str = "/opt/volumes/benches"):
	def wrapper(*args, **kwargs):
		return [
			{
				"metric": {
					"__name__": "node_filesystem_avail_bytes",
					"cluster": "Mumbai",
					"device": "/dev/nvme1n1p1",
					"fstype": "ext4",
					"instance": "f1-mumbai.frappe.cloud",
					"job": "node",
					"mountpoint": mountpoint,
				},
				"value": [1755018815.605, "383623069" if is_high else "38362306900"],
			}
		]

	return wrapper


def booted_after_reboot() -> float:
	return time.time() + 60


def booted_before_reboot() -> float:
	return time.time() - 24 * 60 * 60


def mock_mariadb_up(is_up: bool | None, disk_full: bool = False):
	"""mysql_up reads 1, 0, or nothing for None; other queries get the disk mock"""
	disk_usage = mock_disk_usage(is_high=disk_full)

	def wrapper(*args, **kwargs):
		query = args[-1]  # Patched onto the class, so the client comes first
		if "mysql_up" in query and is_up is None:
			return []
		if "mysql_up" in query:
			return [{"metric": {"__name__": "mysql_up"}, "value": [1755018815.605, "1" if is_up else "0"]}]
		return disk_usage(*args, **kwargs)

	return wrapper


def unreachable_metrics():
	def wrapper(*args, **kwargs):
		return []

	return wrapper


def mock_memory_usage(is_high: bool = False):
	def wrapper(*args, **kwargs):
		return [
			{
				"metric": {"cluster": "Mumbai", "instance": "f1-mumbai.frappe.cloud", "job": "node"},
				"values": [
					[1754985451, "95.2898590348854" if is_high else "25.2898590348854"],
					[1754985511, "95.4377568478028" if is_high else "25.4377568478028"],
					[1754985571, "95.52556306561247" if is_high else "25.52556306561247"],
					[1754985631, "95.36888264068959" if is_high else "25.36888264068959"],
					[1754985691, "95.46091957826147" if is_high else "25.46091957826147"],
					[1754985751, "95.56957190519466" if is_high else "25.56957190519466"],
				],
			}
		]

	return wrapper()


def mock_system_load(is_high: bool = False):
	def wrapper(*args, **kwargs):
		return [
			{
				"metric": {
					"__name__": "node_load5",
					"cluster": "Mumbai",
					"instance": "f1-mumbai.frappe.cloud",
					"job": "node",
				},
				"values": [
					[1754985464.335, "13.95" if is_high else "3.95"],
					[1754985524.335, "13.17" if is_high else "3.17"],
					[1754985584.335, "13.8" if is_high else "3.8"],
					[1754985644.335, "13.63" if is_high else "3.63"],
					[1754985704.335, "13.01" if is_high else "3.01"],
				],
			}
		]

	return wrapper


def mock_cpu_usage(is_high: bool = False):
	def wrapper(*args, **kwargs):
		return [
			{
				"metric": {
					"__name__": "node_cpu_seconds_total",
					"cluster": "Mumbai",
					"cpu": "0",
					"instance": "f1-mumbai.frappe.cloud",
					"job": "node",
					"mode": "idle",
				},
				"values": [
					[1754985451, "1191266.01" if is_high else "111166.01"],
					[1754985751, "1191276.85"],
				],
			},
			{
				"metric": {
					"__name__": "node_cpu_seconds_total",
					"cluster": "Mumbai",
					"cpu": "3",
					"instance": "f1-mumbai.frappe.cloud",
					"job": "node",
					"mode": "idle",
				},
				"values": [[1754985451, "1204578.51"], [1754985751, "1204669.69"]],
			},
		]

	return wrapper()


def get_instance_type(query: str):
	found = re.search(r'instance="([^"]+)"', query)
	if found:
		return "database" if found.group(1).startswith("m") else "server"
	return "server"


def decide_server_specific_high(
	query: str, is_high: bool, only_for_database: bool, only_for_server: bool, func: "Callable"
):
	instance_type = get_instance_type(query)
	if instance_type == "server" and only_for_database:
		return func(is_high=not is_high)
	if instance_type == "database" and only_for_database:
		return func(is_high=is_high)
	if instance_type == "database" and only_for_server:
		return func(is_high=not is_high)
	if instance_type == "server" and only_for_server:
		return func(is_high=is_high)

	return func(is_high=is_high)


def make_custom_query_range_side_effect(
	is_high: bool = False, only_for_database: bool = False, only_for_server: bool = False
):
	def custom_query_range_side_effect(*args, **kwargs):
		query = kwargs.get("query")
		if "node_memory_MemAvailable_bytes" in query:
			return decide_server_specific_high(
				query, is_high, only_for_database, only_for_server, mock_memory_usage
			)

		if "node_cpu_seconds_total" in query:
			return decide_server_specific_high(
				query, is_high, only_for_database, only_for_server, mock_cpu_usage
			)

		return []

	return custom_query_range_side_effect


@patch(
	"press.incident_management.doctype.incident_investigator.incident_investigator.get_prometheus_client",
	get_mock_prometheus_client,
)
@patch.object(PrometheusConnect, "__init__", new=mock_prometheus_connection)
@patch.object(Incident, "identify_affected_resource", Mock())
@patch.object(Incident, "identify_problem", Mock())
@patch.object(Incident, "take_grafana_screenshots", Mock())
@patch.object(VirtualMachine, "reboot_with_serial_console", Mock())
@patch(
	"press.incident_management.doctype.incident_investigator.incident_investigator.frappe.db.commit", Mock()
)
@patch("press.incident_management.doctype.incident_investigator.incident_investigator.time.sleep", Mock())
@patch.object(DatabaseServer, "is_mariadb_up", Mock(return_value=True))
@patch("press.api.server.prometheus_instant_value", Mock(side_effect=lambda query: booted_after_reboot()))
class TestIncidentInvestigator(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		cls.database_server = create_test_database_server()
		cls.proxy_server = create_test_proxy_server()
		cls.server = create_test_server(
			proxy_server=cls.proxy_server.name, database_server=cls.database_server.name
		)
		cls.virtual_machine = create_test_virtual_machine()
		cls.server.virtual_machine = cls.virtual_machine.name
		cls.server.save()
		frappe.db.set_single_value("Press Settings", "execute_incident_action", 1)

	@patch.object(IncidentInvestigator, "after_insert", Mock())
	def test_investigation_creation_on_incident_creation(self):
		test_incident = create_test_incident(server=self.server.name)
		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")
		self.assertEqual(investigator.incident, test_incident.name)
		self.assertEqual(test_incident.investigation, investigator.name)

	@patch.object(PrometheusConnect, "get_current_metric_value", mock_disk_usage(is_high=True))
	@patch.object(PrometheusConnect, "custom_query_range", make_custom_query_range_side_effect(is_high=True))
	@patch.object(PrometheusConnect, "get_metric_range_data", mock_system_load(is_high=True))
	@patch(
		"press.incident_management.doctype.incident_investigator.incident_investigator.frappe.enqueue_doc",
		foreground_enqueue_doc,
	)
	@patch("press.runner.frappe.enqueue_doc", foreground_enqueue_doc)
	def test_all_high_metrics(self):
		"""Since instance is not taken into account while mocking both database and sever will have same likely causes"""
		create_test_incident(self.server.name)
		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")

		for step in investigator.server_investigation_steps:
			self.assertTrue(step.is_likely_cause)

		for step in investigator.database_investigation_steps:
			# The disk mock answers the mysql_up query too, with a non-zero value
			self.assertEqual(bool(step.is_likely_cause), step.method != "is_mariadb_down")

		self.assertEqual(investigator.status, "Completed")
		self.assertEqual(
			frappe.get_doc("Incident", investigator.incident).phone_call, True
		)  # Ensure we get calls in case everything is high

	@patch.object(PrometheusConnect, "get_current_metric_value", mock_disk_usage(is_high=False))
	@patch.object(PrometheusConnect, "custom_query_range", make_custom_query_range_side_effect(is_high=True))
	@patch.object(PrometheusConnect, "get_metric_range_data", mock_system_load(is_high=True))
	@patch(
		"press.incident_management.doctype.incident_investigator.incident_investigator.frappe.enqueue_doc",
		foreground_enqueue_doc,
	)
	def test_all_high_resource_metrics(self):
		"""Reboot in case everything is high except disk since in case of high disk reboot might help"""
		create_test_incident(self.server.name)
		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")

		for step in investigator.database_investigation_steps:
			if step.method in ("has_high_disk_usage", "is_mariadb_down"):
				self.assertFalse(step.is_likely_cause)
			else:
				self.assertTrue(step.is_likely_cause)

		self.assertEqual(investigator.status, "Completed")
		self.assertEqual(len(investigator.action_steps), 9)  # Investigate benches memory as well

		self.assertListEqual(
			[step.method_name for step in investigator.action_steps],
			[
				"capture_process_list",
				"initiate_database_reboot",
				"wait_for_database",
				"restart_benches",
				"get_bench_memory_usage_data",
				"get_oom_kill_events",
				"get_recent_agent_jobs",
				"add_investigation_findings",
				"detect_patterns",
			],
		)

		self.assertEqual(
			frappe.get_doc("Incident", investigator.incident).phone_call, True
		)  # Ensure we get calls in case everything is high

	@patch.object(PrometheusConnect, "get_current_metric_value", mock_disk_usage(is_high=False))
	@patch.object(PrometheusConnect, "custom_query_range", make_custom_query_range_side_effect(is_high=True))
	@patch.object(PrometheusConnect, "get_metric_range_data", mock_system_load(is_high=False))
	@patch(
		"press.incident_management.doctype.incident_investigator.incident_investigator.frappe.enqueue_doc",
		foreground_enqueue_doc,
	)
	def test_varied_metrics(self):
		"""Since instance is not taken into account while mocking both database and sever will have same likely causes"""
		create_test_incident(self.server.name)
		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")

		for step in investigator.server_investigation_steps:
			if step.method == "has_high_disk_usage" or step.method == "has_high_system_load":
				self.assertFalse(step.is_likely_cause)
			else:
				self.assertTrue(step.is_likely_cause)

		# Since database has high memory and high cpu add database action step
		self.assertEqual(len(investigator.action_steps), 9)  # App server actions

		self.assertListEqual(
			[step.method_name for step in investigator.action_steps],
			[
				"capture_process_list",
				"initiate_database_reboot",
				"wait_for_database",
				"restart_benches",
				"get_bench_memory_usage_data",
				"get_oom_kill_events",
				"get_recent_agent_jobs",
				"add_investigation_findings",
				"detect_patterns",
			],
		)

	@patch.object(PrometheusConnect, "get_current_metric_value", mock_disk_usage(is_high=False))
	@patch.object(PrometheusConnect, "custom_query_range", unreachable_metrics())
	@patch.object(PrometheusConnect, "get_metric_range_data", unreachable_metrics())
	@patch(
		"press.incident_management.doctype.incident_investigator.incident_investigator.frappe.enqueue_doc",
		foreground_enqueue_doc,
	)
	def test_database_server_unreachable(self):
		create_test_incident(self.server.name)
		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")

		for step in investigator.database_investigation_steps:
			if step.method == "has_high_cpu_load" or step.method == "has_high_memory_load":
				self.assertTrue(step.is_unable_to_investigate)

		# All of resource investigations need to be unreachable for action to be added
		self.assertListEqual(
			[step.method_name for step in investigator.action_steps],
			["initiate_database_reboot", "add_investigation_findings", "detect_patterns"],
		)  # Without metrics, a wait for MariaDB cannot end
		incident = frappe.get_doc("Incident", investigator.incident)
		self.assertTrue(incident.phone_call)

	@patch.object(IncidentInvestigator, "after_insert", Mock())
	def test_investigation_cool_off_period(self):
		test_incident_1 = create_test_incident(server=self.server.name)
		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")
		self.assertEqual(investigator.incident, test_incident_1.name)

		# Cool off period
		test_incident_2 = create_test_incident(server=self.server.name)
		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")
		self.assertEqual(investigator.incident, test_incident_1.name)
		self.assertEqual(test_incident_1.server, test_incident_2.server)

		# Ingore investigation on self hosted servers
		self_hosted_server = create_test_server(is_self_hosted=True)
		create_test_incident(self_hosted_server.name)
		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")
		self.assertEqual(investigator.incident, test_incident_1.name)

	@patch.object(IncidentInvestigator, "after_insert", Mock())
	def test_cluster_level_cool_off_period(self):
		"""Two incidents on different servers in same cluster within one minute"""
		another_server_same_cluster = create_test_server(cluster=self.server.cluster)

		test_incident_1 = create_test_incident(server=self.server.name)
		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")
		self.assertEqual(investigator.incident, test_incident_1.name)

		create_test_incident(server=another_server_same_cluster.name)
		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")

		self.assertEqual(investigator.incident, test_incident_1.name)

		another_server_diff_cluster = create_test_server(cluster="Mumbai")

		# Should work for other clusters
		test_incident_2 = create_test_incident(server=another_server_diff_cluster.name)
		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")
		self.assertEqual(investigator.incident, test_incident_2.name)

	@patch.object(PrometheusConnect, "get_current_metric_value", mock_disk_usage(is_high=True))
	@patch.object(PrometheusConnect, "custom_query_range", make_custom_query_range_side_effect(is_high=False))
	@patch.object(PrometheusConnect, "get_metric_range_data", mock_system_load(is_high=False))
	@patch(
		"press.incident_management.doctype.incident_investigator.incident_investigator.frappe.enqueue_doc",
		foreground_enqueue_doc,
	)
	def test_no_action_on_only_disk_crisis(self):
		"""Test all the action steps were executed successfully and investigation is marked completed"""
		create_test_incident(self.server.name)
		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")

		self.assertEqual(len(investigator.action_steps), 0)

		self.assertEqual(investigator.status, "Completed")

	@patch.object(IncidentInvestigator, "before_insert", Mock())
	@patch.object(PrometheusConnect, "get_current_metric_value", mock_mariadb_up(is_up=False))
	@patch.object(PrometheusConnect, "custom_query_range", make_custom_query_range_side_effect(is_high=False))
	@patch.object(PrometheusConnect, "get_metric_range_data", mock_system_load(is_high=False))
	@patch(
		"press.incident_management.doctype.incident_investigator.incident_investigator.frappe.enqueue_doc",
		foreground_enqueue_doc,
	)
	def test_down_mariadb_on_a_healthy_host_reboots_and_waits_for_mariadb_before_restarting_benches(self):
		create_test_incident(self.server.name)
		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")

		self.assertEqual(investigator.likely_causes["database"], ["is_mariadb_down"])
		self.assertListEqual(
			[step.method_name for step in investigator.action_steps],
			[
				"capture_process_list",
				"initiate_database_reboot",
				"wait_for_database",
				"restart_benches",
				"add_investigation_findings",
				"detect_patterns",
			],
		)

	@patch.object(IncidentInvestigator, "before_insert", Mock())
	@patch.object(PrometheusConnect, "get_current_metric_value", mock_mariadb_up(is_up=True))
	@patch.object(PrometheusConnect, "custom_query_range", make_custom_query_range_side_effect(is_high=False))
	@patch.object(PrometheusConnect, "get_metric_range_data", mock_system_load(is_high=False))
	@patch(
		"press.incident_management.doctype.incident_investigator.incident_investigator.frappe.enqueue_doc",
		foreground_enqueue_doc,
	)
	def test_running_mariadb_on_a_healthy_host_takes_no_action(self):
		create_test_incident(self.server.name)
		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")

		self.assertEqual(investigator.likely_causes["database"], [])
		self.assertEqual(len(investigator.action_steps), 0)

	@patch.object(IncidentInvestigator, "before_insert", Mock())
	@patch.object(PrometheusConnect, "get_current_metric_value", mock_mariadb_up(is_up=False, disk_full=True))
	@patch.object(PrometheusConnect, "custom_query_range", make_custom_query_range_side_effect(is_high=False))
	@patch.object(PrometheusConnect, "get_metric_range_data", mock_system_load(is_high=False))
	@patch(
		"press.incident_management.doctype.incident_investigator.incident_investigator.frappe.enqueue_doc",
		foreground_enqueue_doc,
	)
	def test_down_mariadb_on_a_full_disk_is_not_rebooted(self):
		create_test_incident(self.server.name)
		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")

		self.assertIn("is_mariadb_down", investigator.likely_causes["database"])
		self.assertEqual(len(investigator.action_steps), 0, "A reboot does not free the disk")

	@patch.object(IncidentInvestigator, "before_insert", Mock())
	@patch.object(PrometheusConnect, "get_current_metric_value", mock_mariadb_up(is_up=None))
	@patch.object(PrometheusConnect, "custom_query_range", make_custom_query_range_side_effect(is_high=True))
	@patch.object(PrometheusConnect, "get_metric_range_data", mock_system_load(is_high=True))
	@patch(
		"press.incident_management.doctype.incident_investigator.incident_investigator.frappe.enqueue_doc",
		foreground_enqueue_doc,
	)
	def test_reboot_without_mysql_up_data_does_not_wait_for_mariadb(self):
		create_test_incident(self.server.name)
		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")

		database_actions = [s.method_name for s in investigator.action_steps][:3]
		self.assertListEqual(
			database_actions, ["capture_process_list", "initiate_database_reboot", "restart_benches"]
		)

	def test_wait_for_database_succeeds_once_the_host_rebooted_and_mariadb_is_up(self):
		investigator, wait_step, _ = self._investigator_after_reboot(reboot_status="Success")

		with self._database_state(booted=booted_after_reboot, mariadb_up=True):
			DatabaseInvestigationActions(investigator).wait_for_database(wait_step)

		self.assertEqual(wait_step.status, "Success")
		self.assertEqual(wait_step.attempt, 1)

	def test_wait_for_database_ignores_a_mysql_up_scraped_before_the_reboot(self):
		investigator, wait_step, _ = self._investigator_after_reboot(reboot_status="Success")

		with self._database_state(booted=booted_before_reboot, mariadb_up=True):
			DatabaseInvestigationActions(investigator).wait_for_database(wait_step)

		self.assertEqual(wait_step.status, "Running", "The host has not booted since the reboot")

	def test_wait_for_database_keeps_waiting_while_mariadb_is_down(self):
		investigator, wait_step, _ = self._investigator_after_reboot(reboot_status="Success")

		with self._database_state(booted=booted_after_reboot, mariadb_up=False):
			DatabaseInvestigationActions(investigator).wait_for_database(wait_step)

		self.assertEqual(wait_step.status, "Running", "The runner calls a Running step again")
		self.assertTrue(wait_step.is_waiting)

	def test_wait_for_database_fails_when_mariadb_is_still_down_after_the_timeout(self):
		investigator, wait_step, _ = self._investigator_after_reboot(reboot_status="Success")
		reboot_step = investigator.action_steps[0]
		reboot_step.db_set("finished_at", frappe.utils.add_to_date(minutes=-11))
		self._save_as_the_runner_does(investigator, wait_step)

		with self._database_state(booted=booted_after_reboot, mariadb_up=False):
			DatabaseInvestigationActions(investigator).wait_for_database(wait_step)

		self.assertEqual(wait_step.status, "Failure")
		self.assertEqual(wait_step.output, "MariaDB did not come back within the wait time")
		self.assertTrue(investigator.reload().database_did_not_recover)

	def test_wait_for_database_sees_a_boot_that_is_older_than_the_last_save_of_the_investigator(self):
		investigator, wait_step, _ = self._investigator_after_reboot(reboot_status="Success")
		investigator.action_steps[0].db_set("finished_at", frappe.utils.add_to_date(minutes=-8))
		self._save_as_the_runner_does(investigator, wait_step)

		with self._database_state(booted=lambda: time.time() - 5 * 60, mariadb_up=True):
			DatabaseInvestigationActions(investigator).wait_for_database(wait_step)

		self.assertEqual(wait_step.status, "Success")

	def test_wait_for_database_fails_when_the_reboot_has_no_recorded_time(self):
		investigator, wait_step, _ = self._investigator_after_reboot(reboot_status="Success")
		investigator.action_steps[0].db_set("finished_at", None)

		with self._database_state(booted=booted_after_reboot, mariadb_up=False):
			DatabaseInvestigationActions(investigator).wait_for_database(wait_step)

		self.assertEqual(wait_step.status, "Failure")
		self.assertEqual(wait_step.output, "The time of the reboot is not known, so the wait cannot end")

	def test_wait_for_database_keeps_waiting_while_the_monitor_server_is_down(self):
		investigator, wait_step, _ = self._investigator_after_reboot(reboot_status="Success")

		with patch("press.api.server.prometheus_instant_value", Mock(side_effect=MonitorServerDown)):
			DatabaseInvestigationActions(investigator).wait_for_database(wait_step)

		self.assertEqual(wait_step.status, "Running", "The timeout must still call a human at once")

	def test_wait_for_database_fails_at_once_when_the_reboot_failed(self):
		investigator, wait_step, _ = self._investigator_after_reboot(reboot_status="Failure")

		with self._database_state(booted=booted_after_reboot, mariadb_up=True):
			DatabaseInvestigationActions(investigator).wait_for_database(wait_step)

		self.assertEqual(wait_step.status, "Failure")
		self.assertEqual(wait_step.output, "The reboot failed, so MariaDB will not come back")

	def test_restart_benches_is_skipped_when_mariadb_did_not_come_back(self):
		investigator, wait_step, restart_step = self._investigator_after_reboot(reboot_status="Success")
		wait_step.db_set("status", "Failure")

		DatabaseInvestigationActions(investigator).restart_benches(restart_step)

		self.assertEqual(restart_step.status, "Skipped")
		self.assertEqual(restart_step.output, "MariaDB is not back, so the benches cannot connect")

	@patch.object(IncidentInvestigator, "before_insert", Mock())
	@patch.object(IncidentInvestigator, "after_insert", Mock())
	def _investigator_after_reboot(
		self, reboot_status: str
	) -> tuple[IncidentInvestigator, "ActionStep", "ActionStep"]:
		investigator: IncidentInvestigator = frappe.get_doc(
			{"doctype": "Incident Investigator", "server": self.server.name}
		).insert()
		for name, status in (
			("initiate_database_reboot", reboot_status),
			("wait_for_database", "Pending"),
			("restart_benches", "Pending"),
		):
			investigator.append("action_steps", {"step_name": name, "method_name": name, "status": status})
		investigator.action_steps[0].finished_at = frappe.utils.now_datetime()
		investigator.save()
		return investigator, investigator.action_steps[1], investigator.action_steps[2]

	def _save_as_the_runner_does(self, investigator: IncidentInvestigator, step: "ActionStep"):
		"""The save before each pass sets modified on every step, then the runner reloads the step"""
		investigator.reload().save()
		step.reload()

	@contextmanager
	def _database_state(self, booted: "Callable[[], float]", mariadb_up: bool):
		with (
			patch("press.api.server.prometheus_instant_value", Mock(return_value=booted())),
			patch.object(DatabaseServer, "is_mariadb_up", Mock(return_value=mariadb_up)),
		):
			yield

	@patch.object(PrometheusConnect, "get_current_metric_value", mock_disk_usage(is_high=False))
	@patch.object(PrometheusConnect, "custom_query_range", make_custom_query_range_side_effect(is_high=True))
	@patch.object(PrometheusConnect, "get_metric_range_data", mock_system_load(is_high=True))
	@patch(
		"press.incident_management.doctype.incident_investigator.incident_investigator.frappe.enqueue_doc",
		foreground_enqueue_doc,
	)
	@patch("press.runner.frappe.enqueue_doc", foreground_enqueue_doc)
	def test_database_is_not_rebooted_while_disk_resize_is_running_on_its_virtual_machine(self):
		disk_resize = frappe.get_doc(
			{
				"doctype": "Virtual Disk Resize",
				"virtual_machine": self.database_server.virtual_machine,
				"status": "Running",
			}
		)
		disk_resize.db_insert()  # Skip the hooks, they talk to AWS
		self.addCleanup(disk_resize.delete)

		with patch.object(VirtualMachine, "reboot_with_serial_console") as reboot:
			incident = create_test_incident(self.server.name)

		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")
		self.assertEqual(investigator.incident, incident.name)
		self.assertIn("initiate_database_reboot", [step.method_name for step in investigator.action_steps])
		self.assertEqual({step.status for step in investigator.action_steps}, {"Pending"})
		self.assertEqual(investigator.status, "Completed")
		reboot.assert_not_called()

	@patch.object(PrometheusConnect, "get_current_metric_value", mock_mariadb_up(is_up=False))
	@patch.object(PrometheusConnect, "custom_query_range", make_custom_query_range_side_effect(is_high=False))
	@patch.object(PrometheusConnect, "get_metric_range_data", mock_system_load(is_high=False))
	@patch(
		"press.incident_management.doctype.incident_investigator.incident_investigator.frappe.enqueue_doc",
		foreground_enqueue_doc,
	)
	@patch("press.runner.frappe.enqueue_doc", foreground_enqueue_doc)
	def test_database_is_not_rebooted_while_a_press_job_runs_on_it(self):
		self._insert_press_job(self.database_server.name)

		with patch.object(VirtualMachine, "reboot_with_serial_console") as reboot:
			create_test_incident(self.server.name)

		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")
		self.assertIn("initiate_database_reboot", [step.method_name for step in investigator.action_steps])
		self.assertEqual({step.status for step in investigator.action_steps}, {"Pending"})
		reboot.assert_not_called()

	@patch.object(IncidentInvestigator, "before_insert", Mock())
	@patch.object(IncidentInvestigator, "after_insert", Mock())
	def test_a_stuck_press_job_does_not_stop_actions(self):
		job = self._insert_press_job(self.database_server.name)
		investigator: IncidentInvestigator = frappe.get_doc(
			{"doctype": "Incident Investigator", "server": self.server.name}
		).insert()
		self.assertTrue(investigator.is_press_job_running())

		job.db_set("creation", frappe.utils.add_to_date(hours=-7), update_modified=False)
		self.assertFalse(investigator.is_press_job_running(), "Stuck jobs stay Running for weeks")

	def _insert_press_job(self, server: str):
		job = frappe.get_doc(
			{
				"doctype": "Press Job",
				"job_type": "Snapshot Disk",
				"server_type": "Database Server",
				"server": server,
				"status": "Running",
			}
		)
		job.db_insert()  # Skip the hooks, they create and run the steps
		self.addCleanup(job.delete)
		return job

	@patch(
		"press.incident_management.doctype.incident_investigator.incident_investigator.get_prometheus_client",
		get_mock_prometheus_client,
	)
	@patch.object(PrometheusConnect, "get_current_metric_value", mock_disk_usage(is_high=False))
	@patch.object(PrometheusConnect, "custom_query_range", make_custom_query_range_side_effect(is_high=True))
	@patch.object(PrometheusConnect, "get_metric_range_data", mock_system_load(is_high=True))
	@patch(
		"press.incident_management.doctype.incident_investigator.incident_investigator.frappe.enqueue_doc",
		foreground_enqueue_doc,
	)
	@patch("press.runner.frappe.enqueue_doc", foreground_enqueue_doc)
	@patch("press.runner.frappe.db.commit", Mock())
	@patch.object(IncidentPattern, "after_insert", Mock())
	def test_pattern_detection(self):
		"""Test similar incidents within a week will trigger a pattern detection message"""
		incident_1 = create_test_incident(self.server.name)
		investigator_1: IncidentInvestigator = frappe.get_doc(
			"Incident Investigator", {"incident": incident_1.name}
		)

		investigator_1.db_set("creation", frappe.utils.add_to_date(days=-1))
		investigator_1 = investigator_1.reload()
		incident_2 = create_test_incident(self.server.name)
		investigator_2: IncidentInvestigator = frappe.get_doc(
			"Incident Investigator", {"incident": incident_2.name}
		)

		mock_action_step = MockStep()
		pattern_detector: IncidentPatternDetector = IncidentPatternDetector(investigator_2)
		pattern_detector.detect_patterns(mock_action_step)

		self.assertEqual(
			len(frappe.get_all("Incident Pattern", {"server": self.server.name})), 0
		)  # Still below the threshold (3)

		investigator_2.db_set("creation", frappe.utils.add_to_date(days=-1))
		investigator_2 = investigator_2.reload()
		incident_3 = create_test_incident(self.server.name)
		investigator_3: IncidentInvestigator = frappe.get_doc(
			"Incident Investigator", {"incident": incident_3.name}
		)

		mock_action_step = MockStep()
		pattern_detector: IncidentPatternDetector = IncidentPatternDetector(investigator_3)
		pattern_detector.detect_patterns(mock_action_step)

		self.assertEqual(
			len(frappe.get_all("Incident Pattern", {"server": self.server.name})), 1
		)  # Pattern should be detected now that we have 3 similar incidents within a week

		self.assertEqual(
			len(frappe.get_all("Incident Pattern", {"server": self.server.database_server})), 1
		)  # Pattern should be detected now that we have 3 similar incidents within a week

		investigator_3.db_set("creation", frappe.utils.add_to_date(days=-1))
		investigator_3 = investigator_3.reload()
		incident_4 = create_test_incident(self.server.name)
		investigator_4: IncidentInvestigator = frappe.get_doc(
			"Incident Investigator", {"incident": incident_4.name}
		)

		mock_action_step = MockStep()
		pattern_detector: IncidentPatternDetector = IncidentPatternDetector(investigator_4)
		pattern_detector.detect_patterns(mock_action_step)

		# No records created this pattern record has been created this week already
		self.assertEqual(len(frappe.get_all("Incident Pattern", {"server": self.server.name})), 1)

		self.assertEqual(len(frappe.get_all("Incident Pattern", {"server": self.server.database_server})), 1)

	@patch(
		"press.incident_management.doctype.incident_investigator.incident_investigator.get_prometheus_client",
		get_mock_prometheus_client,
	)
	@patch.object(PrometheusConnect, "get_current_metric_value", mock_disk_usage(is_high=False))
	@patch.object(PrometheusConnect, "custom_query_range", make_custom_query_range_side_effect(is_high=True))
	@patch.object(PrometheusConnect, "get_metric_range_data", mock_system_load(is_high=True))
	@patch(
		"press.incident_management.doctype.incident_investigator.incident_investigator.frappe.enqueue_doc",
		foreground_enqueue_doc,
	)
	@patch("press.runner.frappe.enqueue_doc", foreground_enqueue_doc)
	@patch("press.runner.frappe.db.commit", Mock())
	@patch.object(IncidentPattern, "after_insert", Mock())
	def test_pattern_detection_actions(self):
		incident_1 = create_test_incident(self.server.name)
		investigator_1: IncidentInvestigator = frappe.get_doc(
			"Incident Investigator", {"incident": incident_1.name}
		)

		investigator_1.db_set("creation", frappe.utils.add_to_date(days=-1))
		investigator_1 = investigator_1.reload()
		incident_2 = create_test_incident(self.server.name)
		investigator_2: IncidentInvestigator = frappe.get_doc(
			"Incident Investigator", {"incident": incident_2.name}
		)

		mock_action_step = MockStep()
		pattern_detector: IncidentPatternDetector = IncidentPatternDetector(investigator_2)
		pattern_detector.detect_patterns(mock_action_step)

		self.assertEqual(
			len(frappe.get_all("Incident Pattern", {"server": self.server.name})), 0
		)  # Still below the threshold (3)

		investigator_2.db_set("creation", frappe.utils.add_to_date(days=-1))
		investigator_2 = investigator_2.reload()
		incident_3 = create_test_incident(self.server.name)
		investigator_3: IncidentInvestigator = frappe.get_doc(
			"Incident Investigator", {"incident": incident_3.name}
		)

		mock_action_step = MockStep()
		pattern_detector: IncidentPatternDetector = IncidentPatternDetector(investigator_3)
		pattern_detector.detect_patterns(mock_action_step)

		incident_pattern: IncidentPattern = frappe.get_last_doc("Incident Pattern")
		self.assertEqual(
			incident_pattern.causes, "has_high_cpu_load,has_high_memory_usage,has_high_system_load"
		)
		# Requires CPU and Memory
		self.assertEqual(incident_pattern._get_requirements_from_pattern(), (True, True))

		self.assertEqual(
			incident_pattern._get_upgrade_target_name(), f"{self.server.database_server} (Database Server)"
		)

	@classmethod
	def tearDownClass(cls):
		frappe.db.rollback()
