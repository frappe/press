# Copyright (c) 2020, Frappe and Contributors
# See license.txt

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import frappe
from frappe.core.utils import find
from frappe.model.naming import make_autoname
from frappe.tests.utils import FrappeTestCase

from press.agent import Agent
from press.exceptions import MonitorServerDown
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.database_server import database_server
from press.press.doctype.database_server.database_server import DatabaseServer
from press.press.doctype.server.server import BaseServer
from press.press.doctype.virtual_machine.test_virtual_machine import create_test_virtual_machine
from press.runner import Ansible
from press.utils.test import foreground_enqueue_doc


@patch.object(BaseServer, "after_insert", new=Mock())
def create_test_database_server(ip=None, cluster="Default") -> DatabaseServer:
	"""Create test Database Server doc"""
	if not ip:
		ip = frappe.mock("ipv4")
	server = frappe.get_doc(
		{
			"doctype": "Database Server",
			"status": "Active",
			"ip": ip,
			"private_ip": frappe.mock("ipv4_private"),
			"db_port": 3306,
			"agent_password": frappe.mock("password"),
			"hostname": f"m{make_autoname('.##')}",
			"cluster": cluster,
			"ram": 16384,
			"virtual_machine": create_test_virtual_machine().name,
			"provider": "AWS EC2",
		}
	).insert(ignore_if_duplicate=True)
	server.reload()
	return server


def create_test_database_replica(primary: DatabaseServer) -> DatabaseServer:
	"""Create a Database Server already set up as a replica of primary"""
	replica = create_test_database_server()
	replica.is_primary = False
	replica.primary = primary.name
	# on_update forbids binlog auto purge once replication is set up, and new servers
	# default it on
	replica.auto_purge_binlog_based_on_size = False
	replica.is_replication_setup = True
	replica.save()
	return replica


