# Copyright (c) 2019, Frappe and Contributors
# See license.txt

from __future__ import annotations

import base64
import json
import typing
from unittest.mock import MagicMock, Mock, patch

import frappe
from frappe.core.utils import find
from frappe.model.naming import make_autoname
from frappe.tests.utils import FrappeTestCase
from moto import mock_aws

from press.agent import Agent
from press.api.client import get_list, run_doc_method
from press.exceptions import ArchiveBenchError, OngoingAgentJob
from press.overrides import before_request
from press.press.doctype.agent_job.test_agent_job import create_test_agent_job
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.cluster.cluster import Cluster
from press.press.doctype.cluster.test_cluster import create_test_cluster
from press.press.doctype.database_server.test_database_server import (
	create_test_database_server,
)
from press.press.doctype.press_settings.test_press_settings import (
	create_test_press_settings,
)
from press.press.doctype.proxy_server.test_proxy_server import create_test_proxy_server
from press.press.doctype.release_group.test_release_group import create_test_release_group
from press.press.doctype.server.server import (
	WAZUH_SERVER_TYPES,
	BaseServer,
	Server,
	install_missing_wazuh_agents,
	process_cleanup_unused_files_job_update,
	servers_needing_wazuh_agent,
	sync_wazuh_agent_status,
)
from press.press.doctype.server_plan.test_server_plan import create_test_server_plan
from press.press.doctype.site.test_site import create_test_bench, create_test_site
from press.press.doctype.team.team import Team
from press.press.doctype.team.test_team import create_test_press_admin_team, create_test_team
from press.press.doctype.virtual_machine.test_virtual_machine import create_test_virtual_machine
from press.press.doctype.virtual_machine.virtual_machine import VirtualMachine
from press.utils.test import foreground_enqueue_doc

if typing.TYPE_CHECKING:
	from press.press.doctype.server_plan.server_plan import ServerPlan


@patch.object(BaseServer, "after_insert", new=Mock())
def create_test_server(
	proxy_server: str | None = None,
	database_server: str | None = None,
	cluster: str = "Default",
	plan: str | None = None,
	team: str | None = None,
	public: bool = False,
	platform: str = "x86_64",
	use_for_build: bool = False,
	is_self_hosted: bool = False,
	auto_increase_storage: bool = False,
	provider: str | None = None,
	has_data_volume: bool = False,
) -> "Server":
	"""Create test Server doc."""
	if not proxy_server:
		proxy_server = create_test_proxy_server().name
	if not database_server:
		database_server = create_test_database_server().name
	if not team:
		team = create_test_team().name

	plan_doc: "ServerPlan" | None = frappe.get_doc("Server Plan", plan) if plan else None

	server = frappe.get_doc(
		{
			"doctype": "Server",
			"status": "Active",
			"proxy_server": proxy_server,
			"database_server": database_server,
			"ip": frappe.mock("ipv4"),
			"private_ip": frappe.mock("ipv4_private"),
			"domain": "fc.dev",
			"hostname": make_autoname("f-.####"),
			"cluster": cluster,
			"new_worker_allocation": True,
			"ram": 16000,
			"team": team,
			"plan": plan,
			"public": public,
			"use_for_new_sites": 1 if public else 0,
			"use_for_new_benches": 1 if public else 0,
			"virtual_machine": create_test_virtual_machine(
				platform=plan_doc.platform if plan_doc else "x86_64",
				disk_size=plan_doc.disk if plan_doc else 25,
				has_data_volume=has_data_volume,
				series="f",
			).name,
			"platform": platform,
			"use_for_build": use_for_build,
			"is_self_hosted": is_self_hosted,
			"auto_increase_storage": auto_increase_storage,
			"provider": provider,
			"has_data_volume": has_data_volume,
		}
	).insert()
	server.reload()
	return server


