# Copyright (c) 2019, Frappe and Contributors
# See license.txt

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest import mock
from unittest.mock import MagicMock, Mock, patch

import frappe
from frappe.model.naming import make_autoname
from frappe.tests.utils import FrappeTestCase

from press.api.server import all, change_plan, has_similar_enabled_plans, new, plans
from press.press.doctype.ansible_play.test_ansible_play import create_test_ansible_play
from press.press.doctype.cluster.cluster import Cluster
from press.press.doctype.cluster.test_cluster import create_test_cluster
from press.press.doctype.database_server.database_server import DatabaseServer
from press.press.doctype.database_server.test_database_server import create_test_database_server
from press.press.doctype.press_job.jobs.resize_server import ResizeServerJob
from press.press.doctype.proxy_server.test_proxy_server import create_test_proxy_server
from press.press.doctype.server.server import BaseServer, Server
from press.press.doctype.team.test_team import allow_server_creation, create_test_press_admin_team
from press.press.doctype.virtual_machine.virtual_machine import VirtualMachine
from press.press.doctype.virtual_machine_image.test_virtual_machine_image import (
	create_test_virtual_machine_image,
)
from press.press.doctype.virtual_machine_image.virtual_machine_image import (
	VirtualMachineImage,
)
from press.runner import Ansible
from press.utils.test import foreground_enqueue_doc_with_user

if TYPE_CHECKING:
	from press.press.doctype.press_job.press_job import PressJob


def create_test_server_plan(
	document_type: str,
	price_usd: float = 10.0,
	price_inr: float = 750.0,
	title: str | None = None,
	plan_name: str | None = None,
	platform: str = "x86_64",
	cluster: str | None = None,
	enabled: bool = True,
	legacy_plan: bool = False,
	roles: list[str] | None = None,
):
	"""Create test Plan doc."""
	plan_name = plan_name or f"Test {document_type} plan {make_autoname('.#')}"
	title = plan_name
	plan = frappe.get_doc(
		{
			"doctype": "Server Plan",
			"server_type": document_type,
			"name": plan_name,
			"title": title,
			"price_inr": price_inr,
			"price_usd": price_usd,
			"enabled": enabled,
			"legacy_plan": legacy_plan,
			"platform": platform,
			"cluster": cluster,
			"instance_type": "t2.micro",
			"roles": [{"role": role} for role in (roles or [])],
		}
	).insert(ignore_if_duplicate=True)
	plan.reload()
	return plan


def successful_provision(self: VirtualMachine):
	self.status = "Running"
	self.save()


def available_check_machine_availability(self: Cluster, machine_type: str, instance_id: str | None = None):
	return True


def unavailable_check_machine_availability(self: Cluster, machine_type: str, instance_id: str | None = None):
	return False


def successful_sync_with_memory(memory):
	def _sync(self):
		return successful_sync(self, memory)

	return _sync


def successful_sync(self: VirtualMachine, memory: int | None = None):
	self.status = "Running"
	if not self.volumes:
		self.append(
			"volumes", {"volume_id": "vol-123456", "size": 20, "volume_type": "gp2", "device": "/dev/sda1"}
		)
	if memory:
		self.ram = memory
	self.save()
	self.update_servers()


def successful_ping_ansible(self: BaseServer, *args, **kwargs):
	return create_test_ansible_play("Ping Server", "ping.yml", self.doctype, self.name)


def successful_upgrade_mariadb(self: DatabaseServer, *args, **kwargs):
	return create_test_ansible_play("Upgrade MariaDB", "upgrade_mariadb.yml", self.doctype, self.name)


def successful_upgrade_mariadb_patched(self: DatabaseServer, *args, **kwargs):
	return create_test_ansible_play(
		"Upgrade MariaDB Patched", "upgrade_mariadb_patched.yml", self.doctype, self.name
	)


def successful_tls_certificate(self: BaseServer, *args, **kwargs):
	return create_test_ansible_play("Setup TLS Certificates", "tls.yml", self.doctype, self.name)


def successful_update_agent_ansible(self: BaseServer, *args, **kwargs):
	return create_test_ansible_play("Update Agent", "update_agent.yml", self.doctype, self.name)


