# Copyright (c) 2021, Frappe and Contributors
# See license.txt

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from hcloud import APIException

from press.press.doctype.cluster.test_cluster import create_test_cluster
from press.press.doctype.root_domain.test_root_domain import create_test_root_domain
from press.press.doctype.virtual_machine.virtual_machine import VirtualMachine

if TYPE_CHECKING:
	from press.press.doctype.cluster.cluster import Cluster


@patch.object(VirtualMachine, "client", new=MagicMock())
def create_test_virtual_machine(
	ip: str | None = None,
	cluster: Cluster | None = None,
	series: str = "m",
	platform: str = "x86_64",
	cloud_provider: str = "AWS EC2",
	disk_size: int = 100,
	has_data_volume: bool = False,
) -> VirtualMachine:
	"""Create test Virtual Machine doc"""
	if not ip:
		ip = frappe.mock("ipv4")
	if not cluster:
		cluster = create_test_cluster()
	vm = frappe.get_doc(
		{
			"doctype": "Virtual Machine",
			"domain": create_test_root_domain("fc.dev", cluster.name).name,
			"series": series,
			"status": "Running",
			"machine_type": "r5.xlarge",
			"disk_size": disk_size,
			"cluster": cluster.name,
			"instance_id": "i-1234567890",
			"vcpu": 4,
			"platform": platform,
			"cloud_provider": cloud_provider,
		}
	).insert(ignore_if_duplicate=True)

	volumes = []
	# Root volume
	volumes.append(
		frappe.get_doc(
			{
				"doctype": "Virtual Machine Volume",
				"parenttype": "Virtual Machine",
				"parent": vm.name,
				"parentfield": "volumes",
				"volume_type": "gp3",
				"throughput": 125,
				"device": "/dev/sdf",
				"size": disk_size if not has_data_volume else 8,
				"volume_id": f"vol-{frappe.generate_hash(11)}",
			}
		)
	)
	if has_data_volume:
		volumes.append(
			frappe.get_doc(
				{
					"doctype": "Virtual Machine Volume",
					"parenttype": "Virtual Machine",
					"parent": vm.name,
					"parentfield": "volumes",
					"volume_type": "gp3",
					"throughput": 125,
					"device": "/dev/sdg",
					"size": disk_size,
					"volume_id": f"vol-{frappe.generate_hash(11)}",
				}
			)
		)

	for volume in volumes:
		volume.insert()

	return vm


@patch.object(VirtualMachine, "client", new=MagicMock())
class TestVirtualMachine(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_database_server_creation_works(self):
		"""Test if database server creation works"""
		vm = create_test_virtual_machine()
		try:
			vm.create_database_server()
		except Exception as e:
			self.fail(e)

	def test_no_private_ip_collision(self):
		list_of_series = ["n", "f", "m", "c", "p", "e", "r", "u", "t", "nfs", "fs", "nat"]
		list_of_big_series = ["f", "m", "u", "t"]
		vm_doc: VirtualMachine = frappe.new_doc("Virtual Machine")
		vm_doc.subnet_cidr_block = "10.29.0.0/16"

		allocated_ips = set()  # to keep track of collisions
		for series in list_of_series:
			if series in ["c", "r"]:  # unused
				continue
			vm_doc.series = series
			max_index = 256  # most series will never have these many instances
			if series in list_of_big_series:
				max_index = 8192  # f, m, u and t have a theoretical max of 8192

			for idx in range(max_index):
				vm_doc.index = idx + 1
				ip = vm_doc.get_private_ip()
				self.assertTrue(ip not in allocated_ips)
				allocated_ips.add(ip)


class TestHetznerFirewallRetry(FrappeTestCase):
	def firewall_call(self, method: str, error_code: str | None):
		vm = frappe.get_doc({"doctype": "Virtual Machine", "cloud_provider": "Hetzner", "instance_id": "42"})
		firewall = MagicMock()
		hetzner_method = {
			"attach_to_firewall": "apply_to_resources",
			"detach_from_firewall": "remove_from_resources",
		}
		if error_code:
			getattr(firewall, hetzner_method[method]).side_effect = APIException(error_code, "", None)
		with patch.object(VirtualMachine, "client") as client:
			client.return_value.firewalls.get_by_id.return_value = firewall
			getattr(vm, method)(7)

	def test_attach_and_detach_ignore_already_done_errors_so_retries_do_not_fail(self):
		self.firewall_call("attach_to_firewall", "firewall_already_applied")
		self.firewall_call("detach_from_firewall", "firewall_already_removed")

	def test_attach_and_detach_raise_other_errors(self):
		for method in ("attach_to_firewall", "detach_from_firewall"):
			with self.assertRaises(APIException):
				self.firewall_call(method, "forbidden")


class TestAWSProvisioning(FrappeTestCase):
	def test_provision_aws_requires_imdsv2_with_hop_limit_one(self):
		vm = frappe.get_doc(
			{
				"doctype": "Virtual Machine",
				"name": "test-aws-vm",
				"cloud_provider": "AWS EC2",
				"series": "f",
				"machine_image": "ami-12345678",
				"machine_type": "c6i.large",
				"ssh_key": "test-key",
				"availability_zone": "eu-west-2a",
				"private_ip_address": "10.0.0.10",
				"subnet_id": "subnet-12345678",
				"root_disk_size": 20,
			}
		)
		client = MagicMock()
		client.run_instances.return_value = {
			"Instances": [{"InstanceId": "i-0123456789abcdef0", "State": {"Name": "pending"}}]
		}

		with (
			patch.object(VirtualMachine, "client", return_value=client),
			patch.object(VirtualMachine, "get_security_groups", return_value=["sg-12345678"]),
			patch.object(VirtualMachine, "save"),
		):
			vm._provision_aws()

		client.run_instances.assert_called_once()
		self.assertEqual(
			client.run_instances.call_args.kwargs["MetadataOptions"],
			{
				"HttpEndpoint": "enabled",
				"HttpTokens": "required",
				"HttpPutResponseHopLimit": 1,
			},
		)