@patch.object(BaseServer, "after_insert", new=Mock())
class TestServer(FrappeTestCase):
	def _make_build_only_server_config(self, server):
		server.is_build_only = 1
		server.is_self_hosted = 1
		server.use_for_build = 1
		server.public = 0
		server.use_for_new_benches = 0
		server.use_for_new_sites = 0
		server.staging = 0
		server.build_docker_host = "unix:///run/albasar-build/docker.sock"
		server.build_docker_root = "/srv/albasar-build/mnt/docker"
		server.build_agent_endpoint = f"https://{server.name}:9443"
		server.build_agent_port = 9443
		server.build_agent_bind_address = "100.106.180.55"
		server.ip = "100.106.180.55"
		key_type = b"ssh-ed25519"
		key_blob = len(key_type).to_bytes(4, "big") + key_type + (32).to_bytes(4, "big") + b"x" * 32
		server.build_ssh_host_public_key = f"ssh-ed25519 {base64.b64encode(key_blob).decode()}"
		server.build_agent_repository_url = "https://github.com/frappe/agent.git"
		server.build_agent_repository_ref = "a" * 40
		server.build_docker_service = "albasar-build-dockerd.service"
		server.build_cpu_quota_percent = 200
		server.build_memory_limit_mb = 8192
		server.build_io_weight = 100
		server.build_storage_mount = "/srv/albasar-build/mnt"
		server.build_storage_limit_gib = 32
		return server

	def test_build_only_configuration_requires_isolated_build_settings(self):
		server = self._make_build_only_server_config(create_test_server())
		server.validate_build_only_configuration()

	def test_build_only_rejects_default_docker_socket(self):
		server = self._make_build_only_server_config(create_test_server())
		server.build_docker_host = "unix:///var/run/docker.sock"
		with self.assertRaises(frappe.ValidationError):
			server.validate_build_only_configuration()

	def test_build_only_cannot_be_attached_to_existing_service_roles(self):
		server = self._make_build_only_server_config(create_test_server())
		server.database_server = "existing-database-server"
		with self.assertRaises(frappe.ValidationError):
			server.validate_build_only_configuration()

	def test_build_only_rejects_non_https_or_foreign_agent_endpoint(self):
		server = self._make_build_only_server_config(create_test_server())
		server.build_agent_endpoint = "http://elsewhere.example:9443"
		with self.assertRaises(frappe.ValidationError):
			server.validate_build_only_configuration()

	def test_build_only_rejects_wildcard_or_non_tailnet_bind_address(self):
		for address in ("0.0.0.0", "127.0.0.1", "192.0.2.10", "2001:db8::1"):
			server = self._make_build_only_server_config(create_test_server())
			server.build_agent_bind_address = address
			with self.subTest(address=address), self.assertRaises(frappe.ValidationError):
				server.validate_build_only_configuration()

	def test_build_only_rejects_non_tailnet_ssh_host(self):
		server = self._make_build_only_server_config(create_test_server())
		server.ip = "31.97.157.173"
		with self.assertRaises(frappe.ValidationError):
			server.validate_build_only_configuration()

	def test_build_only_rejects_malformed_ssh_host_key(self):
		server = self._make_build_only_server_config(create_test_server())
		server.build_ssh_host_public_key = "ssh-ed25519 not-base64!"
		with self.assertRaises(frappe.ValidationError):
			server.validate_build_only_configuration()

	@patch("frappe.db.get_value", return_value=(1, "https://build.example:9443"))
	def test_build_only_agent_uses_its_dedicated_endpoint(self, get_value):
		agent = Agent("builder.example")
		self.assertEqual(
			agent.get_request_url("builder/build"),
			"https://build.example:9443/agent/builder/build",
		)
		get_value.assert_called_once_with("Server", "builder.example", ("is_build_only", "build_agent_endpoint"))

	def test_create_generic_server(self):
		create_test_press_settings()
		proxy_server = create_test_proxy_server()
		database_server = create_test_database_server()

		server = frappe.get_doc(
			{
				"doctype": "Server",
				"hostname": frappe.mock("domain_word"),
				"domain": "fc.dev",
				"ip": frappe.mock("ipv4"),
				"private_ip": frappe.mock("ipv4_private"),
				"agent_password": frappe.mock("password"),
				"proxy_server": proxy_server.name,
				"database_server": database_server.name,
			}
		)
		server.insert()
		self.assertEqual(server.cluster, "Default")
		self.assertEqual(server.name, f"{server.hostname}.{server.domain}")

	def test_set_agent_password(self):
		create_test_press_settings()
		proxy_server = create_test_proxy_server()
		database_server = create_test_database_server()

		server = frappe.get_doc(
			{
				"doctype": "Server",
				"hostname": frappe.mock("domain_word"),
				"domain": "fc.dev",
				"ip": frappe.mock("ipv4"),
				"private_ip": frappe.mock("ipv4_private"),
				"proxy_server": proxy_server.name,
				"database_server": database_server.name,
			}
		)
		server.insert()
		self.assertEqual(len(server.get_password("agent_password")), 32)

	def test_subscription_creation_on_server_creation(self):
		create_test_press_settings()
		server_plan = create_test_server_plan()
		server = create_test_server(plan=server_plan.name)
		self.assertEqual(server.team, server.subscription.team)
		self.assertEqual(server.plan, server.subscription.plan)

	@patch.object(BaseServer, "run_press_job")
	def test_disk_upgrade_on_the_current_plan_resizes_without_a_plan_change(self, run_press_job):
		create_test_press_settings()
		server_plan = create_test_server_plan()
		server = create_test_server(plan=server_plan.name)

		server.change_plan(server_plan.name, ignore_card_setup=True, upgrade_disk=True)

		self.assertFalse(frappe.db.exists("Plan Change", {"document_name": server.name, "type": "Upgrade"}))
		self.assertTrue(run_press_job.call_args.args[1]["upgrade_disk"])

	def extend_volume_playbooks(self, extend_status: str, public: bool = False) -> list[str]:
		server = create_test_server(provider="AWS EC2", public=public)
		with (
			patch("press.press.doctype.server.server.Ansible") as Ansible,
			patch.object(BaseServer, "break_glass"),
			patch.object(BaseServer, "get_server_from_device", return_value=server),
		):
			Ansible.return_value.run.return_value = Mock(status=extend_status)
			server.extend_ec2_volume(device="/dev/nvme1n1")
		return [call.kwargs["playbook"] for call in Ansible.call_args_list]

	def test_volume_extend_restores_truncated_configs_after_the_disk_grows(self):
		self.assertEqual(
			self.extend_volume_playbooks("Success"),
			["extend_ec2_volume.yml", "restore_truncated_configs.yml"],
		)

	def test_failed_volume_extend_does_not_restore_configs_on_a_still_full_disk(self):
		self.assertEqual(self.extend_volume_playbooks("Failure"), ["extend_ec2_volume.yml"])

	def test_volume_extend_skips_config_restore_on_a_public_server(self):
		self.assertEqual(self.extend_volume_playbooks("Success", public=True), ["extend_ec2_volume.yml"])

	@mock_aws
	@patch.object(BaseServer, "enqueue_extend_ec2_volume", new=Mock())
	@patch("boto3.client")
	def test_subscription_creation_on_addon_storage(self, _):
		"""Test subscription creation with a fixed increment"""
		increment = 10
		create_test_press_settings()
		server_plan = create_test_server_plan()
		server: "Server" = create_test_server(plan=server_plan.name, provider="AWS EC2")
		plan_disk_size = server_plan.disk
		actual_disk_size = frappe.db.get_value("Virtual Machine", server.virtual_machine, "disk_size")
		self.assertEqual(plan_disk_size, actual_disk_size)

		vm: "VirtualMachine" = frappe.get_doc("Virtual Machine", server.virtual_machine)
		root_volume = vm.volumes[0]
		self.assertEqual(plan_disk_size, root_volume.size)

		server.increase_disk_size_for_server(server.name, increment=increment)
		new_actual_disk_size = frappe.db.get_value("Virtual Machine", server.virtual_machine, "disk_size")
		self.assertEqual(plan_disk_size + increment, new_actual_disk_size)

		subscription_doc = frappe.get_doc(
			"Subscription",
			{
				"team": server.team,
				"plan_type": "Server Storage Plan",
				"plan": "Add-on Storage Plan",
				"document_type": server.doctype,
				"document_name": server.name,
			},
		)

		self.assertEqual(subscription_doc.enabled, 1)

		self.assertEqual(int(subscription_doc.additional_storage), increment)

		# Increase by another 10
		server.increase_disk_size_for_server(server.name, increment=increment)
		new_actual_disk_size = frappe.db.get_value("Virtual Machine", server.virtual_machine, "disk_size")

		self.assertEqual(plan_disk_size + increment + increment, new_actual_disk_size)

		subscription_doc = frappe.get_doc(
			"Subscription",
			{
				"team": server.team,
				"plan_type": "Server Storage Plan",
				"plan": "Add-on Storage Plan",
				"document_type": server.doctype,
				"document_name": server.name,
			},
		)

		self.assertEqual(subscription_doc.enabled, 1)

		self.assertEqual(int(subscription_doc.additional_storage), increment + increment)

	def test_subscription_team_update_on_server_team_update(self):
		create_test_press_settings()
		server_plan = create_test_server_plan()
		server = create_test_server(plan=server_plan.name)

		self.assertEqual(server.team, server.subscription.team)
		self.assertEqual(server.plan, server.subscription.plan)

		# update server team
		team2 = create_test_team()
		server.team = team2.name
		server.save()
		self.assertEqual(server.team, server.subscription.team)

	def test_db_server_team_update_on_server_team_update(self):
		create_test_press_settings()
		server_plan = create_test_server_plan()
		db_server_plan = create_test_server_plan("Database Server")
		server = create_test_server(plan=server_plan.name)
		db_server = frappe.get_doc("Database Server", server.database_server)
		db_server.plan = db_server_plan.name
		db_server.save()

		self.assertEqual(server.team, db_server.team)

		# update server team
		team2 = create_test_team()
		server.team = team2.name
		server.save()
		server.reload()
		db_server.reload()
		self.assertEqual(server.team, db_server.team)
		self.assertEqual(server.subscription.team, server.team)
		self.assertEqual(server.subscription.team, db_server.subscription.team)

	def test_remove_from_public_groups_removes_server_from_release_groups_child_table(self):
		# Create three public release groups, add server to all
		server = create_test_server(public=True)
		apps = [create_test_app()]
		group1 = create_test_release_group(apps, public=True, servers=[server.name])
		group2 = create_test_release_group(apps, public=True, servers=[server.name])
		group3 = create_test_release_group(apps, public=True, servers=[server.name])

		# Add an active bench to group2 on the server
		bench = create_test_bench(group=group2, server=server.name)
		frappe.db.set_value("Bench", bench.name, "status", "Active")

		self.assertTrue(any(s.server == server.name for s in group2.servers))
		self.assertTrue(any(s.server == server.name for s in group3.servers))
		self.assertTrue(any(s.server == server.name for s in group1.servers))

		server.remove_from_public_groups()

		# Reload groups
		group1.reload()
		group2.reload()
		group3.reload()

		# Assert server removed from groups without active benches
		self.assertFalse(any(s.server == server.name for s in group1.servers))
		self.assertFalse(any(s.server == server.name for s in group3.servers))
		# Assert server still present in group2 (has active bench)
		self.assertTrue(any(s.server == server.name for s in group2.servers))

		server.remove_from_public_groups(force=True)
		group2.reload()
		# Assert server removed from group2
		self.assertFalse(any(s.server == server.name for s in group2.servers))

	@patch.object(BaseServer, "_archive", new=Mock())
	@patch.object(BaseServer, "disable_subscription", new=Mock())
	def test_release_group_modifications_on_archival(self):
		server = create_test_server()
		other_servers = create_test_server()
		one_more_server = create_test_server()
		apps = [create_test_app()]
		group1 = create_test_release_group(apps, public=True, servers=[server.name])
		group2 = create_test_release_group(apps, public=True, servers=[server.name, other_servers.name])
		group3 = create_test_release_group(
			apps, public=True, servers=[server.name, other_servers.name, one_more_server.name]
		)

		# Test the archival of this server
		server.archive()

		# Reload groups
		group1.reload()
		group2.reload()
		group3.reload()

		# Test only group with that one server is disbled, others remain enabled
		self.assertEqual(group1.enabled, 0)
		self.assertEqual(group2.enabled, 1)
		self.assertEqual(group3.enabled, 1)

		# Test the server is removed from all groups that had more than one server
		self.assertListEqual([s.server for s in group2.servers], [other_servers.name])
		self.assertListEqual([s.server for s in group3.servers], [other_servers.name, one_more_server.name])

	@patch.object(Agent, "get", return_value={"benches": ["bench1", "bench2"]})
	def test_process_running_benches_on_server(self, mock_get):
		from press.press.doctype.server.server import _process_running_benches_on_server

		server = create_test_server()
		bench_1 = create_test_bench(server=server.name)
		bench_2 = create_test_bench(server=server.name)

		frappe.db.set_value("Bench", bench_1.name, "name", "bench1")
		frappe.db.set_value("Bench", bench_2.name, "name", "bench2")

		_process_running_benches_on_server(server.name)
		mock_get.assert_called_once_with("/server/running-benches")

		agent_job_created = frappe.get_all(
			"Agent Job", {"server": server.name, "job_type": "Force Remove Zombie Benches"}, pluck="name"
		)
		self.assertEqual(
			len(agent_job_created), 0
		)  # Benches not marked as archived, so no agent job should be created

		frappe.db.set_value("Bench", "bench1", "status", "Archived")
		frappe.db.set_value("Bench", "bench2", "status", "Archived")

		_process_running_benches_on_server(server.name)
		mock_get.assert_called_with("/server/running-benches")

		agent_job_created = frappe.get_all(
			"Agent Job", {"server": server.name, "job_type": "Force Remove Zombie Benches"}, ["name", "data"]
		)
		self.assertEqual(
			len(agent_job_created), 1
		)  # Benches marked as archived, so agent job should be created to force remove zombie benches

	def test_server_with_more_memory_is_shortlisted_for_new_benches_and_incident_created_against_shortlisted_server_with_insufficient_memory(
		self,
	):
		"""The server with higher available memory must be selected (use_for_new_benches=1)."""
		from press.press.doctype.cluster.test_cluster import create_test_cluster
		from press.press.doctype.incident.incident import Incident
		from press.press.doctype.server.server import _refresh_bench_pool_and_raise_capacity_incidents

		self.cluster = create_test_cluster("Default", public=True)
		# Two servers in the same cluster with different memory levels
		self.low_mem_server = create_test_server(cluster=self.cluster.name, public=True)
		self.high_mem_server = create_test_server(cluster=self.cluster.name, public=True)

		memory_map = {
			self.low_mem_server.name: 200 * 1024 * 1024,  # 200 MiB
			self.high_mem_server.name: 500 * 1024 * 1024,  # 500 MiB
		}

		_refresh_bench_pool_and_raise_capacity_incidents(
			server_names=[self.low_mem_server.name, self.high_mem_server.name],
			servers_by_cluster={self.cluster.name: [self.low_mem_server.name, self.high_mem_server.name]},
			memory_map=memory_map,
		)

		self.assertEqual(frappe.db.get_value("Server", self.high_mem_server.name, "use_for_new_benches"), 1)
		self.assertEqual(frappe.db.get_value("Server", self.low_mem_server.name, "use_for_new_benches"), 0)

		# Set both servers below threshold; high_mem_server is still the best candidate
		memory_map = {
			self.low_mem_server.name: 50 * 1024 * 1024,  # 50 MiB
			self.high_mem_server.name: 100 * 1024 * 1024,  # 100 MiB — best, but still < 300 MiB
		}

		with patch.object(Incident, "after_insert", new=Mock()):
			_refresh_bench_pool_and_raise_capacity_incidents(
				server_names=[self.low_mem_server.name, self.high_mem_server.name],
				servers_by_cluster={self.cluster.name: [self.low_mem_server.name, self.high_mem_server.name]},
				memory_map=memory_map,
			)

		incidents = frappe.get_all(
			"Incident",
			{
				"cluster": self.cluster.name,
				"subject": f"Insufficient bench capacity in cluster {self.cluster.name}",
			},
			["name", "server"],
		)
		self.assertEqual(len(incidents), 1)
		self.assertEqual(incidents[0].server, self.high_mem_server.name)

	def test_validate_mounts_seeds_snapshot_volume_not_doomed_default_volume(self):
		"""A server built from a data disk snapshot first boots with the VMI's default data
		volume, which is then deleted and replaced by the volume created from the snapshot.
		validate_mounts must not seed mounts off the doomed default volume — otherwise the
		mount keeps a deleted volume id and its by-id device path, and the Mount Volumes
		playbook fails. It should seed only after the snapshot volume is attached."""
		database_server = create_test_database_server()
		virtual_machine = database_server.virtual_machine
		default_volume_id = f"vol-{frappe.generate_hash(11)}"
		snapshot_volume_id = f"vol-{frappe.generate_hash(11)}"

		# VM has booted with root + the VMI's default data volume, snapshot swap still pending
		self._set_virtual_machine_volumes(
			virtual_machine,
			[
				{"device": "/dev/sda1", "size": 8, "volume_id": f"vol-{frappe.generate_hash(11)}"},
				{"device": "/dev/sdf", "size": 600, "volume_id": default_volume_id},
			],
		)
		frappe.db.set_value(
			"Virtual Machine",
			virtual_machine,
			{
				"has_data_volume": True,
				"data_disk_snapshot": "dummy-snapshot",
				"data_disk_snapshot_attached": False,
			},
		)

		database_server.validate_mounts()
		self.assertEqual(
			len(database_server.mounts),
			0,
			"Mounts must not be seeded off the default volume while the snapshot swap is pending",
		)

		# Default volume deleted, snapshot volume created and attached
		self._set_virtual_machine_volumes(
			virtual_machine,
			[
				{"device": "/dev/sda1", "size": 8, "volume_id": f"vol-{frappe.generate_hash(11)}"},
				{"device": "/dev/sdf", "size": 600, "volume_id": snapshot_volume_id},
			],
		)
		frappe.db.set_value("Virtual Machine", virtual_machine, "data_disk_snapshot_attached", True)

		database_server.validate_mounts()

		volume_mount = find(database_server.mounts, lambda m: m.mount_type == "Volume")
		self.assertIsNotNone(volume_mount, "A volume mount should be seeded after the snapshot is attached")
		self.assertEqual(volume_mount.volume_id, snapshot_volume_id)
		self.assertNotEqual(volume_mount.volume_id, default_volume_id)
		self.assertIn(snapshot_volume_id.replace("-", ""), volume_mount.source)

	def _set_virtual_machine_volumes(self, virtual_machine: str, volumes: list[dict]):
		frappe.db.delete("Virtual Machine Volume", {"parent": virtual_machine})
		for volume in volumes:
			frappe.get_doc(
				{
					"doctype": "Virtual Machine Volume",
					"parenttype": "Virtual Machine",
					"parent": virtual_machine,
					"parentfield": "volumes",
					"volume_type": "gp3",
					"throughput": 125,
					"device": volume["device"],
					"size": volume["size"],
					"volume_id": volume["volume_id"],
				}
			).insert()

	def test_disable_auto_storage_on_database_server_clears_db_flag_not_app_flag(self):
		database_server = create_test_database_server()
		frappe.db.set_value("Database Server", database_server.name, "auto_increase_storage", True)
		server = create_test_server(database_server=database_server.name, auto_increase_storage=True)

		# Dashboard always dispatches on the app server, passing the real target as `server`.
		server.configure_auto_add_storage(server=database_server.name, enabled=False)

		self.assertFalse(
			frappe.db.get_value("Database Server", database_server.name, "auto_increase_storage")
		)
		self.assertTrue(frappe.db.get_value("Server", server.name, "auto_increase_storage"))

	def test_disable_auto_storage_on_app_server_clears_app_flag(self):
		server = create_test_server(auto_increase_storage=True)

		server.configure_auto_add_storage(server=server.name, enabled=False)

		self.assertFalse(frappe.db.get_value("Server", server.name, "auto_increase_storage"))

	def test_configure_auto_storage_rejects_another_teams_database_server(self):
		"""The dashboard API only team-checks the app server. A Press User must not be able to
		flip auto_increase_storage on another team's Database Server by passing its name as the
		`server` argument — the disable path writes via set_value, which skips permission hooks."""
		from frappe.tests.ui_test_helpers import create_test_user

		attacker_email = frappe.mock("email")
		create_test_user(attacker_email)
		attacker = frappe.get_doc("User", {"email": attacker_email})
		attacker.remove_roles(*frappe.get_all("Role", pluck="name"))
		attacker.add_roles("Press User")
		attacker_team = create_test_team(attacker_email)

		own_database_server = create_test_database_server()
		frappe.db.set_value("Database Server", own_database_server.name, "team", attacker_team.name)
		server = create_test_server(database_server=own_database_server.name, team=attacker_team.name)

		victim_database_server = create_test_database_server()
		frappe.db.set_value(
			"Database Server",
			victim_database_server.name,
			{"team": create_test_team().name, "auto_increase_storage": True},
		)

		with self.set_user(attacker_team.user), self.assertRaises(frappe.PermissionError):
			server.configure_auto_add_storage(server=victim_database_server.name, enabled=False)

		self.assertTrue(
			frappe.db.get_value("Database Server", victim_database_server.name, "auto_increase_storage")
		)

	@patch.object(BaseServer, "is_build_server", new=Mock(return_value=False))
	def test_forced_cleanup_breaks_glass_when_agent_disk_is_full(self):
		server = create_test_server()
		with (
			patch.object(BaseServer, "free_space", return_value=0),
			patch.object(BaseServer, "break_glass") as break_glass,
			patch.object(Agent, "cleanup_unused_files") as cleanup,
		):
			server._cleanup_unused_files(force=True)
		break_glass.assert_called_once()
		cleanup.assert_called_once_with(True)

	@patch.object(BaseServer, "is_build_server", new=Mock(return_value=False))
	def test_forced_cleanup_keeps_glass_when_agent_disk_has_space(self):
		server = create_test_server()
		with (
			patch.object(BaseServer, "free_space", return_value=50 * 1024**3),
			patch.object(BaseServer, "break_glass") as break_glass,
			patch.object(Agent, "cleanup_unused_files") as cleanup,
		):
			server._cleanup_unused_files(force=True)
		break_glass.assert_not_called()
		cleanup.assert_called_once_with(True)

	@patch.object(BaseServer, "is_build_server", new=Mock(return_value=False))
	def test_forced_cleanup_runs_despite_pending_agent_request_failures(self):
		server = create_test_server()
		with (
			patch.object(Agent, "should_skip_requests", return_value=True),
			patch.object(BaseServer, "free_space", return_value=50 * 1024**3),
			patch.object(Agent, "cleanup_unused_files") as cleanup,
		):
			server._cleanup_unused_files(force=True)
		cleanup.assert_called_once_with(True)

	@patch.object(BaseServer, "is_build_server", new=Mock(return_value=False))
	def test_scheduled_cleanup_skips_when_agent_has_pending_request_failures(self):
		server = create_test_server()
		with (
			patch.object(Agent, "should_skip_requests", return_value=True),
			patch.object(Agent, "cleanup_unused_files") as cleanup,
		):
			server._cleanup_unused_files(force=False)
		cleanup.assert_not_called()

	def test_user_triggered_cleanup_forces_by_default(self):
		server = create_test_server()
		with patch.object(BaseServer, "_cleanup_unused_files") as inner:
			server.cleanup_unused_files()
		inner.assert_called_once_with(force=True)

	def test_user_triggered_cleanup_raises_ongoing_agent_job_while_one_is_running(self):
		server = create_test_server()
		with (
			patch("frappe.get_last_doc", return_value=Mock(status="Running")),
			patch.object(BaseServer, "_cleanup_unused_files") as inner,
			self.assertRaises(OngoingAgentJob),
		):
			server.cleanup_unused_files()
		inner.assert_not_called()

	def test_running_cleanup_job_names_the_job_that_blocks_a_new_cleanup(self):
		server = create_test_server()
		self.assertIsNone(server.running_cleanup_job())

		job = create_test_agent_job("Cleanup Unused Files", server=server.name, status="Running")
		self.assertEqual(server.running_cleanup_job(), job.name)

		job.db_set("status", "Success")
		self.assertIsNone(server.running_cleanup_job())

	def test_glass_file_restored_only_after_a_forced_cleanup_completes(self):
		server = create_test_server()

		def job(status, force):
			return frappe._dict(
				status=status,
				request_data=json.dumps({"force": force}),
				server_type="Server",
				server=server.name,
			)

		with patch.object(BaseServer, "restore_glass_file") as restore:
			process_cleanup_unused_files_job_update(job("Success", True))
			restore.assert_called_once()
			restore.reset_mock()

			process_cleanup_unused_files_job_update(job("Success", False))
			process_cleanup_unused_files_job_update(job("Running", True))
			restore.assert_not_called()

	def test_finished_cleanup_job_tells_the_dashboard_to_reload_server_storage(self):
		server = create_test_server()

		def job(status):
			return frappe._dict(status=status, request_data="{}", server_type="Server", server=server.name)

		with patch.object(frappe, "publish_realtime") as publish:
			process_cleanup_unused_files_job_update(job("Running"))
			publish.assert_not_called()

			for status in ("Success", "Failure"):
				process_cleanup_unused_files_job_update(job(status))
				publish.assert_called_with(
					"doc_update",
					{"doctype": "Server", "name": server.name, "storage_updated": server.name},
					doctype="Server",
					docname=server.name,
				)

	def test_failure_to_restore_glass_file_alerts_on_raven(self):
		server = create_test_server()
		with (
			patch.object(BaseServer, "_add_glass_file", return_value=Mock(status="Failure")),
			patch("press.press.doctype.server.server.send_raven_message") as send_raven_message,
		):
			server._restore_glass_file()
		self.assertIn("no emergency disk buffer", send_raven_message.call_args[0][0])

	def test_successful_glass_file_restore_does_not_alert(self):
		server = create_test_server()
		with (
			patch.object(BaseServer, "_add_glass_file", return_value=Mock(status="Success")),
			patch("press.press.doctype.server.server.send_raven_message") as send_raven_message,
		):
			server._restore_glass_file()
		send_raven_message.assert_not_called()

	def _one_server_of_each_type(self):
		"""App, database and proxy servers all inherit the Wazuh methods from BaseServer."""
		return [
			create_test_server(),
			create_test_database_server(),
			create_test_proxy_server(),
		]

	def _configure_wazuh(self, server="wazuh.example.com", version="4.12.0-1"):
		create_test_press_settings()
		frappe.db.set_single_value("Press Settings", "wazuh_server", server)
		frappe.db.set_single_value("Press Settings", "wazuh_agent_version", version)

	def _servers_given_wazuh_installs(self, batch_size=10_000):
		with (
			patch("press.press.doctype.server.server.WAZUH_INSTALL_BATCH_SIZE", batch_size),
			patch.object(BaseServer, "install_wazuh_agent", autospec=True) as install_wazuh_agent,
		):
			install_missing_wazuh_agents()
		return {call.args[0].name for call in install_wazuh_agent.call_args_list}

	def test_wazuh_agent_installed_during_setup_when_manager_configured(self):
		self._configure_wazuh()

		for server in self._one_server_of_each_type():
			with self.subTest(server_type=server.doctype):
				with patch.object(BaseServer, "install_wazuh_agent") as install_wazuh_agent:
					server.install_wazuh_agent_if_configured()
				install_wazuh_agent.assert_called_once()

	def test_wazuh_agent_not_installed_during_setup_when_agent_version_unset(self):
		self._configure_wazuh(version="")
		server = create_test_server()
		with patch.object(BaseServer, "install_wazuh_agent") as install_wazuh_agent:
			server.install_wazuh_agent_if_configured()
		install_wazuh_agent.assert_not_called()

	def test_install_wazuh_agent_raises_when_agent_version_unset(self):
		self._configure_wazuh(version="")
		server = create_test_server()
		with self.assertRaisesRegex(frappe.ValidationError, "Wazuh Agent Version"):
			server.install_wazuh_agent()

	def test_install_wazuh_agent_stamp_does_not_break_a_later_save_of_the_same_doc(self):
		"""Create Server's set_additional_config saves the doc right after this step."""
		self._configure_wazuh()
		server = create_test_server()
		with patch("press.press.doctype.server.server.frappe.enqueue_doc"):
			server.install_wazuh_agent()
		server.save()
		self.assertIsNotNone(server.wazuh_install_last_attempt)

	def test_install_passes_pinned_wazuh_agent_version_to_playbook(self):
		server = create_test_server()
		with patch("press.press.doctype.server.server.Ansible") as Ansible:
			Ansible.return_value.run.return_value = Mock(status="Success")
			server._install_wazuh_agent("wazuh.example.com", "4.12.0-1")
		self.assertEqual(Ansible.call_args.kwargs["variables"]["wazuh_agent_version"], "4.12.0-1")

	def test_set_additional_config_enqueues_the_sctp_block_on_the_server(self):
		server = create_test_server()
		with patch("press.press.doctype.server.server.frappe.enqueue_doc") as enqueue_doc:
			server.set_additional_config()
		enqueue_doc.assert_any_call("Server", server.name, "_block_sctp")

	def test_block_sctp_runs_the_block_sctp_playbook_on_the_server(self):
		server = create_test_server()
		with patch("press.press.doctype.server.server.Ansible") as Ansible:
			server._block_sctp()
		self.assertEqual(Ansible.call_args.kwargs["playbook"], "block_sctp.yml")
		self.assertEqual(Ansible.call_args.kwargs["server"], server)
		Ansible.return_value.run.assert_called_once()

	def test_reconcile_installs_wazuh_agent_only_on_active_set_up_servers_without_it(self):
		self._configure_wazuh()
		missing = create_test_server()
		missing.db_set("is_server_setup", 1)
		installed = create_test_server()
		installed.db_set({"is_server_setup": 1, "is_wazuh_agent_installed": 1})
		not_set_up = create_test_server()
		not_set_up.db_set("is_server_setup", 0)
		broken = create_test_server()
		broken.db_set({"is_server_setup": 1, "status": "Broken"})
		self_hosted = create_test_server(is_self_hosted=True)
		self_hosted.db_set("is_server_setup", 1)

		installed_on = self._servers_given_wazuh_installs()

		self.assertIn(missing.name, installed_on)
		skipped = {installed.name, not_set_up.name, broken.name, self_hosted.name}
		self.assertTrue(installed_on.isdisjoint(skipped), installed_on & skipped)

	def test_reconcile_skips_wazuh_install_when_agent_version_unset(self):
		self._configure_wazuh(version="")
		create_test_server().db_set("is_server_setup", 1)
		self.assertEqual(self._servers_given_wazuh_installs(), set())

	def test_reconcile_installs_at_most_one_batch_of_wazuh_agents_per_run(self):
		self._configure_wazuh()
		for _ in range(2):
			create_test_server().db_set("is_server_setup", 1)
		self.assertEqual(len(self._servers_given_wazuh_installs(batch_size=1)), 1)

	def test_reconcile_retries_servers_the_wazuh_manager_has_no_record_of(self):
		"""A play can succeed without the agent registering. The flag alone must not excuse a server."""
		self._configure_wazuh()
		unregistered = create_test_server()
		unregistered.db_set(
			{"is_server_setup": 1, "is_wazuh_agent_installed": 1, "wazuh_agent_status": "unknown"}
		)
		connected = create_test_server()
		connected.db_set(
			{"is_server_setup": 1, "is_wazuh_agent_installed": 1, "wazuh_agent_status": "active"}
		)

		installed_on = self._servers_given_wazuh_installs()

		self.assertIn(unregistered.name, installed_on)
		self.assertNotIn(connected.name, installed_on)

	def test_reconcile_leaves_registered_but_unreachable_wazuh_agents_alone(self):
		"""A re-install cannot repair a registered agent that cannot reach the manager."""
		self._configure_wazuh()
		never_connected = create_test_server()
		never_connected.db_set(
			{
				"is_server_setup": 1,
				"is_wazuh_agent_installed": 1,
				"wazuh_agent_status": "never_connected",
			}
		)
		self.assertNotIn(never_connected.name, self._servers_given_wazuh_installs())

	def test_install_forces_enrollment_only_when_the_manager_has_no_record_of_the_agent(self):
		"""A stale key on disk would otherwise make the repair play skip agent-auth."""
		for status, forced in (("unknown", True), ("never_connected", False), (None, False)):
			with self.subTest(wazuh_agent_status=status):
				server = create_test_server()
				server.db_set("wazuh_agent_status", status)
				server.reload()
				with patch("press.press.doctype.server.server.Ansible") as Ansible:
					Ansible.return_value.run.return_value = Mock(status="Success")
					server._install_wazuh_agent("wazuh.example.com", "4.12.0-1")
				variables = Ansible.call_args.kwargs["variables"]
				self.assertEqual(variables["wazuh_force_enrollment"], forced)

	def test_reconcile_installs_rest_of_batch_when_one_server_cannot_be_enqueued(self):
		"""One overloaded queue or broken server must not cost the other servers their turn."""
		self._configure_wazuh()
		servers = [create_test_server() for _ in range(3)]
		for server in servers:
			server.db_set("is_server_setup", 1)
		failing = servers[0].name

		def install(self):
			if self.name == failing:
				raise frappe.QueueOverloaded("Too many queued background jobs")

		with (
			patch.object(BaseServer, "install_wazuh_agent", autospec=True, side_effect=install) as called,
			patch("press.press.doctype.server.server.log_error") as log_error,
		):
			install_missing_wazuh_agents()

		attempted = {call.args[0].name for call in called.call_args_list}
		self.assertEqual(attempted, {server.name for server in servers})
		log_error.assert_called_once()

	def test_every_wazuh_server_type_has_wazuh_agent_fields(self):
		"""BaseServer.archive and the Wazuh jobs read these fields on every server type."""
		for server_type in WAZUH_SERVER_TYPES:
			with self.subTest(server_type=server_type):
				meta = frappe.get_meta(server_type)
				self.assertTrue(meta.has_field("is_wazuh_agent_installed"))
				self.assertTrue(meta.has_field("wazuh_agent_status"))
				self.assertTrue(meta.has_field("wazuh_install_last_attempt"))

	def test_reconcile_offers_the_longest_waiting_servers_first(self):
		"""Round robin. A server that keeps failing must not outrank one never tried.

		The waiting order must hold across server types too, not just within one, so the
		"Server" at the head of WAZUH_SERVER_TYPES is the one attempted most recently.
		"""
		self._configure_wazuh()
		# Created newest-attempt first, so creation order cannot pass for wait order
		recent = create_test_server()
		recent.db_set({"is_server_setup": 1, "wazuh_install_last_attempt": "2026-09-17 12:00:00"})
		stale = create_test_server()
		stale.db_set({"is_server_setup": 1, "wazuh_install_last_attempt": "2026-09-10 12:00:00"})
		never = create_test_database_server()
		never.db_set("is_server_setup", 1)

		with patch("press.press.doctype.server.server.WAZUH_INSTALL_BATCH_SIZE", 10_000):
			order = [name for _, name in servers_needing_wazuh_agent()]

		self.assertLess(order.index(never.name), order.index(stale.name))
		self.assertLess(order.index(stale.name), order.index(recent.name))

	def test_reconcile_does_not_let_one_server_type_take_every_batch(self):
		"""Every server starts untried, and those ties must not resolve by WAZUH_SERVER_TYPES order."""
		self._configure_wazuh()
		app_server = create_test_server()
		app_server.db_set("is_server_setup", 1)
		database_server = create_test_database_server()
		database_server.db_set("is_server_setup", 1)

		# Reversing stands in for the shuffle: ties must follow it, not the doctype order
		with patch("press.press.doctype.server.server.random.shuffle", lambda seq: seq.reverse()):
			order = [name for _, name in servers_needing_wazuh_agent()]

		self.assertLess(order.index(database_server.name), order.index(app_server.name))

	def test_install_records_the_attempt_even_when_the_enqueue_fails(self):
		"""An unqueueable server must still yield its turn, or it blocks the head of the queue."""
		self._configure_wazuh()
		server = create_test_server()

		with (
			patch("frappe.enqueue_doc", side_effect=frappe.QueueOverloaded),
			self.assertRaises(frappe.QueueOverloaded),
		):
			server.install_wazuh_agent()

		server.reload()
		self.assertIsNotNone(server.wazuh_install_last_attempt)

	def test_wazuh_agent_not_installed_during_setup_when_manager_unconfigured(self):
		self._configure_wazuh(server="")

		for server in self._one_server_of_each_type():
			with self.subTest(server_type=server.doctype):
				with patch.object(BaseServer, "install_wazuh_agent") as install_wazuh_agent:
					server.install_wazuh_agent_if_configured()
				install_wazuh_agent.assert_not_called()

	def test_install_marks_wazuh_agent_installed_on_successful_play(self):
		for server in self._one_server_of_each_type():
			with self.subTest(server_type=server.doctype):
				with patch("press.press.doctype.server.server.Ansible") as Ansible:
					Ansible.return_value.run.return_value = Mock(status="Success")
					server._install_wazuh_agent("wazuh.example.com", "4.12.0-1")
				server.reload()
				self.assertTrue(server.is_wazuh_agent_installed)

	def test_install_marks_wazuh_agent_installed_even_when_the_server_fails_validation(self):
		"""A save() here would let an unrelated validation error hide a successful play."""
		server = create_test_server()
		# Any full save of this server now raises "Please select Managed Database Service"
		server.db_set("is_managed_database", 1)

		with patch("press.press.doctype.server.server.Ansible") as Ansible:
			Ansible.return_value.run.return_value = Mock(status="Success")
			server._install_wazuh_agent("wazuh.example.com", "4.12.0-1")

		server.reload()
		self.assertTrue(server.is_wazuh_agent_installed)

	def test_uninstall_clears_wazuh_agent_installed_flag_and_status(self):
		for server in self._one_server_of_each_type():
			with self.subTest(server_type=server.doctype):
				server.db_set("is_wazuh_agent_installed", True)
				server.db_set("wazuh_agent_status", "active")
				with patch("press.press.doctype.server.server.Ansible") as Ansible:
					Ansible.return_value.run.return_value = Mock(status="Success")
					server._uninstall_wazuh_agent()
				server.reload()
				self.assertFalse(server.is_wazuh_agent_installed)
				self.assertIsNone(server.wazuh_agent_status)

	def test_uninstall_does_not_clobber_writes_made_during_the_play(self):
		"""The long play window must not clobber edits made concurrently (e.g. archival)."""
		server = create_test_server()
		server.db_set("is_wazuh_agent_installed", True)
		# A concurrent edit lands in the DB while the (mocked) play is "running".
		frappe.db.set_value("Server", server.name, "status", "Broken")

		with patch("press.press.doctype.server.server.Ansible") as Ansible:
			Ansible.return_value.run.return_value = Mock(status="Success")
			server._uninstall_wazuh_agent()

		server.reload()
		self.assertFalse(server.is_wazuh_agent_installed)
		self.assertEqual(server.status, "Broken")

	def test_uninstall_is_noop_when_wazuh_agent_not_installed(self):
		for server in self._one_server_of_each_type():
			with self.subTest(server_type=server.doctype):
				server.db_set("is_wazuh_agent_installed", False)
				with patch("press.press.doctype.server.server.Ansible") as Ansible:
					server._uninstall_wazuh_agent()
				Ansible.return_value.run.assert_not_called()

	def test_setup_auditd_marks_auditd_setup_on_successful_play(self):
		for server in self._one_server_of_each_type():
			with self.subTest(server_type=server.doctype):
				with patch("press.press.doctype.server.server.Ansible") as Ansible:
					Ansible.return_value.run.return_value = Mock(status="Success")
					server._setup_auditd()
				server.reload()
				self.assertTrue(server.is_auditd_setup)

	def test_base_playbook_marks_auditd_setup_except_for_self_hosted(self):
		"""The base setup playbooks bundle auditd; their self-hosted variants do not."""
		for server in self._one_server_of_each_type():
			with self.subTest(server_type=server.doctype):
				server.is_self_hosted = 0
				server.is_auditd_setup = False
				server.set_auditd_setup_from_base_playbook()
				self.assertTrue(server.is_auditd_setup)

				server.is_self_hosted = 1
				server.is_auditd_setup = False
				server.set_auditd_setup_from_base_playbook()
				self.assertFalse(server.is_auditd_setup)

	def test_backup_streaming_enabled_after_rclone_play_succeeds(self):
		server = create_test_server()
		self.assertFalse(server.stream_backups)

		with patch("press.press.doctype.server.server.Ansible") as Ansible:
			Ansible.return_value.run.return_value = Mock(status="Success")
			server.enable_backup_streaming()

		server.reload()
		self.assertTrue(server.stream_backups)

	def test_backup_streaming_stays_disabled_when_rclone_play_fails(self):
		"""The agent rejects a streamed backup when rclone is missing."""
		server = create_test_server()

		with patch("press.press.doctype.server.server.Ansible") as Ansible:
			Ansible.return_value.run.return_value = Mock(status="Failure")
			server.enable_backup_streaming()

		server.reload()
		self.assertFalse(server.stream_backups)

	def test_backup_streaming_stays_disabled_when_rclone_play_errors_out(self):
		"""An unreachable server logs the failure instead of raising."""
		server = create_test_server()

		with (
			patch("press.press.doctype.server.server.Ansible") as Ansible,
			patch("press.press.doctype.server.server.log_error") as log_error,
		):
			Ansible.return_value.run.side_effect = Exception("Connection refused")
			server.enable_backup_streaming()

		log_error.assert_called_once()
		server.reload()
		self.assertFalse(server.stream_backups)

	@patch.object(BaseServer, "_archive", new=Mock())
	@patch.object(BaseServer, "disable_subscription", new=Mock())
	def test_archival_uninstalls_wazuh_agent_when_installed(self):
		server = create_test_server()
		server.db_set("is_wazuh_agent_installed", True)
		with patch.object(BaseServer, "uninstall_wazuh_agent") as uninstall_wazuh_agent:
			server.archive()
		uninstall_wazuh_agent.assert_called_once()

	@patch.object(BaseServer, "_archive", new=Mock())
	@patch.object(BaseServer, "disable_subscription", new=Mock())
	def test_archival_skips_wazuh_uninstall_when_not_installed(self):
		server = create_test_server()
		server.db_set("is_wazuh_agent_installed", False)
		with patch.object(BaseServer, "uninstall_wazuh_agent") as uninstall_wazuh_agent:
			server.archive()
		uninstall_wazuh_agent.assert_not_called()

	@patch.object(BaseServer, "_archive", new=Mock())
	@patch.object(BaseServer, "disable_subscription", new=Mock())
	def test_archival_deregisters_wazuh_agent_when_api_configured(self):
		create_test_press_settings()
		frappe.db.set_single_value("Press Settings", "wazuh_api_url", "https://wazuh.example.com:55000")
		server = create_test_server()
		with patch.object(BaseServer, "deregister_wazuh_agent") as deregister_wazuh_agent:
			server.archive()
		deregister_wazuh_agent.assert_called_once()

	@patch.object(BaseServer, "_archive", new=Mock())
	@patch.object(BaseServer, "disable_subscription", new=Mock())
	def test_archival_skips_wazuh_deregister_when_api_unconfigured(self):
		create_test_press_settings()
		frappe.db.set_single_value("Press Settings", "wazuh_api_url", "")
		server = create_test_server()
		with patch.object(BaseServer, "deregister_wazuh_agent") as deregister_wazuh_agent:
			server.archive()
		deregister_wazuh_agent.assert_not_called()

	def test_sync_wazuh_agent_status_updates_installed_servers_from_manager(self):
		create_test_press_settings()
		frappe.db.set_single_value("Press Settings", "wazuh_api_url", "https://wazuh.example.com:55000")
		server = create_test_server()
		server.db_set("is_wazuh_agent_installed", True)

		with patch("press.press.doctype.server.server.WazuhManager") as WazuhManager:
			WazuhManager.return_value.agent_statuses.return_value = {server.name: "active"}
			sync_wazuh_agent_status()

		self.assertEqual(frappe.db.get_value("Server", server.name, "wazuh_agent_status"), "active")

	def test_sync_wazuh_agent_status_marks_missing_agents_unknown(self):
		create_test_press_settings()
		frappe.db.set_single_value("Press Settings", "wazuh_api_url", "https://wazuh.example.com:55000")
		server = create_test_server()
		server.db_set("is_wazuh_agent_installed", True)

		with patch("press.press.doctype.server.server.WazuhManager") as WazuhManager:
			WazuhManager.return_value.agent_statuses.return_value = {}
			sync_wazuh_agent_status()

		self.assertEqual(frappe.db.get_value("Server", server.name, "wazuh_agent_status"), "unknown")

	def test_sync_wazuh_agent_status_skips_archived_servers(self):
		"""An archived server must not be re-stamped every run once the agent is gone."""
		create_test_press_settings()
		frappe.db.set_single_value("Press Settings", "wazuh_api_url", "https://wazuh.example.com:55000")
		server = create_test_server()
		server.db_set("is_wazuh_agent_installed", True)
		server.db_set("wazuh_agent_status", "active")
		server.db_set("status", "Archived")

		with patch("press.press.doctype.server.server.WazuhManager") as WazuhManager:
			WazuhManager.return_value.agent_statuses.return_value = {}
			sync_wazuh_agent_status()

		self.assertEqual(frappe.db.get_value("Server", server.name, "wazuh_agent_status"), "active")

	def test_wazuh_manager_delete_agent_deletes_looked_up_agent_by_id(self):
		from press.wazuh import WazuhManager

		settings = create_test_press_settings()
		settings.wazuh_api_url = "https://wazuh.example.com:55000"
		settings.wazuh_api_username = "user"
		settings.wazuh_api_password = "pass"  # pragma: allowlist secret
		settings.wazuh_api_verify_tls = 0
		settings.save()

		with patch("press.wazuh.requests") as requests:
			requests.post.return_value.json.return_value = {"data": {"token": "t"}}
			requests.request.return_value.json.return_value = {
				"data": {"affected_items": [{"id": "003", "name": "wazuh-target"}]}
			}
			WazuhManager().delete_agent("wazuh-target")

		delete_call = requests.request.call_args_list[-1]
		self.assertEqual(delete_call.args[0], "DELETE")
		self.assertEqual(delete_call.kwargs["params"]["agents_list"], "003")

	def test_wazuh_manager_delete_agent_ignores_non_exact_name_match(self):
		"""A crafted name that broadens the `q` filter must not delete a different agent."""
		from press.wazuh import WazuhManager

		settings = create_test_press_settings()
		settings.wazuh_api_url = "https://wazuh.example.com:55000"
		settings.wazuh_api_username = "user"
		settings.wazuh_api_password = "pass"  # pragma: allowlist secret
		settings.wazuh_api_verify_tls = 0
		settings.save()

		with patch("press.wazuh.requests") as requests:
			requests.post.return_value.json.return_value = {"data": {"token": "t"}}
			# The filter resolved to a different agent ("victim") than the requested name.
			requests.request.return_value.json.return_value = {
				"data": {"affected_items": [{"id": "003", "name": "victim"}]}
			}
			WazuhManager().delete_agent("victim;status=active")

		methods = [call.args[0] for call in requests.request.call_args_list]
		self.assertNotIn("DELETE", methods)