def successful_wait_for_cloud_init(self: BaseServer, *args, **kwargs):
	return create_test_ansible_play(
		"Wait for Cloud Init to finish", "wait_for_cloud_init.yml", self.doctype, self.name
	)


@patch.object(VirtualMachineImage, "client", new=MagicMock())
@patch.object(VirtualMachine, "client", new=MagicMock())
@patch.object(VirtualMachine, "provision", new=successful_provision)
@patch.object(VirtualMachine, "sync", new=successful_sync)
@patch.object(Ansible, "run", new=Mock())
@patch.object(BaseServer, "ping_ansible", new=successful_ping_ansible)
@patch.object(DatabaseServer, "upgrade_mariadb", new=successful_upgrade_mariadb)
@patch.object(DatabaseServer, "_upgrade_mariadb", new=successful_upgrade_mariadb)
@patch.object(DatabaseServer, "upgrade_mariadb_patched", new=successful_upgrade_mariadb)
@patch.object(DatabaseServer, "_upgrade_mariadb_patched", new=successful_upgrade_mariadb_patched)
@patch.object(BaseServer, "wait_for_cloud_init", new=successful_wait_for_cloud_init)
@patch.object(BaseServer, "_wait_for_cloud_init", new=successful_wait_for_cloud_init)
@patch.object(BaseServer, "update_tls_certificate", new=successful_tls_certificate)
@patch.object(BaseServer, "update_agent_ansible", new=successful_update_agent_ansible)
@patch.object(BaseServer, "_update_agent_ansible", new=successful_update_agent_ansible)
@patch.object(Server, "_setup_agent_volume", new=Mock())
@patch.object(Cluster, "check_machine_availability", new=available_check_machine_availability)
class TestAPIServer(FrappeTestCase):
	@patch.object(Cluster, "provision_on_aws_ec2", new=Mock())
	def setUp(self):
		super().setUp()

		self.team = create_test_press_admin_team()
		allow_server_creation(self.team)

		self.app_plan = create_test_server_plan("Server")
		self.app_plan.db_set("memory", 1024)
		self.db_plan = create_test_server_plan("Database Server")
		self.cluster = create_test_cluster()
		create_test_proxy_server(cluster=self.cluster.name)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def _get_doc_count(self, doctype: str, status: str, team: str):
		return frappe.db.count(doctype, filters={"status": status, "team": team})

	def test_create_new_server_creates_pending_server_and_db_server(self):
		create_test_virtual_machine_image(cluster=self.cluster, series="m")
		create_test_virtual_machine_image(
			cluster=self.cluster, series="f"
		)  # call from here and not setup, so mocks work

		frappe.set_user(self.team.user)

		servers_before = self._get_doc_count("Server", "Active", self.team.name)
		db_servers_before = self._get_doc_count("Database Server", "Active", self.team.name)

		response = new(
			{
				"cluster": self.cluster.name,
				"db_plan": self.db_plan.name,
				"app_plan": self.app_plan.name,
				"title": "Test Server",
			}
		)

		server_name = response["server"]
		database_server_name = frappe.db.get_value("Server", server_name, "database_server")

		create_app_server_press_job: PressJob = frappe.get_last_doc(
			"Press Job", {"server_type": "Server", "server": server_name}
		)
		create_db_server_press_job: PressJob = frappe.get_last_doc(
			"Press Job", {"server_type": "Database Server", "server": database_server_name}
		)
		self.assertEqual(create_app_server_press_job.status, "Success")
		self.assertEqual(create_db_server_press_job.status, "Success")

		servers_after = self._get_doc_count("Server", "Active", self.team.name)
		db_servers_after = self._get_doc_count("Database Server", "Active", self.team.name)

		self.assertEqual(servers_before + 1, servers_after)
		self.assertEqual(db_servers_before + 1, db_servers_after)

	@patch(
		"press.press.doctype.press_job.press_job.frappe.enqueue_doc",
		new=foreground_enqueue_doc_with_user("Administrator"),
	)
	@patch.object(VirtualMachine, "provision", new=successful_provision)
	@patch.object(VirtualMachine, "sync", new=successful_sync)
	def test_new_fn_creates_active_server_and_db_server_once_press_job_succeeds(self):
		create_test_virtual_machine_image(cluster=self.cluster, series="m")
		create_test_virtual_machine_image(
			cluster=self.cluster, series="f"
		)  # call from here and not setup, so mocks work
		frappe.set_user(self.team.user)

		servers_before = self._get_doc_count("Server", "Active", self.team.name)
		db_servers_before = self._get_doc_count("Database Server", "Active", self.team.name)

		new(
			{
				"cluster": self.cluster.name,
				"db_plan": self.db_plan.name,
				"app_plan": self.app_plan.name,
				"title": "Test Server",
			}
		)

		servers_after = self._get_doc_count("Server", "Active", self.team.name)
		db_servers_after = self._get_doc_count("Database Server", "Active", self.team.name)

		self.assertEqual(servers_before + 1, servers_after)
		self.assertEqual(db_servers_before + 1, db_servers_after)

	@patch(
		"press.press.doctype.press_job.press_job.frappe.enqueue_doc",
		new=foreground_enqueue_doc_with_user("Administrator"),
	)
	@patch.object(VirtualMachine, "provision", new=successful_provision)
	@patch.object(VirtualMachine, "sync", new=successful_sync)
	def test_new_fn_creates_server_with_active_subscription(self):
		create_test_virtual_machine_image(cluster=self.cluster, series="m")
		create_test_virtual_machine_image(
			cluster=self.cluster, series="f"
		)  # call from here and not setup, so mocks work
		frappe.set_user(self.team.user)

		new(
			{
				"cluster": self.cluster.name,
				"db_plan": self.db_plan.name,
				"app_plan": self.app_plan.name,
				"title": "Test Server",
			}
		)

		server = frappe.get_last_doc("Server")
		self.assertEqual(server.plan, self.app_plan.name)
		app_subscription = frappe.get_doc(
			"Subscription", {"document_type": "Server", "document_name": server.name}
		)
		self.assertTrue(app_subscription.enabled)
		self.assertEqual(app_subscription.plan, self.app_plan.name)

		db_server = frappe.get_last_doc("Database Server")
		self.assertEqual(db_server.plan, self.db_plan.name)
		db_subscription = frappe.get_doc(
			"Subscription",
			{"document_type": "Database Server", "document_name": db_server.name},
		)
		self.assertTrue(db_subscription.enabled)
		self.assertEqual(db_subscription.plan, self.db_plan.name)

	def _new_server(self):
		return new(
			{
				"cluster": self.cluster.name,
				"db_plan": self.db_plan.name,
				"app_plan": self.app_plan.name,
				"title": "Test Server",
			}
		)

	def test_new_refuses_a_team_without_a_billing_address(self):
		"""The New Server form checks this; a request sent past the form did not."""
		self.team.db_set("billing_address", None)
		frappe.set_user(self.team.user)

		servers_before = frappe.db.count("Server", {"team": self.team.name})
		with self.assertRaises(frappe.ValidationError) as caught:
			self._new_server()

		self.assertIn("billing details", str(caught.exception))
		self.assertEqual(frappe.db.count("Server", {"team": self.team.name}), servers_before)

	def test_new_refuses_a_team_with_neither_servers_enabled_nor_credits(self):
		self.team.db_set({"servers_enabled": 0, "currency": "INR"})
		frappe.set_user(self.team.user)

		servers_before = frappe.db.count("Server", {"team": self.team.name})
		with self.assertRaises(frappe.ValidationError) as caught:
			self._new_server()

		self.assertIn("worth of credits", str(caught.exception))
		self.assertEqual(frappe.db.count("Server", {"team": self.team.name}), servers_before)

	@patch.object(VirtualMachine, "provision", new=successful_provision)
	@patch.object(VirtualMachine, "sync", new=successful_sync)
	@patch.object(ResizeServerJob, "wait_for_virtual_machine_to_stop", new=mock.Mock())
	def test_change_plan_changes_plan_of_server_and_updates_subscription_doc(self):
		create_test_virtual_machine_image(cluster=self.cluster, series="m")
		create_test_virtual_machine_image(
			cluster=self.cluster, series="f"
		)  # call from here and not setup, so mocks work

		app_plan_2 = create_test_server_plan(document_type="Server")
		app_plan_2.db_set("memory", 2048)
		db_plan_2 = create_test_server_plan(document_type="Database Server")

		self.team.allocate_credit_amount(100000, source="Prepaid Credits", remark="Test Credits")
		frappe.set_user(self.team.user)

		new(
			{
				"cluster": self.cluster.name,
				"db_plan": self.db_plan.name,
				"app_plan": self.app_plan.name,
				"title": "Test Server",
			}
		)
		server = frappe.get_last_doc("Server")
		db_server = frappe.get_last_doc("Database Server")
		frappe.db.set_value(
			"Press Job", {"status": "Running"}, "status", "Success"
		)  # Mark running jobs as success as extra steps we don't check

		with patch.object(VirtualMachine, "sync", new=successful_sync_with_memory(app_plan_2.memory)):
			change_plan(
				server.name,
				app_plan_2.name,
			)

		server.reload()
		app_subscription = frappe.get_doc(
			"Subscription", {"document_type": "Server", "document_name": server.name}
		)
		self.assertEqual(app_subscription.plan, app_plan_2.name)
		self.assertTrue(app_subscription.enabled)
		self.assertEqual(server.plan, app_plan_2.name)
		self.assertEqual(server.ram, app_plan_2.memory)
		frappe.db.set_value(
			"Press Job", {"status": "Running"}, "status", "Success"
		)  # Mark running jobs as success as extra steps we don't check

		change_plan(
			db_server.name,
			db_plan_2.name,
		)

		db_server.reload()
		db_subscription = frappe.get_doc(
			"Subscription",
			{"document_type": "Database Server", "document_name": db_server.name},
		)
		self.assertEqual(db_subscription.plan, db_plan_2.name)
		self.assertTrue(db_subscription.enabled)
		self.assertEqual(db_server.plan, db_plan_2.name)