@patch.object(Ansible, "run", new=Mock())
class TestDatabaseServer(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	@patch(
		"press.press.doctype.database_server.database_server.Ansible",
	)
	@patch(
		"press.press.doctype.database_server.database_server.frappe.enqueue_doc",
		new=foreground_enqueue_doc,
	)
	def test_mariadb_service_restarted_on_restart_mariadb_fn_call(self, Mock_Ansible: Mock):
		server = create_test_database_server()
		server.restart_mariadb()
		server.reload()  # modified timestamp datatype
		Mock_Ansible.assert_called_with(
			playbook="restart_mysql.yml",
			server=server,
			user=server.ssh_user or "root",
			port=server.ssh_port or 22,
			variables={
				"server": server.name,
			},
		)

	@patch(
		"press.press.doctype.database_server.database_server.Ansible",
	)
	@patch(
		"press.press.doctype.database_server.database_server.frappe.enqueue_doc",
		new=foreground_enqueue_doc,
	)
	def test_memory_limits_updated_on_update_of_corresponding_fields(self, Mock_Ansible: MagicMock):
		server = create_test_database_server()
		server.memory_high = 1
		server.save()
		Mock_Ansible.assert_not_called()
		server.memory_max = 2
		server.save()
		server.reload()  # modified timestamp datatype

		Mock_Ansible.assert_called_with(
			playbook="database_memory_limits.yml",
			server=server,
			user=server.ssh_user or "root",
			port=server.ssh_port or 22,
			variables={
				"server": server.name,
				"memory_high": server.memory_high,
				"memory_max": server.memory_max,
				"memory_swap_max": 0.1,
			},
		)

	@patch(
		"press.press.doctype.database_server.database_server.Ansible",
	)
	@patch(
		"press.press.doctype.database_server.database_server.frappe.enqueue_doc",
		new=foreground_enqueue_doc,
	)
	def test_update_mariadb_monitor_password_sets_the_cluster_password_on_the_monitor_user(
		self, Mock_Ansible: Mock
	):
		server = create_test_database_server()
		server.update_mariadb_monitor_password()
		Mock_Ansible.assert_called_with(
			playbook="mariadb_monitor_user.yml",
			server=server,
			user=server.ssh_user or "root",
			port=server.ssh_port or 22,
			variables={
				"mariadb_root_password": server.get_password("mariadb_root_password"),
				"mariadb_monitor_password": frappe.get_doc("Cluster", server.cluster).get_password(
					"mariadb_monitor_password"
				),
			},
		)

	@patch(
		"press.press.doctype.database_server.database_server.Ansible",
	)
	@patch(
		"press.press.doctype.database_server.database_server.frappe.enqueue_doc",
		new=foreground_enqueue_doc,
	)
	def test_memory_limits_play_skips_memory_high_on_unified_server(self, Mock_Ansible: MagicMock):
		server = create_test_database_server()
		server.is_unified_server = True
		server.memory_high = 1
		server.memory_max = 2
		server.save()

		memory_limits_play = find(
			Mock_Ansible.call_args_list,
			lambda call: call.kwargs["playbook"] == "database_memory_limits.yml",
		)
		self.assertIsNone(memory_limits_play.kwargs["variables"]["memory_high"])
		self.assertEqual(memory_limits_play.kwargs["variables"]["memory_max"], 2)

	def test_mariadb_systemd_templates_omit_memory_high_on_unified_server(self):
		memory_conf = frappe.render_template(
			"press/playbooks/roles/mariadb_systemd_limits/templates/memory.conf",
			{"ansible_memtotal_mb": 16384, "is_unified_server": True},
			is_path=True,
		)
		memory_custom_conf = frappe.render_template(
			"press/playbooks/roles/mariadb_systemd_limits/templates/memory-custom.conf",
			{"memory_high": "", "memory_max": 7, "memory_swap_max": 0.1},
			is_path=True,
		)

		self.assertEqual(memory_conf, "[Service]\nMemoryMax=15G\nMemorySwapMax=100M")
		self.assertEqual(memory_custom_conf, "[Service]\nMemoryMax=7G\nMemorySwapMax=0.1G")

	def test_mariadb_systemd_template_keeps_memory_high_on_database_server(self):
		memory_conf = frappe.render_template(
			"press/playbooks/roles/mariadb_systemd_limits/templates/memory.conf",
			{"ansible_memtotal_mb": 16384},
			is_path=True,
		)

		self.assertEqual(memory_conf, "[Service]\nMemoryHigh=14G\nMemoryMax=15G\nMemorySwapMax=100M")

	@patch(
		"press.press.doctype.database_server.database_server.Ansible",
	)
	@patch(
		"press.press.doctype.database_server.database_server.frappe.enqueue_doc",
		new=foreground_enqueue_doc,
	)
	def test_reconfigure_mariadb_exporter_play_runs_on_reconfigure_fn_call(self, Mock_Ansible: Mock):
		server = create_test_database_server()
		server.reconfigure_mariadb_exporter()
		server.reload()
		Mock_Ansible.assert_called_with(
			playbook="reconfigure_mysqld_exporter.yml",
			server=server,
			user=server.ssh_user or "root",
			port=server.ssh_port or 22,
			variables={
				"private_ip": server.private_ip,
				"mariadb_root_password": server.get_password("mariadb_root_password"),
			},
		)

	@patch(
		"press.press.doctype.database_server.database_server.Ansible",
	)
	@patch(
		"press.press.doctype.database_server.database_server.frappe.enqueue_doc",
		new=foreground_enqueue_doc,
	)
	def test_exception_on_failed_reconfigure_fn_call(self, Mock_Ansible: Mock):
		Mock_Ansible.side_effect = Exception()
		server = create_test_database_server()
		self.assertRaises(Exception, server.reconfigure_mariadb_exporter)  # noqa

	@patch.object(Agent, "configure_replication", return_value={"success": True})
	def test_configure_replication_disables_binlog_auto_purge_on_replica(self, _):
		"""New DB servers default binlog auto purge on, but on_update forbids it for
		replication-configured servers. configure_replication must clear the flag as the
		server becomes a replica instead of tripping that guard and failing provisioning."""
		primary = create_test_database_server()
		replica = create_test_database_server()
		replica.is_primary = False
		replica.primary = primary.name
		replica.auto_purge_binlog_based_on_size = True
		replica.is_replication_setup = False
		replica.save()

		replica.configure_replication()
		replica.reload()

		self.assertTrue(replica.is_replication_setup)
		self.assertFalse(replica.auto_purge_binlog_based_on_size)

	@patch.object(DatabaseServer, "_restart_mariadb")
	@patch.object(Agent, "configure_replication", return_value={"success": True})
	def test_configure_replication_starts_mariadb_before_contacting_agent(
		self, mock_agent_configure, mock_restart
	):
		"""Configure runs as a separate job from Prepare; a stopped MariaDB would fail
		with connection-refused in the agent. configure_replication must start MariaDB
		before contacting the agent."""
		call_order = []
		mock_restart.side_effect = lambda *a, **k: call_order.append("restart")
		mock_agent_configure.side_effect = lambda *a, **k: call_order.append("agent") or {"success": True}

		primary = create_test_database_server()
		replica = create_test_database_server()
		replica.is_primary = False
		replica.primary = primary.name
		replica.save()

		replica.configure_replication()

		mock_restart.assert_called_once()
		self.assertEqual(call_order, ["restart", "agent"])

	def test_replica_is_offered_only_the_actions_the_dashboard_supports(self):
		"""A replica used to be offered every database action, grouped as "Database Server
		Actions" so they merged into the primary's card. The dashboard doesn't whitelist
		the methods behind them for a replica, so those buttons did nothing when clicked."""
		replica = create_test_database_replica(create_test_database_server())

		actions = replica.get_actions()

		self.assertEqual({action["action"] for action in actions}, {"Rename server", "Reboot server"})
		self.assertEqual({action["group"] for action in actions}, {"Replication Server Actions"})

	def test_primary_of_a_replica_is_still_offered_its_database_actions(self):
		primary = create_test_database_server()
		create_test_database_replica(primary)

		actions = primary.get_actions()

		self.assertIn("Update Max DB Connections", {action["action"] for action in actions})
		self.assertEqual({action["group"] for action in actions}, {"Database Server Actions"})

	@patch("press.press.doctype.database_server.database_server.Ansible", new=Mock())
	@patch(
		"press.press.doctype.database_server.database_server.frappe.enqueue_doc",
		new=foreground_enqueue_doc,
	)
	def test_adjust_memory_config_sets_memory_limits_with_some_buffer(self):
		server = create_test_database_server()
		server.ram = 16384
		self.assertEqual(server.real_ram, 15707.248)
		self.assertEqual(server.ram_for_mariadb, 15007.248)
		server.adjust_memory_config()
		server.reload()
		self.assertEqual(server.memory_high, 13.656)
		self.assertEqual(server.memory_max, 14.656)
		self.assertEqual(
			find(
				server.mariadb_system_variables,
				lambda x: x.mariadb_variable == "innodb_buffer_pool_size",
			).value_int,
			int(15007.248 * 0.65),
		)

	@patch("press.press.doctype.database_server.database_server.Ansible", new=Mock())
	@patch(
		"press.press.doctype.database_server.database_server.frappe.enqueue_doc",
		new=foreground_enqueue_doc,
	)
	def test_adjust_memory_config_sets_memory_high_to_zero_on_unified_server(self):
		server = create_test_database_server()
		server.is_unified_server = True
		server.save()
		server.adjust_memory_config()
		server.reload()
		self.assertEqual(server.memory_high, 0)
		self.assertEqual(server.memory_max, round(server.ram_for_mariadb / 1024, 3))

	@patch("press.api.server.prometheus_instant_value")
	def test_is_mariadb_up_reads_the_currently_scraped_mysql_up_value(self, mysql_up: Mock):
		server = create_test_database_server()

		mysql_up.return_value = 0.0
		self.assertFalse(server.is_mariadb_up(), "mysql_up=0 means MariaDB is down")

		mysql_up.return_value = 1.0
		self.assertTrue(server.is_mariadb_up(), "mysql_up=1 means MariaDB is up")

		self.assertEqual(
			mysql_up.call_args[0][0],
			f'mysql_up{{instance="{server.name}",job="mariadb"}}',
			"The scrape must be read for this database server's own instance",
		)

	@patch("press.api.server.prometheus_instant_value")
	def test_is_mariadb_up_treats_missing_monitoring_data_as_down(self, mysql_up: Mock):
		# A one-shot restore a user triggers must not run on a guess, so it asks for proof.
		server = create_test_database_server()

		mysql_up.return_value = None
		self.assertFalse(server.is_mariadb_up(), "No monitoring data means no proof")

		mysql_up.side_effect = MonitorServerDown("Unable to connect to monitor server")
		self.assertFalse(server.is_mariadb_up(), "An unreachable monitor server means no proof")

	@patch("press.api.server.get_decrypted_password", new=Mock(return_value="password"))
	@patch("press.api.server.requests.get")
	def test_prometheus_instant_value_treats_an_error_response_as_no_data(self, get: Mock):
		# Prometheus answers a bad or overloaded query with {"status": "error", ...} and no
		# "data" key. Reading it must not raise into the caller.
		frappe.db.set_single_value("Press Settings", "monitor_server", "monitor.example.com")
		get.return_value.json.return_value = {"status": "error", "errorType": "bad_data"}

		from press.api.server import prometheus_instant_value

		self.assertIsNone(prometheus_instant_value('mysql_up{instance="m1",job="mariadb"}'))

	@patch.object(Agent, "purge_binlogs_by_size_limit")
	def test_binlog_purge_skipped_while_a_recent_purge_job_is_open(self, purge: Mock):
		server = create_test_database_server()
		create_test_binlog_purge_job(server, "Undelivered", hours_ago=0.1)

		server.purge_binlogs_by_configured_size_limit()

		purge.assert_not_called()

	@patch.object(Agent, "purge_binlogs_by_size_limit")
	def test_binlog_purge_runs_when_the_open_purge_job_is_older_than_an_hour(self, purge: Mock):
		# An undelivered job from months ago used to skip the purge forever, and the disk filled up.
		server = create_test_database_server()
		create_test_binlog_purge_job(server, "Undelivered", hours_ago=24 * 30)

		server.purge_binlogs_by_configured_size_limit()

		purge.assert_called_once()

	@patch.object(Agent, "purge_binlogs_by_size_limit")
	def test_binlog_purge_waits_an_hour_after_a_failed_purge(self, purge: Mock):
		# A purge that MariaDB refuses fails again on the next run, so do not repeat it every 10 minutes
		server = create_test_database_server()
		create_test_binlog_purge_job(server, "Failure", hours_ago=0.1)

		server.purge_binlogs_by_configured_size_limit()

		purge.assert_not_called()

	@patch.object(database_server, "log_error")
	def test_binlog_purge_logs_an_error_when_it_starts_to_fail(self, log_error: Mock):
		server = create_test_database_server()
		create_test_binlog_purge_job(server, "Success", hours_ago=2)
		job = create_test_binlog_purge_job(server, "Failure", hours_ago=1)

		database_server.process_purge_binlogs_by_size_limit_job_update(job)

		log_error.assert_called_once_with(
			"Binlog Purge Failed", server=server.name, reference_doctype="Agent Job", reference_name=job.name
		)

	@patch.object(database_server, "log_error")
	def test_binlog_purge_does_not_log_again_while_it_keeps_failing(self, log_error: Mock):
		server = create_test_database_server()
		create_test_binlog_purge_job(server, "Failure", hours_ago=2)
		job = create_test_binlog_purge_job(server, "Failure", hours_ago=1)

		database_server.process_purge_binlogs_by_size_limit_job_update(job)

		log_error.assert_not_called()

	@patch.object(database_server, "log_error")
	def test_binlog_purge_logs_again_when_the_previous_failure_is_older_than_three_hours(
		self, log_error: Mock
	):
		server = create_test_database_server()
		create_test_binlog_purge_job(server, "Failure", hours_ago=48)
		job = create_test_binlog_purge_job(server, "Failure", hours_ago=1)

		database_server.process_purge_binlogs_by_size_limit_job_update(job)

		log_error.assert_called_once()

	@patch("press.press.doctype.agent_job.agent_job_notifications.frappe.db.commit", new=Mock())
	def test_failed_binlog_purge_does_not_notify_the_team_of_a_dedicated_server(self):
		from press.press.doctype.agent_job.agent_job_notifications import send_job_failure_notification
		from press.press.doctype.team.test_team import create_test_team

		server = create_test_database_server()
		frappe.db.set_value("Database Server", server.name, {"team": create_test_team().name, "public": 0})
		job = create_test_binlog_purge_job(server, "Failure", hours_ago=0.1)

		send_job_failure_notification(job)

		self.assertFalse(
			frappe.db.exists("Press Notification", {"document_type": "Agent Job", "document_name": job.name})
		)

	@patch.object(Agent, "purge_binlog", return_value=False)
	@patch.object(DatabaseServer, "get_binlogs_raw_data")
	def test_manual_binlog_purge_fails_when_mariadb_keeps_the_binlogs(self, binlogs: Mock, purge: Mock):
		binlogs.return_value = {
			"binlogs_in_disk": [{"name": "mysql-bin.000041"}, {"name": "mysql-bin.000042"}]
		}
		server = create_test_database_server()

		with self.assertRaisesRegex(
			frappe.ValidationError, "The binlogs up to mysql-bin.000041 are still on disk"
		):
			server.purge_binlogs("mysql-bin.000041")

		purge.assert_called_once_with(database_server=server, to_binlog="mysql-bin.000042")

<<<<<<< HEAD
=======
	@patch.object(Agent, "purge_binlog", return_value=False)
	@patch.object(DatabaseServer, "get_binlogs_raw_data")
	def test_binlog_purge_reloads_storage_on_the_app_server_page_even_when_it_fails(
		self, binlogs: Mock, purge: Mock
	):
		from press.press.doctype.server.test_server import create_test_server

		binlogs.return_value = {
			"binlogs_in_disk": [{"name": "mysql-bin.000041"}, {"name": "mysql-bin.000042"}]
		}
		database = create_test_database_server()
		app_server = create_test_server(database_server=database.name)

		with patch.object(frappe, "publish_realtime") as publish, self.assertRaises(frappe.ValidationError):
			database.purge_binlogs("mysql-bin.000041")

		publish.assert_called_once_with(
			"doc_update",
			{"doctype": "Server", "name": app_server.name, "storage_updated": database.name},
			doctype="Server",
			docname=app_server.name,
		)

	@patch.object(database_server, "log_error")
	@patch.object(database_server.subprocess, "check_output")
	def test_force_purge_shows_the_script_message_when_nothing_to_purge(self, ssh: Mock, log_error: Mock):
		ssh.side_effect = subprocess.CalledProcessError(
			3, "ssh", output=b"#### Welcome ####\nNo binlogs found. Nothing to purge.\n"
		)
		server = create_test_database_server()

		with self.assertRaisesRegex(frappe.ValidationError, "^No binlogs found. Nothing to purge.$"):
			server.purge_binlogs_forcefully(10)

		log_error.assert_not_called()

>>>>>>> b5237ba (fix(database-server): Show why a forced binlog purge has nothing to do)

def create_test_binlog_purge_job(server: DatabaseServer, status: str, hours_ago: float) -> AgentJob:
	"""Purge agent job inserted straight into the db, so no HTTP request gets queued."""
	creation = frappe.utils.add_to_date(None, hours=-hours_ago)
	job = frappe.get_doc(
		{
			"doctype": "Agent Job",
			"job_type": "Purge Binlogs By Size Limit",
			"status": status,
			"server": server.name,
			"server_type": "Database Server",
			"request_method": "POST",
			"request_path": "database/binlogs/purge_by_size_limit",
			"request_data": "{}",
			"creation": creation,
			"modified": creation,
		}
	)
	job.db_insert()
	return job


class TestForcePurgeBinlogsScript(FrappeTestCase):
	def setUp(self):
		self.binlog_dir = Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, self.binlog_dir)
		stub_bin = self.binlog_dir / "bin"
		stub_bin.mkdir()
		(stub_bin / "systemctl").write_text(f'#!/bin/sh\necho "$@" > {self.binlog_dir}/systemctl.log\n')
		(stub_bin / "systemctl").chmod(0o755)
		# Prints the checkpoint file if a test sets one, else the binlog it reads, as after a clean rotation
		(stub_bin / "mysqlbinlog").write_text(
			f'#!/bin/sh\ncp="$(cat {self.binlog_dir}/checkpoint 2>/dev/null || basename "$1")"\n'
			'echo "# at 256 Binlog checkpoint $cp"\n'
		)
		(stub_bin / "mysqlbinlog").chmod(0o755)
		self.env = {
			**os.environ,
			"BINLOG_DIR": str(self.binlog_dir),
			"PATH": f"{stub_bin}:{os.environ['PATH']}",
		}

	def create_binlogs(self, count: int):
		names = [f"mysql-bin.{number:06d}" for number in range(1, count + 1)]
		for name in names:
			(self.binlog_dir / name).write_text("binlog")
		(self.binlog_dir / "mysql-bin.index").write_text("".join(f"{self.binlog_dir}/{n}\n" for n in names))

	def run_script(self, no_of_binlogs: int) -> subprocess.CompletedProcess:
		script = Path(database_server.__file__).with_name("force_purge_binlogs.sh")
		return subprocess.run(
			["bash", str(script), str(no_of_binlogs)], env=self.env, capture_output=True, text=True
		)

	def binlogs_on_disk(self) -> list[str]:
		return sorted(p.name for p in self.binlog_dir.glob("mysql-bin.[0-9]*"))

	def binlogs_in_index(self) -> list[str]:
		return [Path(line).name for line in (self.binlog_dir / "mysql-bin.index").read_text().splitlines()]

	def test_force_purge_keeps_the_newest_binlog_when_asked_to_delete_all(self):
		# Crash recovery reads the newest binlog. Without it, MariaDB did not start after a disk-full crash.
		self.create_binlogs(3)

		result = self.run_script(130)

		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(self.binlogs_on_disk(), ["mysql-bin.000003"])
		self.assertEqual(self.binlogs_in_index(), ["mysql-bin.000003"])
		self.assertEqual((self.binlog_dir / "systemctl.log").read_text().strip(), "restart mariadb")

	def test_force_purge_removes_deleted_binlogs_from_the_index(self):
		# The old script left the index unchanged when it emptied it, so MariaDB failed on a missing file.
		self.create_binlogs(5)

		self.run_script(2)

		self.assertEqual(self.binlogs_on_disk(), ["mysql-bin.000003", "mysql-bin.000004", "mysql-bin.000005"])
		self.assertEqual(self.binlogs_in_index(), self.binlogs_on_disk())
		self.assertFalse((self.binlog_dir / "mysql-bin.index.tmp").exists())

	def test_force_purge_fails_without_a_change_when_only_the_newest_binlog_is_left(self):
		self.create_binlogs(1)

		result = self.run_script(5)

		self.assertEqual(result.returncode, 3)
		self.assertIn("Nothing to purge", result.stderr)
		self.assertEqual(self.binlogs_on_disk(), ["mysql-bin.000001"])
		self.assertFalse((self.binlog_dir / "systemctl.log").exists())

	def test_force_purge_keeps_the_binlogs_from_the_last_checkpoint_onward(self):
		# After a rotation the checkpoint can still point one binlog back, and recovery reads from there.
		self.create_binlogs(5)
		(self.binlog_dir / "checkpoint").write_text("mysql-bin.000004")

		self.run_script(130)

		self.assertEqual(self.binlogs_on_disk(), ["mysql-bin.000004", "mysql-bin.000005"])
		self.assertEqual(self.binlogs_in_index(), self.binlogs_on_disk())

	def test_force_purge_keeps_the_newest_two_binlogs_when_the_checkpoint_cannot_be_read(self):
		self.create_binlogs(5)
		(self.binlog_dir / "checkpoint").write_text("")

		self.run_script(130)

		self.assertEqual(self.binlogs_on_disk(), ["mysql-bin.000004", "mysql-bin.000005"])