@patch.object(BaseServer, "after_insert", new=Mock())
class TestSSHCommand(FrappeTestCase):
	def setUp(self):
		from press.press.doctype.cluster.test_cluster import create_test_cluster

		create_test_press_settings().db_set("domain", "fc.dev")
		self.cluster = create_test_cluster(name="Mumbai").name

	def tearDown(self):
		frappe.db.rollback()

	def test_ssh_command_hops_through_press_server_and_proxy_server(self):
		proxy_server = create_test_proxy_server(cluster=self.cluster)
		server = create_test_server(proxy_server=proxy_server.name, cluster=self.cluster)
		create_test_proxy_server(hostname="other", cluster=self.cluster)  # must not be picked

		self.assertEqual(
			server.get_ssh_command(),
			f"ssh frappe@fc.dev -t 'ssh -J root@{proxy_server.name} root@{server.name}'",
		)

	def test_ssh_command_uses_ssh_user_and_port_of_server(self):
		proxy_server = create_test_proxy_server(cluster=self.cluster)
		server = create_test_server(proxy_server=proxy_server.name, cluster=self.cluster)
		server.db_set({"ssh_user": "ubuntu", "ssh_port": 2222})
		server.reload()

		self.assertEqual(
			server.get_ssh_command(),
			f"ssh frappe@fc.dev -t 'ssh -J root@{proxy_server.name} ubuntu@{server.name} -p 2222'",
		)