class TestAPIServerList(FrappeTestCase):
	def setUp(self):
		super().setUp()

		from press.press.doctype.database_server.test_database_server import (
			create_test_database_server,
		)
		from press.press.doctype.press_tag.test_press_tag import create_and_add_test_tag
		from press.press.doctype.server.test_server import create_test_server
		from press.utils import get_current_team

		proxy_server = create_test_proxy_server()
		database_server = create_test_database_server()
		database_server.title = "Database Server"
		database_server.team = get_current_team()
		database_server.save()

		self.db_server_dict = {
			"name": database_server.name,
			"cluster": database_server.cluster,
			"plan": None,
			"region_info": {"image": None, "title": None},
			"tags": [],
			"title": "Database Server",
			"status": database_server.status,
			"creation": database_server.creation,
			"app_server": f"f{database_server.name[1:]}",
		}

		app_server = create_test_server(proxy_server.name, database_server.name)
		app_server.title = "App Server"
		app_server.team = get_current_team()
		app_server.save()

		create_and_add_test_tag(app_server.name, "Server")

		self.app_server_dict = {
			"name": app_server.name,
			"cluster": app_server.cluster,
			"plan": None,
			"region_info": {"image": None, "title": None},
			"tags": ["test_tag"],
			"title": "App Server",
			"status": app_server.status,
			"creation": app_server.creation,
			"app_server": f"f{app_server.name[1:]}",
		}

	def tearDown(self):
		frappe.db.rollback()

	def test_list_all_servers(self):
		self.assertEqual(all(), [self.app_server_dict, self.db_server_dict])

	def test_list_app_servers(self):
		self.assertEqual(all(server_filter={"server_type": "App Servers", "tag": ""}), [self.app_server_dict])

	def test_list_db_servers(self):
		self.assertEqual(
			all(server_filter={"server_type": "Database Servers", "tag": ""}),
			[self.db_server_dict],
		)

	def test_list_tagged_servers(self):
		self.assertEqual(
			all(server_filter={"server_type": "", "tag": "test_tag"}),
			[self.app_server_dict],
		)

	def test_tag_ending_in_backslash_is_treated_as_a_value(self):
		"""A trailing backslash used to escape the closing quote and made the rest of the query run as SQL."""
		self.assertEqual(all(server_filter={"server_type": "", "tag": "test_tag\\"}), [])

	def test_tag_carrying_a_union_payload_returns_no_servers(self):
		payload = "test_tag\\' UNION SELECT name, name, name, creation, name FROM `tabTeam` -- "
		self.assertEqual(all(server_filter={"server_type": "", "tag": payload}), [])


@patch.object(frappe, "enqueue_doc", new=Mock())
class TestServerPlansForUpgrade(FrappeTestCase):
	def setUp(self):
		if not frappe.db.exists("Cloud Provider", "AWS EC2"):
			frappe.get_doc(
				{
					"doctype": "Cloud Provider",
					"name": "AWS EC2",
					"title": "AWS EC2",
					"image": "/assets/press/aws.png",
				}
			).insert()
		self.cluster = create_test_cluster(name="Plan Test Cluster", region="ap-south-1")
		self.server = create_test_database_server(cluster=self.cluster.name)

	def tearDown(self):
		frappe.db.rollback()

	def _plan(self, **kwargs):
		return create_test_server_plan(
			"Database Server", cluster=self.cluster.name, roles=["System Manager"], **kwargs
		)

	def _plan_names(self):
		result = plans("Database Server", cluster=self.cluster.name, resource_name=self.server.name)
		return [plan["name"] for plan in result["plans"]]

	def test_arm_server_on_legacy_plan_is_not_offered_x86_plans(self):
		current = self._plan(platform="arm64", enabled=False, legacy_plan=True)
		frappe.db.set_value("Database Server", self.server.name, "plan", current.name)
		x86 = self._plan(platform="x86_64", price_usd=20.0)

		self.assertNotIn(x86.name, self._plan_names())

	def test_arm_server_on_legacy_plan_is_offered_enabled_arm_plans(self):
		current = self._plan(platform="arm64", enabled=False, legacy_plan=True)
		frappe.db.set_value("Database Server", self.server.name, "plan", current.name)
		arm = self._plan(platform="arm64", price_usd=20.0)

		self.assertIn(arm.name, self._plan_names())

	def test_legacy_plans_are_offered_when_no_enabled_plan_exists_for_the_platform(self):
		current = self._plan(platform="arm64", enabled=False, legacy_plan=True)
		frappe.db.set_value("Database Server", self.server.name, "plan", current.name)
		bigger_legacy = self._plan(platform="arm64", legacy_plan=True, price_usd=20.0)

		self.assertIn(bigger_legacy.name, self._plan_names())

	def test_plans_report_the_root_disk_a_resize_grows_from(self):
		frappe.db.set_value("Database Server", self.server.name, "provider", "Hetzner")
		frappe.db.set_value("Virtual Machine", self.server.virtual_machine, "root_disk_size", 160)

		result = plans("Database Server", cluster=self.cluster.name, resource_name=self.server.name)

		self.assertEqual(result["current_root_disk_size"], 160)

	def test_plans_report_no_root_disk_size_when_the_disk_resizes_on_its_own(self):
		# The server is on AWS EC2, where volumes are independent of the machine type
		result = plans("Database Server", cluster=self.cluster.name, resource_name=self.server.name)

		self.assertIsNone(result["current_root_disk_size"])

	def test_has_similar_enabled_plans_ignores_legacy_plans(self):
		self._plan(platform="arm64", legacy_plan=True)

		self.assertFalse(has_similar_enabled_plans("Database Server", "arm64", self.cluster.name))

		self._plan(platform="arm64", legacy_plan=False)

<<<<<<< HEAD
		self.assertTrue(has_similar_enabled_plans("Database Server", "arm64", self.cluster.name))
=======
		self.assertTrue(has_similar_enabled_plans("arm64", self.cluster.name))


class TestServerUsage(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	@patch("press.api.server.get_cpu_and_memory_usage", new=Mock(return_value={"vcpu": 0.5}))
	@patch("press.api.server.prometheus_instant_value")
	def test_usage_reads_the_latest_scrape_with_instant_queries(self, instant_value: Mock):
		from press.api.server import usage
		from press.press.doctype.server.test_server import create_test_server

		server = create_test_server()
		instant_value.side_effect = lambda query: 12.3456 if "node_filesystem" in query else None

		result = usage(server.name)

		self.assertEqual(result, {"disk": 12.35, "vcpu": 0.5})
		self.assertEqual(instant_value.call_count, 3)
>>>>>>> 0e15d70 (fix(server): Refresh the storage meter after a cleanup or binlog purge)