@patch.object(BaseServer, "after_insert", new=Mock())
class TestServerListSearch(FrappeTestCase):
	"""The servers list must find a server by either of the labels it shows: title or name."""

	def setUp(self):
		self.team = create_test_press_admin_team()
		self.server = create_test_server(team=self.team.name)
		self.server.db_set("title", "Navi Mumbai Production")
		self.other_server = create_test_server(team=self.team.name)
		self.other_server.db_set("title", "Frankfurt Production")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def search(self, term: str) -> list[str]:
		frappe.set_user(self.team.user)
		before_request()  # puts the request-scoped team in place
		return [row.name for row in get_list("Server", fields=["name"], filters={"_search": term})]

	def test_part_of_the_title_finds_only_that_server(self):
		self.assertEqual(self.search("navi mumbai"), [self.server.name])

	def test_part_of_the_name_finds_only_that_server(self):
		hostname = self.server.name.split(".")[0]

		self.assertEqual(self.search(hostname), [self.server.name])

	def test_a_server_without_a_title_is_still_found_by_its_name(self):
		self.server.db_set("title", None)
		hostname = self.server.name.split(".")[0]

		self.assertEqual(self.search(hostname), [self.server.name])


@patch("press.press.doctype.bench.bench.frappe.db.commit", new=MagicMock)
@patch.object(BaseServer, "after_insert", new=Mock())
class TestArchiveBenches(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_archiving_server_with_terminated_machine_stops_billing(self):
		create_test_press_settings()
		server = create_test_server(plan=create_test_server_plan().name)
		frappe.db.set_value("Virtual Machine", server.virtual_machine, "status", "Terminated")

		server.archive()

		self.assertEqual(frappe.db.get_value("Server", server.name, "status"), "Archived")
		self.assertFalse(server.subscription.enabled)

	def test_broken_bench_left_on_server_is_archived_instead_of_blocking_the_drop(self):
		bench = create_test_bench()
		bench.db_set("status", "Broken")
		server = Server("Server", bench.server)

		server.archive_benches()

		self.assertEqual(frappe.db.get_value("Bench", bench.name, "status"), "Archived")

	def test_ssh_user_of_archived_bench_is_removed_from_the_proxy(self):
		bench = create_test_bench()
		bench.db_set("is_ssh_proxy_setup", True)
		server = Server("Server", bench.server)

		with patch.object(Agent, "remove_ssh_user") as remove_ssh_user:
			server.archive_benches()

		self.assertEqual(remove_ssh_user.call_args.args[0].name, bench.name)

	def test_bench_that_still_has_a_site_is_not_archived(self):
		bench = create_test_bench()
		create_test_site(bench=bench.name)
		server = Server("Server", bench.server)

		self.assertRaisesRegex(ArchiveBenchError, "unarchived sites", server.archive_benches)
		self.assertEqual(frappe.db.get_value("Bench", bench.name, "status"), "Active")

	def test_no_bench_is_archived_when_a_later_bench_still_has_a_site(self):
		server = create_test_server()
		empty_bench = create_test_bench(server=server.name)
		bench_with_site = create_test_bench(server=server.name)
		create_test_site(bench=bench_with_site.name)
		# Benches are read in `modified desc` order, so pin the empty one first.
		frappe.db.set_value("Bench", empty_bench.name, "modified", "2026-01-02", update_modified=False)
		frappe.db.set_value("Bench", bench_with_site.name, "modified", "2026-01-01", update_modified=False)

		self.assertRaisesRegex(
			ArchiveBenchError, "unarchived sites", Server("Server", server.name).archive_benches
		)

		statuses = frappe.get_all("Bench", {"server": server.name}, pluck="status")
		self.assertNotIn("Archived", statuses)


class TestServerDecommissionNotice(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_teams_with_active_sites_excludes_archived_but_includes_suspended(self):
		server = create_test_server()
		bench = create_test_bench(server=server.name)
		team_one = create_test_team()
		team_two = create_test_team()
		site_one = create_test_site(bench=bench.name, team=team_one.name)
		site_two = create_test_site(bench=bench.name, team=team_one.name)
		site_three = create_test_site(bench=bench.name, team=team_two.name)
		archived_site = create_test_site(bench=bench.name, team=team_one.name)
		archived_site.db_set("status", "Archived")
		# Suspended sites still live on the server, so their teams must be notified.
		suspended_site = create_test_site(bench=bench.name, team=team_one.name)
		suspended_site.db_set("status", "Suspended")

		teams = Server("Server", server.name).teams_with_active_sites()

		self.assertEqual(set(teams), {team_one.name, team_two.name})
		self.assertEqual(
			sorted(teams[team_one.name]), sorted([site_one.name, site_two.name, suspended_site.name])
		)
		self.assertEqual(teams[team_two.name], [site_three.name])
		self.assertNotIn(archived_site.name, teams[team_one.name])
		self.assertIn(suspended_site.name, teams[team_one.name])

	def test_teams_with_active_sites_ignores_sites_on_other_servers(self):
		server = create_test_server()
		other_server = create_test_server()
		team = create_test_team()
		create_test_site(bench=create_test_bench(server=server.name).name, team=team.name)
		other_site = create_test_site(bench=create_test_bench(server=other_server.name).name, team=team.name)

		teams = Server("Server", server.name).teams_with_active_sites()

		self.assertNotIn(other_site.name, teams[team.name])

	def test_notify_teams_before_decommission_sends_one_email_per_team_with_migration_details(self):
		server = create_test_server()
		bench = create_test_bench(server=server.name)
		team_one = create_test_team()
		team_two = create_test_team()
		create_test_site(bench=bench.name, team=team_one.name)
		create_test_site(bench=bench.name, team=team_one.name)
		create_test_site(bench=bench.name, team=team_two.name)

		with patch.object(frappe, "sendmail") as sendmail:
			Server("Server", server.name).notify_teams_before_decommission(
				deadline="October 10",
				migration_window="Saturday-Sunday, October 10-11",
				migration_start_time="1:00 AM IST",
				expected_downtime="about an hour or more",
				recommended_destination="Mumbai, India",
			)

		self.assertEqual(sendmail.call_count, 2)
		calls_by_team = {call.kwargs["reference_name"]: call.kwargs for call in sendmail.call_args_list}
		self.assertEqual(set(calls_by_team), {team_one.name, team_two.name})

		team_one_call = calls_by_team[team_one.name]
		self.assertTrue(team_one_call["recipients"])
		self.assertEqual(team_one_call["template"], "server_decommission_migration")
		self.assertEqual(team_one_call["args"]["server"], server.name)
		self.assertEqual(team_one_call["args"]["site_count"], 2)
		self.assertEqual(team_one_call["args"]["deadline"], "October 10")
		self.assertEqual(team_one_call["args"]["action_url"], "https://cloud.frappe.io/dashboard")
		self.assertEqual(team_one_call["args"]["recommended_destination"], "Mumbai, India")
		self.assertIn("disk capacity", team_one_call["args"]["reason"])
		self.assertEqual(calls_by_team[team_two.name]["args"]["site_count"], 1)

	def test_notify_teams_before_decommission_uses_custom_reason(self):
		server = create_test_server()
		bench = create_test_bench(server=server.name)
		create_test_site(bench=bench.name, team=create_test_team().name)

		with patch.object(frappe, "sendmail") as sendmail:
			Server("Server", server.name).notify_teams_before_decommission(
				deadline="October 10",
				migration_window="the weekend of October 10-11",
				migration_start_time="1:00 AM IST",
				expected_downtime="about an hour or more",
				reason="It is being retired as part of a hardware refresh.",
			)

		self.assertEqual(
			sendmail.call_args.kwargs["args"]["reason"],
			"It is being retired as part of a hardware refresh.",
		)

	def test_notify_teams_before_decommission_falls_back_to_team_user_without_communication_info(self):
		server = create_test_server()
		bench = create_test_bench(server=server.name)
		team = create_test_team()
		create_test_site(bench=bench.name, team=team.name)

		with patch.object(frappe, "sendmail") as sendmail:
			Server("Server", server.name).notify_teams_before_decommission(
				deadline="October 10",
				migration_window="the weekend of October 10-11",
				migration_start_time="1:00 AM IST",
				expected_downtime="about an hour or more",
			)

		team_user = frappe.db.get_value("Team", team.name, "user")
		self.assertEqual(sendmail.call_args.kwargs["recipients"], [team_user])

	def test_notify_teams_before_decommission_skips_teams_without_recipients(self):
		server = create_test_server()
		bench = create_test_bench(server=server.name)
		team = create_test_team()
		create_test_site(bench=bench.name, team=team.name)

		with (
			patch(
				"press.press.doctype.server.server.get_communication_info",
				return_value=[],
			),
			patch.object(frappe, "sendmail") as sendmail,
		):
			Server("Server", server.name).notify_teams_before_decommission(
				deadline="October 10",
				migration_window="Saturday-Sunday, October 10-11",
				migration_start_time="1:00 AM IST",
				expected_downtime="about an hour or more",
			)

		sendmail.assert_not_called()

	def test_notify_teams_before_decommission_prints_progress_when_verbose(self):
		server = create_test_server()
		bench = create_test_bench(server=server.name)
		team = create_test_team()
		create_test_site(bench=bench.name, team=team.name)

		with (
			patch.object(frappe, "sendmail", new=Mock()),
			patch("builtins.print") as mock_print,
		):
			Server("Server", server.name).notify_teams_before_decommission(
				deadline="October 10",
				migration_window="Saturday-Sunday, October 10-11",
				migration_start_time="1:00 AM IST",
				expected_downtime="about an hour or more",
				verbose=True,
			)

		printed = " ".join(str(call.args[0]) for call in mock_print.call_args_list)
		self.assertIn(server.name, printed)
		self.assertIn(team.name, printed)

	def test_notify_teams_before_decommission_is_silent_without_verbose(self):
		server = create_test_server()
		bench = create_test_bench(server=server.name)
		create_test_site(bench=bench.name, team=create_test_team().name)

		with (
			patch.object(frappe, "sendmail", new=Mock()),
			patch("builtins.print") as mock_print,
		):
			Server("Server", server.name).notify_teams_before_decommission(
				deadline="October 10",
				migration_window="Saturday-Sunday, October 10-11",
				migration_start_time="1:00 AM IST",
				expected_downtime="about an hour or more",
			)

		mock_print.assert_not_called()

	# The parameters the notify tests pass, matching notify_teams_before_decommission defaults.
	NOTICE_KWARGS: typing.ClassVar[dict] = {
		"deadline": "October 10",
		"migration_window": "the weekend of October 10-11",
		"migration_start_time": "1:00 AM IST",
		"expected_downtime": "about an hour or more",
	}

	def _notice_args(self, server_name: str) -> dict:
		return {
			"server": server_name,
			"action_url": "https://cloud.frappe.io/dashboard",
			"reason": "It runs on DigitalOcean and has reached its disk capacity limits.",
			"recommended_destination": None,
			**self.NOTICE_KWARGS,
		}

	def _notice_message_id(self, server_name: str, team: str) -> str:
		return Server("Server", server_name).decommission_notice_message_id(
			team, self._notice_args(server_name)
		)

	def _insert_decommission_email_queue(self, message_id: str, status: str = "Sent"):
		return frappe.get_doc(
			{
				"doctype": "Email Queue",
				"sender": "notifications@frappe.io",
				"message": "sent",
				"status": status,
				"message_id": message_id,
			}
		).insert(ignore_permissions=True)

	def test_decommission_notice_message_id_changes_with_parameters(self):
		server = create_test_server()
		team = create_test_team()
		base = self._notice_args(server.name)
		server_doc = Server("Server", server.name)

		same = server_doc.decommission_notice_message_id(team.name, base)
		changed = server_doc.decommission_notice_message_id(team.name, {**base, "deadline": "October 25"})
		other_team = server_doc.decommission_notice_message_id(create_test_team().name, base)

		self.assertEqual(same, server_doc.decommission_notice_message_id(team.name, base))
		self.assertNotEqual(same, changed)
		self.assertNotEqual(same, other_team)

	def test_check_duplicate_dispatch_within_days_detects_recent_send(self):
		server = create_test_server()
		team = create_test_team()
		message_id = self._notice_message_id(server.name, team.name)
		email_queue = self._insert_decommission_email_queue(message_id)

		duplicate = Server("Server", server.name).check_duplicate_dispatch_within_days(message_id, 15)

		self.assertIsNotNone(duplicate)
		self.assertEqual(duplicate.name, email_queue.name)

	def test_check_duplicate_dispatch_within_days_ignores_send_older_than_window(self):
		server = create_test_server()
		team = create_test_team()
		message_id = self._notice_message_id(server.name, team.name)
		email_queue = self._insert_decommission_email_queue(message_id)
		email_queue.db_set(
			"creation", frappe.utils.add_days(frappe.utils.now_datetime(), -20), update_modified=False
		)

		self.assertIsNone(Server("Server", server.name).check_duplicate_dispatch_within_days(message_id, 15))

	def test_check_duplicate_dispatch_within_days_ignores_different_message_id(self):
		server = create_test_server()
		self._insert_decommission_email_queue("decommission-notice-other@frappecloud.com")

		self.assertIsNone(
			Server("Server", server.name).check_duplicate_dispatch_within_days(
				self._notice_message_id(server.name, create_test_team().name), 15
			)
		)

	def test_check_duplicate_dispatch_within_days_ignores_failed_send(self):
		server = create_test_server()
		team = create_test_team()
		message_id = self._notice_message_id(server.name, team.name)
		self._insert_decommission_email_queue(message_id, status="Error")

		self.assertIsNone(Server("Server", server.name).check_duplicate_dispatch_within_days(message_id, 15))

	def test_notify_teams_before_decommission_resends_after_failed_dispatch(self):
		server = create_test_server()
		bench = create_test_bench(server=server.name)
		team = create_test_team()
		create_test_site(bench=bench.name, team=team.name)
		self._insert_decommission_email_queue(self._notice_message_id(server.name, team.name), status="Error")

		with patch.object(frappe, "sendmail") as sendmail:
			Server("Server", server.name).notify_teams_before_decommission(**self.NOTICE_KWARGS)

		sendmail.assert_called_once()

	def test_notify_teams_before_decommission_skips_team_notified_within_duplicate_window(self):
		server = create_test_server()
		bench = create_test_bench(server=server.name)
		team = create_test_team()
		create_test_site(bench=bench.name, team=team.name)
		self._insert_decommission_email_queue(self._notice_message_id(server.name, team.name))

		with patch.object(frappe, "sendmail") as sendmail:
			Server("Server", server.name).notify_teams_before_decommission(**self.NOTICE_KWARGS)

		sendmail.assert_not_called()

	def test_notify_teams_before_decommission_verbose_reports_duplicate_with_date_and_link(self):
		server = create_test_server()
		bench = create_test_bench(server=server.name)
		team = create_test_team()
		create_test_site(bench=bench.name, team=team.name)
		email_queue = self._insert_decommission_email_queue(self._notice_message_id(server.name, team.name))

		with (
			patch.object(frappe, "sendmail", new=Mock()),
			patch("builtins.print") as mock_print,
		):
			Server("Server", server.name).notify_teams_before_decommission(verbose=True, **self.NOTICE_KWARGS)

		printed = " ".join(str(call.args[0]) for call in mock_print.call_args_list)
		self.assertIn("not sending this as already sent on", printed)
		self.assertIn(email_queue.name, printed)


class TestAgentVolume(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_setup_agent_volume_starts_press_job(self):
		server = create_test_server()
		with patch.object(Server, "run_press_job") as run_press_job:
			server.setup_agent_volume()
		run_press_job.assert_called_once_with("Setup Agent Volume")

	def test_setup_agent_volume_refused_on_server_with_data_volume_even_if_unmounted(self):
		server = create_test_server()
		server.has_data_volume = 1  # Set directly; the test VM's fetch_from overwrites the helper argument
		with (
			patch.object(Server, "run_press_job") as run_press_job,
			self.assertRaisesRegex(frappe.ValidationError, "This server has a data volume"),
		):
			server.setup_agent_volume()
		run_press_job.assert_not_called()

	def test_setup_agent_volume_runs_agent_volume_playbook(self):
		server = create_test_server()
		with patch("press.press.doctype.server.server.Ansible") as Ansible:
			Ansible.return_value.run.return_value = Mock(status="Success")
			server._setup_agent_volume()
		self.assertEqual(Ansible.call_args.kwargs["playbook"], "agent_volume.yml")

	def test_successful_unified_server_setup_marks_both_servers_set_up(self):
		"""Setup Unified Server shows only while is_server_setup is off, so a server in use must not show it."""
		server = create_test_server()
		frappe.db.set_value("Database Server", server.database_server, "memory_allocator", "System")
		with (
			patch("press.press.doctype.server.server.Ansible") as Ansible,
			patch.object(Server, "get_certificate"),
			patch.object(Server, "get_log_server", return_value=(None, None)),
			patch.object(Server, "get_nat_gateway_ip", return_value=None),
			patch("press.press.doctype.database_server.database_server.DatabaseServer._get_config"),
		):
			Ansible.return_value.run.return_value = Mock(status="Success")
			server._setup_unified_server()

		self.assertEqual(Ansible.call_args.kwargs["playbook"], "unified_server.yml")
		self.assertEqual(
			frappe.db.get_value("Server", server.name, ["status", "is_server_setup"]), ("Active", 1)
		)
		self.assertEqual(frappe.db.get_value("Database Server", server.database_server, "is_server_setup"), 1)

	def test_restore_agent_directory_runs_restore_playbook(self):
		server = create_test_server()
		with patch("press.press.doctype.server.server.Ansible") as Ansible:
			Ansible.return_value.run.return_value = Mock(status="Success")
			server._restore_agent_directory()
		self.assertEqual(Ansible.call_args.kwargs["playbook"], "restore_agent_directory.yml")

	def test_setup_agent_volume_raises_with_play_name_when_play_fails(self):
		server = create_test_server()
		with patch("press.press.doctype.server.server.Ansible") as Ansible:
			Ansible.return_value.run.return_value = Mock(status="Failure")
			Ansible.return_value.run.return_value.name = "play-1"  # Mock(name=) only sets the repr
			with self.assertRaisesRegex(Exception, "agent_volume.yml failed .* See Ansible Play play-1"):
				server._setup_agent_volume()

	def test_reset_agent_volume_passes_size_from_dialog_to_playbook_in_mebibytes(self):
		server = create_test_server()
		with (
			patch("press.press.doctype.server.server.frappe.enqueue_doc", new=foreground_enqueue_doc),
			patch("press.press.doctype.server.server.Ansible") as Ansible,
		):
			Ansible.return_value.run.return_value = Mock(status="Success")
			server.reset_agent_volume("2.5")
		self.assertEqual(Ansible.call_args.kwargs["playbook"], "reset_agent_volume.yml")
		self.assertEqual(Ansible.call_args.kwargs["variables"], {"agent_volume_size": 2560})

	def test_reset_agent_volume_refuses_less_than_1_gb(self):
		server = create_test_server()
		with (
			patch("press.press.doctype.server.server.frappe.enqueue_doc") as enqueue_doc,
			self.assertRaisesRegex(frappe.ValidationError, "must be 1 GB or more"),
		):
			server.reset_agent_volume("0.5")
		enqueue_doc.assert_not_called()


class TestAddToPublicGroups(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_add_to_public_groups_skips_groups_on_end_of_life_versions(self):
		app = create_test_app()
		eol_group = create_test_release_group([app], public=True, frappe_version="Version 14")
		stable_group = create_test_release_group([app], public=True, frappe_version="Version 15")
		frappe.db.set_value("Frappe Version", "Version 14", "status", "End of Life")
		frappe.db.set_value("Frappe Version", "Version 15", "status", "Stable")
		server = create_test_server(public=True)

		with patch(
			"press.press.doctype.release_group.release_group.ReleaseGroup.add_server", autospec=True
		) as add_server:
			Server("Server", server.name).add_to_public_groups()

		groups = {call.args[0].name for call in add_server.call_args_list}
		self.assertIn(stable_group.name, groups)
		self.assertNotIn(eol_group.name, groups)


@patch("press.press.doctype.server.server.frappe.db.commit", new=MagicMock)
@patch("boto3.client")
class TestAWSStaticIP(FrappeTestCase):
	def setUp(self):
		cluster = create_test_cluster()
		self.server = create_test_server(cluster=cluster.name, provider="AWS EC2")
		frappe.db.set_value("Server", self.server.name, {"ip": None, "nat_server": "nat1.fc.dev"})
		self.server.reload()

	def tearDown(self):
		frappe.db.rollback()

	def mock_ec2(self, boto3_client):
		ec2 = boto3_client.return_value
		ec2.describe_addresses.return_value = {"Addresses": []}
		ec2.allocate_address.return_value = {"AllocationId": "eipalloc-test", "PublicIp": "203.0.113.10"}
		ec2.associate_address.return_value = {"AssociationId": "eipassoc-test"}
		return ec2

	def has_failure_comment(self, text):
		return frappe.db.exists(
			"Comment",
			{
				"reference_doctype": "Server",
				"reference_name": self.server.name,
				"content": ("like", f"Get Static IP failed:%{text}%"),
			},
		)

	def test_get_static_ip_on_aws_queues_the_job_and_returns_a_queued_message(self, boto3_client):
		with patch("press.press.doctype.server.server.frappe.enqueue_doc") as enqueue_doc:
			message = self.server.get_static_ip()

		enqueue_doc.assert_called_once()
		self.assertEqual(enqueue_doc.call_args.args[2], "get_aws_static_ip")
		self.assertEqual(enqueue_doc.call_args.kwargs["job_id"], f"get_static_ip||Server||{self.server.name}")
		self.assertIn("Queued the static IP job", message)
		boto3_client.assert_not_called()

	def test_aws_static_ip_on_nat_server_removes_nat_route_over_private_ip_before_vm_sync(self, boto3_client):
		self.mock_ec2(boto3_client)
		order = []
		with (
			patch("press.press.doctype.server.server.Ansible") as Ansible,
			patch.object(VirtualMachine, "sync", side_effect=lambda: order.append("sync")),
		):
			Ansible.return_value.run.side_effect = lambda: order.append("remove nat route") or Mock(
				status="Success"
			)
			self.server.get_aws_static_ip()

		self.assertEqual(order, ["remove nat route", "sync"])
		self.assertEqual(Ansible.call_args.kwargs["playbook"], "remove_nat_iptables.yml")
		self.assertIsNone(Ansible.call_args.kwargs["server"].ip)
		self.assertIsNone(frappe.db.get_value("Server", self.server.name, "nat_server"))

	@patch.object(BaseServer, "get_nat_gateway_ip", new=Mock(return_value="10.3.0.5"))
	def test_aws_static_ip_restores_nat_route_then_releases_ip_when_nat_route_removal_fails(
		self, boto3_client
	):
		ec2 = self.mock_ec2(boto3_client)
		with (
			patch("press.press.doctype.server.server.Ansible") as Ansible,
			patch.object(VirtualMachine, "sync") as sync,
		):
			Ansible.return_value.run.side_effect = [Mock(status="Failure"), Mock(status="Success")]
			with self.assertRaisesRegex(frappe.ValidationError, "Restored the NAT route and released"):
				self.server.get_aws_static_ip()

		playbooks = [call.kwargs["playbook"] for call in Ansible.call_args_list]
		self.assertEqual(playbooks, ["remove_nat_iptables.yml", "nat_iptables.yml"])
		ec2.disassociate_address.assert_called_once_with(AssociationId="eipassoc-test")
		ec2.release_address.assert_called_once_with(AllocationId="eipalloc-test")
		sync.assert_not_called()
		self.assertEqual(frappe.db.get_value("Server", self.server.name, "nat_server"), "nat1.fc.dev")
		self.assertTrue(self.has_failure_comment("Restored the NAT route and released the static IP"))

	@patch.object(BaseServer, "get_nat_gateway_ip", new=Mock(return_value="10.3.0.5"))
	def test_aws_static_ip_keeps_ip_attached_when_nat_route_can_be_neither_removed_nor_restored(
		self, boto3_client
	):
		ec2 = self.mock_ec2(boto3_client)
		with (
			patch("press.press.doctype.server.server.Ansible") as Ansible,
			patch.object(VirtualMachine, "sync") as sync,
		):
			Ansible.return_value.run.side_effect = [Mock(status="Failure"), Mock(status="Unreachable")]
			with self.assertRaisesRegex(frappe.ValidationError, "Kept the static IP attached"):
				self.server.get_aws_static_ip()

		ec2.disassociate_address.assert_not_called()
		ec2.release_address.assert_not_called()
		sync.assert_not_called()
		self.assertEqual(frappe.db.get_value("Server", self.server.name, "nat_server"), "nat1.fc.dev")
		self.assertTrue(self.has_failure_comment("Kept the static IP attached"))

	def test_aws_static_ip_without_nat_server_skips_nat_route_removal(self, boto3_client):
		self.mock_ec2(boto3_client)
		frappe.db.set_value("Server", self.server.name, "nat_server", None)
		self.server.reload()
		with (
			patch("press.press.doctype.server.server.Ansible") as Ansible,
			patch.object(VirtualMachine, "sync") as sync,
		):
			self.server.get_aws_static_ip()

		Ansible.assert_not_called()
		sync.assert_called_once()

	def test_aws_static_ip_retry_reuses_elastic_ip_left_attached_by_failed_run(self, boto3_client):
		ec2 = self.mock_ec2(boto3_client)
		ec2.describe_addresses.return_value = {
			"Addresses": [{"AllocationId": "eipalloc-earlier", "AssociationId": "eipassoc-earlier"}]
		}
		with (
			patch("press.press.doctype.server.server.Ansible") as Ansible,
			patch.object(VirtualMachine, "sync") as sync,
		):
			Ansible.return_value.run.return_value = Mock(status="Success")
			self.server.get_aws_static_ip()

		ec2.allocate_address.assert_not_called()
		ec2.associate_address.assert_not_called()
		self.assertEqual(Ansible.call_args.kwargs["playbook"], "remove_nat_iptables.yml")
		sync.assert_called_once()
		self.assertIsNone(frappe.db.get_value("Server", self.server.name, "nat_server"))


@patch.object(BaseServer, "after_insert", new=Mock())
@patch.object(BaseServer, "run_press_job", new=Mock())
@patch.object(Cluster, "check_machine_availability", new=Mock(return_value=True))
@patch.object(Cluster, "check_quota", new=Mock(return_value=True))
@patch.object(Team, "get_balance", new=Mock(return_value=1000))
class TestServerPlanChangeSpendingLimit(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		self.server = create_test_server(plan=create_test_server_plan().name, team=self.team.name)
		self.costlier_plan = create_test_server_plan()
		self.costlier_plan.db_set("price_usd", 250)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def change_to_costlier_plan(self, spending_limit: int):
		"""The server is on a $200 plan, and the costlier plan is $250."""
		self.team.db_set({"apply_limits": 1, "spending_limit": spending_limit})
		frappe.set_user(self.team.user)
		before_request()
		frappe.local.request = frappe._dict(method="POST", headers={})
		self.addCleanup(delattr, frappe.local, "request")
		run_doc_method(
			dt="Server",
			dn=self.server.name,
			method="change_plan",
			args={"plan": self.costlier_plan.name, "upgrade_disk": False},
		)

	def test_plan_upgrade_counts_only_the_price_increase_against_the_spending_limit(self):
		self.change_to_costlier_plan(spending_limit=300)

		self.assertEqual(frappe.db.get_value("Server", self.server.name, "plan"), self.costlier_plan.name)

	def test_plan_upgrade_is_blocked_when_the_price_increase_crosses_the_spending_limit(self):
		with self.assertRaisesRegex(frappe.ValidationError, "over your team's spending limit"):
			self.change_to_costlier_plan(spending_limit=240)
