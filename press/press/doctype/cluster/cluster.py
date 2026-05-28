# Copyright (c) 2021, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

import base64
import hashlib
import ipaddress
import re
import time
import typing
from textwrap import wrap
from typing import ClassVar, Literal

import boto3
import frappe
import oci
import pydo
from frappe.model.document import Document
from frappe.query_builder import Criterion
from frappe.query_builder.functions import Count, Sum
from hcloud import APIException, Client
from hcloud.firewalls.domain import FirewallRule as HetznerFirewallRule
from hcloud.networks.domain import NetworkSubnet
from oci.config import validate_config
from oci.core import ComputeClient, VirtualNetworkClient
from oci.core.models import (
	AddNetworkSecurityGroupSecurityRulesDetails,
	AddSecurityRuleDetails,
	CreateInternetGatewayDetails,
	CreateNetworkSecurityGroupDetails,
	CreateRouteTableDetails,
	CreateSubnetDetails,
	CreateVcnDetails,
	PortRange,
	RouteRule,
	TcpOptions,
	UdpOptions,
	UpdateRouteTableDetails,
	UpdateVnicDetails,
)
from oci.identity import IdentityClient

from press.frappe_compute_client.client import Client as FrappeComputeClient
from press.press.doctype.virtual_machine_image.virtual_machine_image import (
	VirtualMachineImage,
)
from press.utils import get_current_team, unique

if typing.TYPE_CHECKING:
	from collections.abc import Generator

	from press.press.doctype.database_server.database_server import DatabaseServer
	from press.press.doctype.log_server.log_server import LogServer
	from press.press.doctype.monitor_server.monitor_server import MonitorServer
	from press.press.doctype.press_job.press_job import PressJob
	from press.press.doctype.press_settings.press_settings import PressSettings
	from press.press.doctype.server.server import BaseServer, Server
	from press.press.doctype.server_plan.server_plan import ServerPlan
	from press.press.doctype.virtual_machine.virtual_machine import VirtualMachine

DEFAULT_SERVER_TITLE = "First"


class Cluster(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		auto_cluster_triggered: DF.Check
		availability_zone: DF.Data | None
		aws_access_key_id: DF.Data | None
		aws_secret_access_key: DF.Password | None
		beta: DF.Check
		by_default_select_unified_mode: DF.Check
		cidr_block: DF.Data | None
		cloud_provider: DF.Literal["AWS EC2", "Generic", "OCI", "Hetzner", "DigitalOcean", "Frappe Compute"]
		country: DF.Link | None
		default_app_server_plan: DF.Link | None
		default_app_server_plan_type: DF.Link | None
		default_db_server_plan: DF.Link | None
		default_db_server_plan_type: DF.Link | None
		description: DF.Data | None
		digital_ocean_api_token: DF.Password | None
		disable_public_ips_for_servers: DF.Check
		enable_auto_cluster: DF.Check
		enable_autoscaling: DF.Check
		enable_periodic_flush_table: DF.Check
		flow_log_id: DF.Data | None
		flush_table_execution_hour: DF.Int
		frappe_compute_api_key: DF.Data | None
		frappe_compute_api_secret: DF.Password | None
		frappe_compute_base_url: DF.Data | None
		has_add_on_storage_support: DF.Check
		has_arm_support: DF.Check
		has_unified_server_support: DF.Check
		hetzner_api_token: DF.Password | None
		hybrid: DF.Check
		image: DF.AttachImage | None
		max_servers: DF.Int
		monitoring_password: DF.Password | None
		nat_security_group_id: DF.Data | None
		network_acl_id: DF.Data | None
		oci_nat_route_table_id: DF.Data | None
		oci_private_key: DF.Password | None
		oci_public_key: DF.Code | None
		oci_tenancy: DF.Data | None
		oci_user: DF.Data | None
		proxy_security_group_id: DF.Data | None
		public: DF.Check
		region: DF.Link | None
		repository: DF.Data | None
		route_table_id: DF.Data | None
		security_group_id: DF.Data | None
		ssh_key: DF.Link | None
		status: DF.Literal["Active", "Copying Images", "Archived"]
		subnet_cidr_block: DF.Data | None
		subnet_id: DF.Data | None
		team: DF.Link | None
		title: DF.Data | None
		vpc_flow_logs_enabled: DF.Check
		vpc_flow_logs_s3_bucket: DF.Data | None
		vpc_id: DF.Data | None
	# end: auto-generated types

	dashboard_fields: ClassVar[list[str]] = ["title", "image", "has_add_on_storage_support"]

	base_servers: ClassVar[dict[str, str]] = {
		"Proxy Server": "n",
		"Database Server": "m",
		"Server": "f",  # App server is last as it needs both proxy and db server
	}

	private_servers: ClassVar[dict] = {
		# TODO: Uncomment these when they are implemented
		# "Monitor Server": "p",
		# "Log Server": "e,
	}

	secondary_server_series: ClassVar[str] = "fs"
	unified_server_series: ClassVar[str] = "u"

	# Maps first letter of AWS instance type to its vCPU service-quota code.
	# Standard bucket (A/C/D/H/I/M/R/T/Z) shares one quota code.
	_AWS_INSTANCE_FAMILY_QUOTA_CODES: ClassVar[dict[str, str]] = {
		"a": "L-1216C47A",
		"c": "L-1216C47A",
		"d": "L-1216C47A",
		"h": "L-1216C47A",
		"i": "L-1216C47A",
		"m": "L-1216C47A",
		"r": "L-1216C47A",
		"t": "L-1216C47A",
		"z": "L-1216C47A",
		"f": "L-74FC7D96",
		"g": "L-DB2E81BA",
		"p": "L-97A4D03C",
		"x": "L-7295265B",
	}

	wait_for_aws_creds_seconds = 20

	@staticmethod
	def get_list_query(query, filters=None, **list_args):
		if filters and filters.get("group"):
			rg = frappe.get_doc("Release Group", filters.get("group"))
			cluster_names = rg.get_clusters()
			return frappe.get_all(
				"Cluster",
				fields=["name", "title", "image", "beta"],
				filters={"name": ("in", cluster_names)},
			)
		return None

	def validate(self):
		self.validate_flush_table_execution_hour()
		self.validate_monitoring_password()
		self.validate_cidr_block()
		if self.cloud_provider == "AWS EC2":
			self.validate_aws_credentials()
		elif self.cloud_provider == "OCI":
			self.set_oci_availability_zone()
		elif self.cloud_provider == "Hetzner":
			self.validate_hetzner_api_token()
		elif self.cloud_provider == "Frappe Compute":
			self.validate_frappe_compute_credentials()

	def validate_frappe_compute_credentials(self):
		api_secret = self.get_password("frappe_compute_api_secret")

		client = FrappeComputeClient(
			url=self.frappe_compute_base_url, api_key=self.frappe_compute_api_key, api_secret=api_secret
		)
		if not client.validate():
			frappe.throw(
				"You do not have Administrator permissions to the Frappe Compute instance. Please refer to your frappe_compute_api_secret and frappe_compute_api_key fields and try to check and ensure that the correct credentials have been used."
			)

	def validate_hetzner_api_token(self):
		api_token = self.get_password("hetzner_api_token")
		client = Client(token=api_token)
		try:
			# Check if we can list servers (read access)
			servers = client.servers.get_all()

			if servers is None:
				frappe.throw(
					"This Hetzner Cloud API token doesn't have read access. Please generate a token with read and write permissions and enter it again."
				)

		except APIException as e:
			# Handle specific API exceptions like unauthorized access
			if e.code == "unauthorized":
				frappe.throw(
					"This Hetzner Cloud API token is invalid or lacks the required permissions. Please generate a new token with read and write access and enter it again."
				)
			else:
				frappe.throw(f"An error occurred while validating the API token: {e}")

	def validate_aws_credentials(self):
		settings: "PressSettings" = frappe.get_single("Press Settings")
		if self.public and not self.aws_access_key_id:
			self.aws_access_key_id = settings.aws_access_key_id
			self.aws_secret_access_key = settings.get_password("aws_secret_access_key")
		elif not self.aws_access_key_id or not self.aws_secret_access_key:
			root_client = settings.boto3_iam_client
			group = (  # make sure group exists
				root_client.get_group(GroupName="fc-vpc-customer").get("Group", {}).get("GroupName")
			)
			root_client.create_user(
				UserName=frappe.scrub(self.name),
			)
			root_client.add_user_to_group(GroupName=group, UserName=frappe.scrub(self.name))
			access_key_pair = root_client.create_access_key(
				UserName=frappe.scrub(self.name),
			)["AccessKey"]

			self.aws_access_key_id = access_key_pair["AccessKeyId"]
			self.aws_secret_access_key = access_key_pair["SecretAccessKey"]
			from time import sleep

			sleep(self.wait_for_aws_creds_seconds)  # wait for key to be valid

	def validate_flush_table_execution_hour(self):
		if not self.enable_periodic_flush_table:
			return

		if self.flush_table_execution_hour is None:
			frappe.throw(
				"Flush Table Execution Hour is required when Enable Periodic Flush Table is checked."
			)
		if not (0 <= self.flush_table_execution_hour <= 23):
			frappe.throw(
				"Please enter the flush table execution hour as a number between 0 and 23 (24-hour clock)."
			)

	def after_insert(self):
		if self.cloud_provider == "AWS EC2":
			self.provision_on_aws_ec2()
		elif self.cloud_provider == "OCI":
			self.provision_on_oci()
		elif self.cloud_provider == "Hetzner":
			self.provision_on_hetzner()
		elif self.cloud_provider == "DigitalOcean":
			self.provision_on_digital_ocean()
		elif self.cloud_provider == "Frappe Compute":
			self.provision_on_frappe_compute()

	def provision_on_frappe_compute(self):
		api_secret = self.get_password("frappe_compute_api_secret")
		client = FrappeComputeClient(
			url=self.frappe_compute_base_url, api_key=self.frappe_compute_api_key, api_secret=api_secret
		)
		vpc_id = client.provision_cluster(f"Frappe-Cloud-{self.name}".replace(" ", ""), self.cidr_block)
		self.vpc_id = vpc_id

		self.save()

	def provision_on_digital_ocean(self):
		api_token = self.get_password("digital_ocean_api_token")
		client = pydo.Client(api_token)

		# Provision VPC
		self._add_digital_ocean_vpc(client=client)
		# Add ssh key to digital ocean, if it doesn't already exist
		self._add_digital_ocean_ssh_keys(client=client)
		# Add firewall to digital ocean, if it doesn't already exist
		self._add_digital_ocean_firewall(client=client)
		# Add proxy firewall to digital ocean, if it doesn't already exist
		self._add_digital_ocean_proxy_firewall(client=client)
		# Add NAT firewall to digital ocean, if it doesn't already exist
		self._add_digital_ocean_nat_security_group(client=client)

		self.save()

	def _add_digital_ocean_vpc(self, client):
		"""Provisions a VPC on Digital Ocean"""
		try:
			network = client.vpcs.create(
				{
					"name": f"Frappe - Cloud - {self.name}".replace(" ", ""),
					"description": f"VPC for Frappe Cloud {self.name} Cluster",
					"region": self.region,
					"ip_range": self.cidr_block,
				}
			)
			self.vpc_id = network["vpc"]["id"]
		except Exception as e:
			frappe.throw(f"Failed to provision VPC on Digital Ocean: {e!s}")

	def _add_digital_ocean_ssh_keys(self, client):
		"""Adds the SSH key to Digital Ocean if it doesn't already exist"""
		try:
			client.ssh_keys.create(
				{
					"name": self.ssh_key,
					"public_key": frappe.db.get_value("SSH Key", self.ssh_key, "public_key"),
				}
			)
		except Exception as e:
			if "SSH Key is already in use" in str(e):
				return
			frappe.throw(f"Failed to create SSH Key on Digital Ocean: {e!s}")

	def _add_digital_ocean_proxy_firewall(self, client):
		"""Adds the proxy firewall to Digital Ocean if it doesn't already exist"""
		firewalls = client.firewalls.list()
		firewalls = firewalls.get("firewalls", [])
		existing_firewalls = [
			fw
			for fw in firewalls
			if fw["name"] == f"Frappe Cloud - {self.name} - Proxy - Security Group".replace(" ", "")
		]
		if existing_firewalls:
			self.proxy_security_group_id = existing_firewalls[0]["id"]
			return

		try:
			firewall = client.firewalls.create(
				{
					"name": f"Frappe Cloud - {self.name} - Proxy - Security Group".replace(" ", ""),
					"inbound_rules": [
						{"protocol": "tcp", "ports": "2222", "sources": {"addresses": ["0.0.0.0/0"]}},
						{"protocol": "tcp", "ports": "3306", "sources": {"addresses": ["0.0.0.0/0"]}},
					],
					"outbound_rules": [
						{"protocol": "tcp", "ports": "0", "destinations": {"addresses": ["0.0.0.0/0"]}},
						{"protocol": "udp", "ports": "0", "destinations": {"addresses": ["0.0.0.0/0"]}},
						{"protocol": "icmp", "ports": "0", "destinations": {"addresses": ["0.0.0.0/0"]}},
					],
				}
			)
			self.proxy_security_group_id = firewall["firewall"]["id"]
		except Exception as e:
			frappe.throw(f"Failed to create Proxy Firewall on Digital Ocean: {e!s}")

	def _add_digital_ocean_nat_security_group(self, client):
		"""Adds the NAT firewall to Digital Ocean if it doesn't already exist"""

		firewalls = client.firewalls.list()
		firewalls = firewalls.get("firewalls", [])

		firewall_name = f"Frappe Cloud - {self.name} - NAT - Security Group".replace(" ", "")

		existing_firewalls = [fw for fw in firewalls if fw["name"] == firewall_name]

		if existing_firewalls:
			self.nat_security_group_id = existing_firewalls[0]["id"]
			return

		try:
			firewall = client.firewalls.create(
				{
					"name": firewall_name,
					"inbound_rules": [
						{
							"protocol": "tcp",
							"ports": "1-65535",
							"sources": {"addresses": [self.subnet_cidr_block]},
						},
						{
							"protocol": "udp",
							"ports": "1-65535",
							"sources": {"addresses": [self.subnet_cidr_block]},
						},
						{
							"protocol": "icmp",
							"ports": "0",
							"sources": {"addresses": [self.subnet_cidr_block]},
						},
					],
					"outbound_rules": [
						{
							"protocol": "tcp",
							"ports": "0",
							"destinations": {"addresses": ["0.0.0.0/0"]},
						},
						{
							"protocol": "udp",
							"ports": "0",
							"destinations": {"addresses": ["0.0.0.0/0"]},
						},
						{
							"protocol": "icmp",
							"ports": "0",
							"destinations": {"addresses": ["0.0.0.0/0"]},
						},
					],
				}
			)

			self.nat_security_group_id = firewall["firewall"]["id"]

		except Exception as e:
			frappe.throw(f"Failed to create NAT Firewall on Digital Ocean: {e!s}")

	def _add_digital_ocean_firewall(self, client):
		"""Adds the firewall to Digital Ocean if it doesn't already exist"""
		firewalls = client.firewalls.list()
		firewalls = firewalls.get("firewalls", [])
		existing_firewalls = [
			fw
			for fw in firewalls
			if fw["name"] == f"Frappe Cloud - {self.name} - Security Group".replace(" ", "")
		]
		if existing_firewalls:
			self.security_group_id = existing_firewalls[0]["id"]
			return

		try:
			firewall = client.firewalls.create(
				{
					"name": f"Frappe Cloud - {self.name} - Security Group".replace(" ", ""),
					"inbound_rules": [
						{"protocol": "tcp", "ports": "80", "sources": {"addresses": ["0.0.0.0/0"]}},
						{"protocol": "tcp", "ports": "443", "sources": {"addresses": ["0.0.0.0/0"]}},
						{"protocol": "tcp", "ports": "22", "sources": {"addresses": ["0.0.0.0/0"]}},
						{
							"protocol": "tcp",
							"ports": "3306",
							"sources": {"addresses": [self.subnet_cidr_block]},
						},
						{
							"protocol": "tcp",
							"ports": "2049",
							"sources": {"addresses": [self.subnet_cidr_block]},
						},
						{
							"protocol": "tcp",
							"ports": "11000-20000",
							"sources": {"addresses": [self.subnet_cidr_block]},
						},
						{
							"protocol": "tcp",
							"ports": "22000-22999",
							"sources": {"addresses": [self.subnet_cidr_block]},
						},
						{"protocol": "icmp", "ports": "0", "sources": {"addresses": ["0.0.0.0/0"]}},
					],
					"outbound_rules": [
						{"protocol": "tcp", "ports": "0", "destinations": {"addresses": ["0.0.0.0/0"]}},
						{"protocol": "udp", "ports": "0", "destinations": {"addresses": ["0.0.0.0/0"]}},
						{"protocol": "icmp", "ports": "0", "destinations": {"addresses": ["0.0.0.0/0"]}},
					],
				}
			)

			if "id" not in firewall.get("firewall", {}):
				frappe.throw(
					"Failed to create the firewall on DigitalOcean. Please check the DigitalOcean API token and retry."
				)

			self.security_group_id = firewall["firewall"]["id"]
		except Exception as e:
			frappe.throw(f"Failed to create Firewall on Digital Ocean: {e!s}")

		frappe.msgprint(
			"To add this cluster to monitoring, go to the Monitor Server and trigger the 'Reconfigure Monitor Server' action from the Actions menu."
		)

	def add_hetzner_nat_route(self, nat_ip):
		from hcloud.networks.domain import NetworkRoute

		client = self.get_hetzner_client()

		network = client.networks.get_by_id(int(self.vpc_id))
		if not network:
			frappe.throw(f"Hetzner network {self.vpc_id} not found")

		for route in network.routes:
			if route.destination == "0.0.0.0/0":
				if route.gateway == nat_ip:
					return

				action = client.networks.delete_route(
					network=network,
					route=route,
				)
				action.wait_until_finished()

				break

		action = client.networks.add_route(
			network=network,
			route=NetworkRoute(
				destination="0.0.0.0/0",
				gateway=nat_ip,
			),
		)

		action.wait_until_finished()

	def provision_on_hetzner(self):
		try:
			# Get Hetzner API token from Press Settings
			api_token = self.get_password("hetzner_api_token")

			client = Client(token=api_token)

			# Create the network (VPC) on Hetzner
			network = client.networks.create(
				name=f"Frappe Cloud - {self.name}",
				ip_range=self.cidr_block,  # The IP range for the entire network (CIDR)
				subnets=[
					NetworkSubnet(
						type="cloud",  # VPCs in Hetzner are defined as 'cloud' subnets
						ip_range=self.subnet_cidr_block,
						network_zone=self.availability_zone,
					)
				],
				routes=[],
			)
			self.vpc_id = network.id
			self.save()
		except APIException as e:
			frappe.throw(f"Failed to provision network on Hetzner: {e!s}")

		# Create the SSH Key on Hetzner
		try:
			client.ssh_keys.create(
				name=self.ssh_key,
				public_key=frappe.db.get_value("SSH Key", self.ssh_key, "public_key"),
			)
		except APIException:
			# If the SSH key already exists, retrieve it
			existing_keys = client.ssh_keys.get_all(name=self.ssh_key)
			if len(existing_keys) == 0:
				frappe.throw(f"SSH Key creation failed and '{self.ssh_key}' not found on Hetzner Cloud.")

		try:
			# Create Server Firewall
			server_firewall = client.firewalls.create(
				name=f"Frappe Cloud - {self.name} - Security Group",
				rules=[
					HetznerFirewallRule(
						description="HTTP from anywhere",
						direction="in",
						protocol="tcp",
						port="80",
						source_ips=["0.0.0.0/0"],
					),
					HetznerFirewallRule(
						description="HTTPS from anywhere",
						direction="in",
						protocol="tcp",
						port="443",
						source_ips=["0.0.0.0/0"],
					),
					HetznerFirewallRule(
						description="SSH from anywhere",
						direction="in",
						protocol="tcp",
						port="22",
						source_ips=["0.0.0.0/0"],
					),
					HetznerFirewallRule(
						description="MariaDB from private network",
						direction="in",
						protocol="tcp",
						port="3306",
						source_ips=[self.subnet_cidr_block],
					),
					HetznerFirewallRule(
						description="NFS from private network",
						direction="in",
						protocol="tcp",
						port="2049",
						source_ips=[self.subnet_cidr_block],
					),
					HetznerFirewallRule(
						description="Redis from private network",
						direction="in",
						protocol="tcp",
						port="11000-20000",
						source_ips=[self.subnet_cidr_block],
					),
					HetznerFirewallRule(
						description="SSH from private network",
						direction="in",
						protocol="tcp",
						port="22000-22999",
						source_ips=[self.subnet_cidr_block],
					),
					HetznerFirewallRule(
						description="ICMP from anywhere",
						direction="in",
						protocol="icmp",
						port=None,
						source_ips=["0.0.0.0/0"],
					),
				],
			)
			self.security_group_id = server_firewall.firewall.id
			self.save()
		except APIException as e:
			frappe.throw(f"Failed to provision server firewall on Hetzner: {e!s}")

		try:
			# Create Proxy Server Firewall
			proxy_firewall = client.firewalls.create(
				f"Frappe Cloud - {self.name} - Proxy - Security Group",
				rules=[
					HetznerFirewallRule(
						description="SSH proxy from anywhere",
						direction="in",
						protocol="tcp",
						port="2222",
						source_ips=["0.0.0.0/0"],
					),
					HetznerFirewallRule(
						description="MariaDB from anywhere",
						direction="in",
						protocol="tcp",
						port="3306",
						source_ips=["0.0.0.0/0"],
					),
				],
			)
			self.proxy_security_group_id = proxy_firewall.firewall.id
			self.save()
		except APIException as e:
			frappe.throw(f"Failed to provision proxy server firewall on Hetzner: {e!s}")

		self.create_nat_security_group_hetzner()

	def on_trash(self):
		machines = frappe.get_all(
			"Virtual Machine",
			{"cluster": self.name, "status": "Terminated"},
			pluck="name",
		)
		for machine in machines:
			frappe.delete_doc("Virtual Machine", machine)

	@frappe.whitelist()
	def add_images(self):
		if self.images_available == 1:
			frappe.throw("Images are already available", frappe.ValidationError)
		if not set(self.get_other_region_vmis(get_series=True)) - set(
			self.get_same_region_vmis(get_series=True)
		):
			frappe.throw(
				"Images for required series not available in other regions. Create Images from server docs.",
				frappe.ValidationError,
			)
		frappe.enqueue_doc(self.doctype, self.name, "_add_images", queue="long", timeout=1200)

	def _add_images(self):
		"""Copies VMIs required for the cluster"""
		self.db_set("status", "Copying Images")
		frappe.db.commit()
		for vmi in self.copy_virtual_machine_images():
			vmi.wait_for_availability()
		self.reload()
		self.db_set("status", "Active")

	@property
	def images_available(self) -> float:
		return len(self.get_same_region_vmis()) / len(self.server_doctypes)

	def validate_cidr_block(self):
		if not self.cidr_block:
			blocks = ipaddress.ip_network("10.0.0.0/8").subnets(new_prefix=16)
			existing_blocks = ["10.0.0.0/16"] + frappe.get_all("Cluster", ["cidr_block"], pluck="cidr_block")  # noqa: RUF005
			for block in blocks:
				cidr_block = str(block)
				if cidr_block not in existing_blocks:
					self.cidr_block = cidr_block
					self.subnet_cidr_block = cidr_block
					break
		if not self.cidr_block:
			frappe.throw("No CIDR block available", frappe.ValidationError)

	def validate_monitoring_password(self):
		if not self.monitoring_password:
			self.monitoring_password = frappe.generate_hash()

	def provision_on_aws_ec2(self):
		client = self.get_aws_client()

		response = client.create_vpc(
			AmazonProvidedIpv6CidrBlock=False,
			InstanceTenancy="default",
			TagSpecifications=[
				{
					"ResourceType": "vpc",
					"Tags": [{"Key": "Name", "Value": f"Frappe Cloud - {self.name}"}],
				},
			],
			CidrBlock=self.cidr_block,
		)
		self.vpc_id = response["Vpc"]["VpcId"]

		client.modify_vpc_attribute(VpcId=self.vpc_id, EnableDnsHostnames={"Value": True})

		response = client.create_subnet(
			TagSpecifications=[
				{
					"ResourceType": "subnet",
					"Tags": [
						{
							"Key": "Name",
							"Value": f"Frappe Cloud - {self.name} - Public Subnet",
						}
					],
				},
			],
			AvailabilityZone=self.availability_zone,
			VpcId=self.vpc_id,
			CidrBlock=self.subnet_cidr_block,
		)
		self.subnet_id = response["Subnet"]["SubnetId"]

		response = client.create_internet_gateway(
			TagSpecifications=[
				{
					"ResourceType": "internet-gateway",
					"Tags": [
						{
							"Key": "Name",
							"Value": f"Frappe Cloud - {self.name} - Internet Gateway",
						},
					],
				},
			],
		)

		self.internet_gateway_id = response["InternetGateway"]["InternetGatewayId"]

		client.attach_internet_gateway(InternetGatewayId=self.internet_gateway_id, VpcId=self.vpc_id)

		response = client.describe_route_tables(
			Filters=[{"Name": "vpc-id", "Values": [self.vpc_id]}],
		)
		self.route_table_id = response["RouteTables"][0]["RouteTableId"]

		client.create_route(
			DestinationCidrBlock="0.0.0.0/0",
			GatewayId=self.internet_gateway_id,
			RouteTableId=self.route_table_id,
		)

		client.create_tags(
			Resources=[self.route_table_id],
			Tags=[{"Key": "Name", "Value": f"Frappe Cloud - {self.name} - Route Table"}],
		)

		response = client.describe_network_acls(
			Filters=[{"Name": "vpc-id", "Values": [self.vpc_id]}],
		)
		self.network_acl_id = response["NetworkAcls"][0]["NetworkAclId"]
		client.create_tags(
			Resources=[self.network_acl_id],
			Tags=[{"Key": "Name", "Value": f"Frappe Cloud - {self.name} - Network ACL"}],
		)

		response = client.create_security_group(
			GroupName=f"Frappe Cloud - {self.name} - Security Group",
			Description="Allow Everything",
			VpcId=self.vpc_id,
			TagSpecifications=[
				{
					"ResourceType": "security-group",
					"Tags": [
						{
							"Key": "Name",
							"Value": f"Frappe Cloud - {self.name} - Security Group",
						},
					],
				},
			],
		)
		self.security_group_id = response["GroupId"]

		client.authorize_security_group_ingress(
			GroupId=self.security_group_id,
			IpPermissions=[
				{
					"FromPort": 80,
					"IpProtocol": "tcp",
					"IpRanges": [{"CidrIp": "0.0.0.0/0", "Description": "HTTP from anywhere"}],
					"ToPort": 80,
				},
				{
					"FromPort": 443,
					"IpProtocol": "tcp",
					"IpRanges": [{"CidrIp": "0.0.0.0/0", "Description": "HTTPS from anywhere"}],
					"ToPort": 443,
				},
				{
					"FromPort": 22,
					"IpProtocol": "tcp",
					"IpRanges": [{"CidrIp": "0.0.0.0/0", "Description": "SSH from anywhere"}],
					"ToPort": 22,
				},
				{
					"FromPort": 3306,
					"IpProtocol": "tcp",
					"IpRanges": [
						{
							"CidrIp": self.subnet_cidr_block,
							"Description": "MariaDB from private network",
						}
					],
					"ToPort": 3306,
				},
				{
					"FromPort": 2049,
					"IpProtocol": "tcp",
					"IpRanges": [
						{
							"CidrIp": self.subnet_cidr_block,
							"Description": "NFS Access from private network",
						}
					],
					"ToPort": 2049,
				},
				{
					"FromPort": 11000,
					"IpProtocol": "tcp",
					"IpRanges": [
						{
							"CidrIp": self.subnet_cidr_block,
							"Description": "Redis from private network",
						}
					],
					"ToPort": 20000,
				},
				{
					"FromPort": 22000,
					"IpProtocol": "tcp",
					"IpRanges": [
						{
							"CidrIp": self.subnet_cidr_block,
							"Description": "SSH from private network",
						}
					],
					"ToPort": 22999,
				},
				{
					"FromPort": -1,
					"IpProtocol": "icmp",
					"IpRanges": [{"CidrIp": "0.0.0.0/0", "Description": "ICMP from anywhere"}],
					"ToPort": -1,
				},
			],
		)
		self.create_proxy_security_group()
		self.create_nat_security_group()

		try:  # noqa: SIM105
			# We don't care if the key already exists in this region
			response = client.import_key_pair(
				KeyName=self.ssh_key,
				PublicKeyMaterial=frappe.db.get_value("SSH Key", self.ssh_key, "public_key"),
				TagSpecifications=[
					{
						"ResourceType": "key-pair",
						"Tags": [{"Key": "Name", "Value": self.ssh_key}],
					},
				],
			)
		except Exception:
			pass
		self.save()

	def create_proxy_security_group(self):
		client = self.get_aws_client()
		response = client.create_security_group(
			GroupName=f"Frappe Cloud - {self.name} - Proxy - Security Group",
			Description="Allow Everything on Proxy",
			VpcId=self.vpc_id,
			TagSpecifications=[
				{
					"ResourceType": "security-group",
					"Tags": [
						{
							"Key": "Name",
							"Value": f"Frappe Cloud - {self.name} - Proxy - Security Group",
						},
					],
				},
			],
		)
		self.proxy_security_group_id = response["GroupId"]

		client.authorize_security_group_ingress(
			GroupId=self.proxy_security_group_id,
			IpPermissions=[
				{
					"FromPort": 2222,
					"IpProtocol": "tcp",
					"IpRanges": [
						{
							"CidrIp": "0.0.0.0/0",
							"Description": "SSH proxy from anywhere",
						}
					],
					"ToPort": 2222,
				},
				{
					"FromPort": 3306,
					"IpProtocol": "tcp",
					"IpRanges": [{"CidrIp": "0.0.0.0/0", "Description": "MariaDB from anywhere"}],
					"ToPort": 3306,
				},
			],
		)

	def create_nat_security_group_hetzner(self):
		client = self.get_hetzner_client()

		# Reuse existing firewall if already created
		if self.nat_security_group_id:
			try:
				firewall = client.firewalls.get_by_id(int(self.nat_security_group_id))
				if firewall:
					return firewall
			except APIException:
				pass

		try:
			response = client.firewalls.create(
				name=f"Frappe Cloud - {self.name} - NAT - Security Group",
				rules=[
					HetznerFirewallRule(
						description="Allow TCP from private network",
						direction="in",
						protocol="tcp",
						port="1-65535",
						source_ips=[self.subnet_cidr_block],
					),
					HetznerFirewallRule(
						description="Allow UDP from private network",
						direction="in",
						protocol="udp",
						port="1-65535",
						source_ips=[self.subnet_cidr_block],
					),
					HetznerFirewallRule(
						description="Allow ICMP from private network",
						direction="in",
						protocol="icmp",
						source_ips=[self.subnet_cidr_block],
					),
				],
			)

			self.nat_security_group_id = response.firewall.id
			self.save()

			return response.firewall

		except APIException as e:
			frappe.throw(
				f"Failed to provision NAT firewall on Hetzner. "
				f"Please verify Hetzner API access and firewall configuration. Error: {e!s}"
			)

	def create_nat_security_group_oci(self):
		vcn_client = VirtualNetworkClient(self.get_oci_config())

		# Reuse existing NSG if already created
		if self.nat_security_group_id:
			try:
				return vcn_client.get_network_security_group(self.nat_security_group_id).data
			except Exception:
				pass

		time.sleep(1)
		nat_security_group = vcn_client.create_network_security_group(
			CreateNetworkSecurityGroupDetails(
				compartment_id=self.oci_tenancy,
				display_name=f"Frappe Cloud - {self.name} - NAT - Security Group",
				vcn_id=self.vpc_id,
			)
		).data
		self.nat_security_group_id = nat_security_group.id

		time.sleep(1)
		vcn_client.add_network_security_group_security_rules(
			self.nat_security_group_id,
			AddNetworkSecurityGroupSecurityRulesDetails(
				security_rules=[
					AddSecurityRuleDetails(
						description="Allow TCP from private network",
						direction="INGRESS",
						protocol="6",
						source=self.subnet_cidr_block,
						tcp_options=TcpOptions(destination_port_range=PortRange(min=1, max=65535)),
					),
					AddSecurityRuleDetails(
						description="Allow UDP from private network",
						direction="INGRESS",
						protocol="17",
						source=self.subnet_cidr_block,
						udp_options=UdpOptions(destination_port_range=PortRange(min=1, max=65535)),
					),
					AddSecurityRuleDetails(
						description="Allow ICMP from private network",
						direction="INGRESS",
						protocol="1",
						source=self.subnet_cidr_block,
					),
				],
			),
		)

		self.save()

		return nat_security_group

	def create_nat_route_table_oci(self, nat_vm_private_ip: str):
		# Called when we create NAT VM
		vcn_client = VirtualNetworkClient(self.get_oci_config())

		private_ip = vcn_client.list_private_ips(
			subnet_id=self.subnet_id,
			ip_address=nat_vm_private_ip,
		).data

		if not private_ip:
			frappe.throw(
				f"Private IP {nat_vm_private_ip} not found. "
				f"Please verify the private IP address and subnet configuration."
			)

		route_table = vcn_client.create_route_table(
			CreateRouteTableDetails(
				compartment_id=self.oci_tenancy,
				vcn_id=self.vpc_id,
				display_name=f"Frappe Cloud - {self.name} - NAT Route Table",
				route_rules=[
					RouteRule(
						destination="0.0.0.0/0",
						destination_type="CIDR_BLOCK",
						network_entity_id=private_ip[0].id,
					),
				],
			)
		).data

		self.oci_nat_route_table_id = route_table.id
		self.save()

		return route_table.id

	def attach_route_table_to_instance_vnic_oci(self, instance: VirtualMachine, nat_route_table_id: str):
		# Called when we create private instances or during IP removal process
		# Used to attach/replace the default route table of the VNIC attached to the instance to the NAT route table
		compute_client = ComputeClient(self.get_oci_config())
		network_client = VirtualNetworkClient(self.get_oci_config())

		vnic_attachments = compute_client.list_vnic_attachments(
			compartment_id=self.oci_tenancy,
			instance_id=instance.instance_id,
		).data

		if not vnic_attachments:
			frappe.throw(
				f"No VNIC attached to instance {instance.instance_id}. "
				f"Please verify the instance configuration."
			)

		try:
			network_client.update_vnic(
				vnic_attachments[0].vnic_id,
				UpdateVnicDetails(
					route_table_id=nat_route_table_id,
				),
			)
		except Exception as e:
			frappe.throw(
				f"Failed to attach NAT route table {nat_route_table_id} to VNIC {vnic_attachments[0].vnic_id}. "
				f"Error: {e!s}"
			)

	def create_nat_security_group(self):
		client = self.get_aws_client()
		response = client.create_security_group(
			GroupName=f"Frappe Cloud - {self.name} - NAT - Security Group",
			Description="Allow Inbound Traffic on NAT",
			VpcId=self.vpc_id,
			TagSpecifications=[
				{
					"ResourceType": "security-group",
					"Tags": [
						{
							"Key": "Name",
							"Value": f"Frappe Cloud - {self.name} - NAT - Security Group",
						},
					],
				},
			],
		)
		self.nat_security_group_id = response["GroupId"]

		client.authorize_security_group_ingress(
			GroupId=self.nat_security_group_id,
			IpPermissions=[
				{
					"IpProtocol": "-1",
					"IpRanges": [
						{
							"CidrIp": self.subnet_cidr_block,
							"Description": "Allow everything from private network",
						}
					],
				},
			],
		)

	def get_oci_public_key_fingerprint(self):
		match = re.match(
			r"-*BEGIN PUBLIC KEY-*(.*?)-*END PUBLIC KEY-*",
			"".join(self.oci_public_key.splitlines()),
		)
		base64_key = match.group(1).encode("utf-8")
		binary_key = base64.b64decode(base64_key)
		digest = hashlib.md5(binary_key).hexdigest()
		return ":".join(wrap(digest, 2))

	def get_oci_config(self):
		# Stupid Password field, replaces newines with spaces
		private_key = (
			self.get_password("oci_private_key").replace(" ", "\n").replace("\nPRIVATE\n", " PRIVATE ")
		)

		config = {
			"user": self.oci_user,
			"fingerprint": self.get_oci_public_key_fingerprint(),
			"tenancy": self.oci_tenancy,
			"region": self.region,
			"key_content": private_key,
		}
		validate_config(config)
		return config

	def set_oci_availability_zone(self):
		identity_client = IdentityClient(self.get_oci_config())
		availability_domain = identity_client.list_availability_domains(self.oci_tenancy).data[0].name
		self.availability_zone = availability_domain

	def provision_on_oci(self):
		vcn_client = VirtualNetworkClient(self.get_oci_config())
		vcn = vcn_client.create_vcn(
			CreateVcnDetails(
				compartment_id=self.oci_tenancy,
				display_name=f"Frappe Cloud - {self.name}",
				cidr_block=self.subnet_cidr_block,
			)
		).data
		self.vpc_id = vcn.id
		self.route_table_id = vcn.default_route_table_id
		self.network_acl_id = vcn.default_security_list_id

		time.sleep(1)
		# https://www.iana.org/assignments/protocol-numbers/protocol-numbers.xhtml
		# 1 ICMP
		# 6 TCP
		# 17 UDP
		security_group = vcn_client.create_network_security_group(
			CreateNetworkSecurityGroupDetails(
				compartment_id=self.oci_tenancy,
				display_name=f"Frappe Cloud - {self.name} - Security Group",
				vcn_id=self.vpc_id,
			)
		).data
		self.security_group_id = security_group.id

		time.sleep(1)
		vcn_client.add_network_security_group_security_rules(
			self.security_group_id,
			AddNetworkSecurityGroupSecurityRulesDetails(
				security_rules=[
					AddSecurityRuleDetails(
						description="HTTP from anywhere",
						direction="INGRESS",
						protocol="6",
						source="0.0.0.0/0",
						tcp_options=TcpOptions(destination_port_range=PortRange(min=80, max=80)),
					),
					AddSecurityRuleDetails(
						description="HTTPS from anywhere",
						direction="INGRESS",
						protocol="6",
						source="0.0.0.0/0",
						tcp_options=TcpOptions(destination_port_range=PortRange(min=443, max=443)),
					),
					AddSecurityRuleDetails(
						description="SSH from anywhere",
						direction="INGRESS",
						protocol="6",
						source="0.0.0.0/0",
						tcp_options=TcpOptions(destination_port_range=PortRange(min=22, max=22)),
					),
					AddSecurityRuleDetails(
						description="MariaDB from private network",
						direction="INGRESS",
						protocol="6",
						source=self.subnet_cidr_block,
						tcp_options=TcpOptions(destination_port_range=PortRange(min=3306, max=3306)),
					),
					AddSecurityRuleDetails(
						description="SSH from private network",
						direction="INGRESS",
						protocol="6",
						source=self.subnet_cidr_block,
						tcp_options=TcpOptions(destination_port_range=PortRange(min=22000, max=22999)),
					),
					AddSecurityRuleDetails(
						description="ICMP from anywhere",
						direction="INGRESS",
						protocol="1",
						source="0.0.0.0/0",
						# Ignoring IcmpOptions for now. https://docs.oracle.com/en-us/iaas/tools/python/2.117.0/api/core/models/oci.core.models.IcmpOptions.html#oci.core.models.IcmpOptions
					),
					AddSecurityRuleDetails(
						description="Everything to anywhere",
						direction="EGRESS",
						protocol="all",
						destination="0.0.0.0/0",
					),
				],
			),
		)

		time.sleep(1)
		proxy_security_group = vcn_client.create_network_security_group(
			CreateNetworkSecurityGroupDetails(
				compartment_id=self.oci_tenancy,
				display_name=f"Frappe Cloud - {self.name} - Proxy - Security Group",
				vcn_id=self.vpc_id,
			)
		).data
		self.proxy_security_group_id = proxy_security_group.id

		time.sleep(1)

		self.create_nat_security_group_oci()

		time.sleep(1)

		vcn_client.add_network_security_group_security_rules(  # noqa: B018
			self.proxy_security_group_id,
			AddNetworkSecurityGroupSecurityRulesDetails(
				security_rules=[
					AddSecurityRuleDetails(
						description="SSH proxy from anywhere",
						direction="INGRESS",
						protocol="6",
						source="0.0.0.0/0",
						tcp_options=TcpOptions(destination_port_range=PortRange(min=2222, max=2222)),
					),
					AddSecurityRuleDetails(
						description="MariaDB from anywhere",
						direction="INGRESS",
						protocol="6",
						source="0.0.0.0/0",
						tcp_options=TcpOptions(destination_port_range=PortRange(min=3306, max=3306)),
					),
					AddSecurityRuleDetails(
						description="NFS from from anywhere",
						direction="INGRESS",
						protocol="6",
						source="0.0.0.0/0",
						tcp_options=TcpOptions(destination_port_range=PortRange(min=2049, max=2049)),
					),
					AddSecurityRuleDetails(
						description="Everything to anywhere",
						direction="EGRESS",
						protocol="all",
						destination="0.0.0.0/0",
					),
				],
			),
		).data

		time.sleep(1)
		subnet = vcn_client.create_subnet(
			CreateSubnetDetails(
				compartment_id=self.oci_tenancy,
				display_name=f"Frappe Cloud - {self.name} - Public Subnet",
				vcn_id=self.vpc_id,
				cidr_block=self.subnet_cidr_block,
				route_table_id=self.route_table_id,
				security_list_ids=[self.network_acl_id],
			)
		).data
		self.subnet_id = subnet.id

		time.sleep(1)
		# Don't associate IGW with any route table Otherwise it fails with "Rules in the route table must use private IP"
		internet_gateway = vcn_client.create_internet_gateway(
			CreateInternetGatewayDetails(
				compartment_id=self.oci_tenancy,
				display_name=f"Frappe Cloud - {self.name} - Internet Gateway",
				is_enabled=True,
				vcn_id=self.vpc_id,
			)
		).data
		self.internet_gateway_id = internet_gateway.id

		time.sleep(1)
		vcn_client.update_route_table(
			self.route_table_id,
			UpdateRouteTableDetails(
				route_rules=[
					RouteRule(
						destination="0.0.0.0/0",
						network_entity_id=self.internet_gateway_id,
					)
				]
			),
		)

		self.save()

	def get_available_vmi(self, series, platform=None) -> str | None:
		"""Virtual Machine Image available in region [if not hetzner] for given series"""
		region = self.region if self.cloud_provider != "Hetzner" else None
		return VirtualMachineImage.get_available_for_series(
			series, cloud_provider=self.cloud_provider, region=region, platform=platform
		)

	@property
	def server_doctypes(self):
		server_doctypes = {**self.base_servers}
		if not self.public:
			server_doctypes = {**server_doctypes, **self.private_servers}
		return server_doctypes

	def get_same_region_vmis(self, platform="x86_64", get_series=False) -> list[str]:
		vmis = []
		for series in list(self.server_doctypes.values()):
			vmis.extend(
				frappe.get_all(
					"Virtual Machine Image",
					filters={
						"region": self.region,
						"series": series,
						"status": "Available",
						"public": True,
						"platform": "x86_64" if series == "n" else platform,
						"cloud_provider": self.cloud_provider,
					},
					limit=1,
					order_by="creation DESC",
					pluck="name" if not get_series else "series",
				)
			)

		return vmis

	def get_other_region_vmis(self, platform="x86_64", get_series=False) -> list[str]:
		vmis = []
		for series in list(self.server_doctypes.values()):
			vmis.extend(
				frappe.get_all(
					"Virtual Machine Image",
					filters={
						"region": ("!=", self.region),
						"series": series,
						"status": "Available",
						"public": True,
						"platform": "x86_64" if series == "n" else platform,
						"cloud_provider": self.cloud_provider,
					},
					limit=1,
					order_by="creation DESC",
					pluck="name" if not get_series else "series",
				)
			)

		return vmis

	def copy_virtual_machine_images(self) -> Generator[VirtualMachineImage, None, None]:
		"""Creates VMIs required for the cluster"""
		copies = []
		for vmi in set(self.get_other_region_vmis()) - set(self.get_same_region_vmis()):
			copies.append(
				VirtualMachineImage(
					"Virtual Machine Image",
					vmi,
				).copy_image(str(self.name))
			)
			frappe.db.commit()
		yield from copies

	@frappe.whitelist()
	def assign_nat_security_group(self):
		if self.cloud_provider == "AWS EC2":
			self.create_nat_security_group()
			self.save()
		elif self.cloud_provider == "Hetzner":
			self.create_nat_security_group_hetzner()
		elif self.cloud_provider == "OCI":
			self.create_nat_security_group_oci()

	@frappe.whitelist()
	def setup_vpc_flow_logs(self):
		"""Create an S3-delivered, ALL-traffic flow log for this cluster's VPC."""
		if self.cloud_provider != "AWS EC2":
			frappe.throw("VPC Flow Logs are only supported on AWS EC2", frappe.ValidationError)
		if self.status != "Active":
			frappe.throw("Cluster is not active", frappe.ValidationError)
		if not self.vpc_id:
			frappe.throw("Cluster has no VPC", frappe.ValidationError)
		if self.vpc_flow_logs_enabled:
			frappe.throw("VPC Flow Logs are already enabled", frappe.ValidationError)
		if not self.vpc_flow_logs_s3_bucket:
			frappe.throw("Set the VPC Flow Logs S3 bucket on the cluster first", frappe.ValidationError)

		response = self.get_aws_client().create_flow_logs(
			ResourceType="VPC",
			ResourceIds=[self.vpc_id],
			TrafficType="ALL",
			LogDestinationType="s3",
			LogDestination=f"arn:aws:s3:::{self.vpc_flow_logs_s3_bucket}",
			TagSpecifications=[
				{
					"ResourceType": "vpc-flow-log",
					"Tags": [{"Key": "Name", "Value": f"Frappe Cloud - {self.name} - Flow Logs"}],
				},
			],
		)
		# Fail loud at the boundary: CreateFlowLogs returns partial success.
		if response.get("Unsuccessful"):
			error = response["Unsuccessful"][0].get("Error", {})
			frappe.throw(f"Failed to create VPC Flow Logs: {error.get('Message', error)}")
		self.flow_log_id = response["FlowLogIds"][0]
		self.vpc_flow_logs_enabled = 1
		self.save()

	@frappe.whitelist()
	def create_proxy(self):
		"""Creates a proxy server for the cluster"""
		if self.get_same_region_vmis(get_series=True).count("n") < 1:
			frappe.throw(
				"Proxy Image not available in this region. Add them or wait for copy to complete",
				frappe.ValidationError,
			)
		if self.status != "Active":
			frappe.throw("Cluster is not active", frappe.ValidationError)

		self.create_server("Proxy Server", DEFAULT_SERVER_TITLE)

	@frappe.whitelist()
	def create_servers(self):
		"""Creates servers for the cluster"""
		if self.images_available < 1:
			frappe.throw(
				"Images are not available. Add them or wait for copy to complete",
				frappe.ValidationError,
			)
		if self.status != "Active":
			frappe.throw("Cluster is not active", frappe.ValidationError)

		for doctype, _ in self.base_servers.items():
			# TODO: remove Test title #
			server, _ = self.create_server(
				doctype,
				DEFAULT_SERVER_TITLE,
			)
			match doctype:  # for populating Server doc's fields; assume the trio is created together
				case "Database Server":
					self.database_server = server.name
				case "Proxy Server":
					self.proxy_server = server.name
		if self.public:
			return
		for doctype, _ in self.private_servers.items():
			self.create_server(
				doctype,
				DEFAULT_SERVER_TITLE,
				create_subscription=False,
			)

	def get_aws_client(self):
		return boto3.client(
			"ec2",
			region_name=self.region,
			aws_access_key_id=self.aws_access_key_id,
			aws_secret_access_key=self.get_password("aws_secret_access_key"),
		)

	def get_hetzner_client(self):
		from hcloud import Client

		api_token = self.get_password("hetzner_api_token")
		return Client(token=api_token)

	def _check_frappe_compute_machine_availability(
		self, machine_type: str | list, instance_id: str | None = None
	):
		api_secret = self.get_password("frappe_compute_api_secret")

		client = FrappeComputeClient(
			url=self.frappe_compute_base_url, api_key=self.frappe_compute_api_key, api_secret=api_secret
		)
		return client.check_machine_availability(machine_type, instance_id=instance_id)

	def _check_aws_machine_availability(self, machine_type: str | list) -> bool | dict[str, bool]:
		"""Check if instance offering in the region is present"""
		client = self.get_aws_client()
		response = client.describe_instance_type_offerings(
			Filters=[
				{
					"Name": "instance-type",
					"Values": [machine_type] if isinstance(machine_type, str) else machine_type,
				}
			]
		)
		if isinstance(machine_type, str):
			return bool(response.get("InstanceTypeOfferings"))
		results = {}
		available_machine_types = [r["InstanceType"] for r in response.get("InstanceTypeOfferings", [])]
		for m in machine_type:
			results[m] = m in available_machine_types
		return results

	def _check_oci_machine_availability(self, machine_type: str | list) -> bool | dict[str, bool]:
		"""
		We use machine type VM.Standard.E4.Flex or all OCI machines
		This simply checks if VM.Standard.E4.Flex is present in the region
		and the memory and cpu options are within supported limit.
		"""
		if isinstance(machine_type, list):
			results = {}
			for m in machine_type:
				results[m] = True
			return results
		return True

	def _get_hetzner_available_machine_types(self) -> set[str]:
		cache_key = f"hetzner_available_machine_types:{self.name}"
		available_machine_types = frappe.cache.get_value(cache_key, expires=True)
		if available_machine_types is None:
			available_machine_types = {
				server_type.name
				for server_type in self.get_hetzner_client().server_types.get_all()
				for offering in server_type.locations
				if offering.location.name == self.region and offering.available
			}
			frappe.cache.set_value(cache_key, available_machine_types, expires_in_sec=60 * 60)
		return available_machine_types

	def _check_hetzner_machine_availability(self, machine_type: str | list) -> bool | dict[str, bool]:
		available_machine_types = self._get_hetzner_available_machine_types()
		if isinstance(machine_type, str):
			return machine_type in available_machine_types
		return {m: m in available_machine_types for m in machine_type}

	@frappe.whitelist()
	def check_machine_availability(
		self, machine_type: str | list, instance_id: str | None = None
	) -> bool | dict[str, bool]:
		"Check availability of machine in the region before allowing provision"
		if self.cloud_provider == "AWS EC2":
			return self._check_aws_machine_availability(machine_type)
		if self.cloud_provider == "OCI":
			return self._check_oci_machine_availability(machine_type)
		if self.cloud_provider == "Hetzner":
			return self._check_hetzner_machine_availability(machine_type)
		if self.cloud_provider == "Frappe Compute":
			return self._check_frappe_compute_machine_availability(machine_type, instance_id)

		return True

	def get_aws_quota_client(self):
		return boto3.client(
			"service-quotas",
			region_name=self.region,
			aws_access_key_id=self.aws_access_key_id,
			aws_secret_access_key=self.get_password("aws_secret_access_key"),
		)

	def _get_plan_vcpu(self, machine_type: str) -> int:
		plans = frappe.get_all(
			"Server Plan",
			filters={"instance_type": machine_type, "cluster": self.name, "enabled": 1},
			fields=["vcpu"],
			limit=1,
		)
		if not plans:
			# Fall back to plans not tied to a specific cluster (e.g. basic/shared plans).
			plans = frappe.get_all(
				"Server Plan",
				filters={"instance_type": machine_type, "enabled": 1},
				fields=["vcpu"],
				limit=1,
			)
		if not plans:
			frappe.throw(
				f"No enabled Server Plan found for instance type {machine_type} in cluster {self.name}.",
				frappe.ValidationError,
			)
		return plans[0].vcpu or 0

	def _get_aws_current_vcpu_usage(self, quota_code: str) -> int:
		"""Sum vCPUs of non-terminated VMs in this cluster that belong to the given quota bucket."""
		families = {
			prefix for prefix, code in self._AWS_INSTANCE_FAMILY_QUOTA_CODES.items() if code == quota_code
		}
		if not families:
			return 0
		vm = frappe.qb.DocType("Virtual Machine")
		result = (
			frappe.qb.from_(vm)
			.select(Sum(vm.vcpu))
			.where(vm.cluster == self.name)
			.where(vm.status != "Terminated")
			.where(Criterion.any(vm.machine_type.like(f"{prefix}%") for prefix in families))
		).run()
		return (result and result[0][0]) or 0

	def _get_quota_code_for_machine_type(self, machine_type: str) -> str:
		m = re.match(r"^[a-z]+", machine_type.lower())
		prefix = m.group(0)[0] if m else "t"
		return self._AWS_INSTANCE_FAMILY_QUOTA_CODES.get(prefix, "L-1216C47A")

	def _get_replaced_vm_quota_info(self, virtual_machine: str | None) -> tuple[str | None, int]:
		"""Return (quota_code, vcpu_count) for the VM being replaced, or (None, 0)."""
		if not virtual_machine:
			return None, 0
		result = frappe.db.get_value("Virtual Machine", virtual_machine, ["machine_type", "vcpu"])
		if not result:
			return None, 0
		replaced_machine_type, replaced_vcpus = result
		if not replaced_machine_type:
			return None, 0
		return self._get_quota_code_for_machine_type(replaced_machine_type), replaced_vcpus or 0

	def _check_aws_quota(
		self, machine_type: str | list, virtual_machine: str | None = None
	) -> bool | dict[str, bool]:
		"""Check vCPU service quota before provisioning AWS instance(s).

		virtual_machine: name of the VM being replaced (resize). Its vCPUs
		are subtracted from its own quota bucket only — not from every bucket.
		"""
		machine_types = [machine_type] if isinstance(machine_type, str) else machine_type
		quota_client = self.get_aws_quota_client()
		replaced_quota_code, replaced_vcpus = self._get_replaced_vm_quota_info(virtual_machine)

		quota_to_types: dict[str, list[str]] = {}
		for mt in machine_types:
			quota_to_types.setdefault(self._get_quota_code_for_machine_type(mt), []).append(mt)

		results: dict[str, bool] = {}
		for quota_code, mts in quota_to_types.items():
			try:
				quota_resp = quota_client.get_service_quota(ServiceCode="ec2", QuotaCode=quota_code)
				limit = int(quota_resp["Quota"]["Value"])
			except Exception:
				for mt in mts:
					results[mt] = True
				continue

			bucket_replaced = replaced_vcpus if quota_code == replaced_quota_code else 0
			current_vcpus = self._get_aws_current_vcpu_usage(quota_code) - bucket_replaced
			for mt in mts:
				results[mt] = (current_vcpus + self._get_plan_vcpu(mt)) <= limit

		if isinstance(machine_type, str):
			return results.get(machine_type, True)
		return results

	def _get_hetzner_current_usage(self) -> tuple[int, int]:
		"""Return (server_count, vcpu_count) from all non-terminated Hetzner VMs (quota is global)."""
		vm = frappe.qb.DocType("Virtual Machine")
		result = (
			frappe.qb.from_(vm)
			.select(Count(vm.name), Sum(vm.vcpu))
			.where(vm.cloud_provider == "Hetzner")
			.where(vm.status != "Terminated")
		).run()
		count, vcpus = result[0] if result else (0, 0)
		return count or 0, vcpus or 0

	def _check_hetzner_quota(
		self, machine_type: str | list, virtual_machine: str | None = None
	) -> bool | dict[str, bool]:
		"""Check Hetzner quota against limits configured in Press Settings.

		virtual_machine: name of the VM being replaced (resize). When set,
		server count is unchanged and its vCPUs are subtracted from usage.
		"""
		machine_types = [machine_type] if isinstance(machine_type, str) else machine_type

		settings: "PressSettings" = frappe.get_single("Press Settings")
		vcpu_limit = settings.hetzner_vcpu_limit or 0
		server_limit = settings.hetzner_server_limit or 0

		if not vcpu_limit and not server_limit:
			if isinstance(machine_type, list):
				return {mt: True for mt in machine_type}
			return True

		current_servers, current_vcpus = self._get_hetzner_current_usage()

		is_resize = bool(virtual_machine)
		replaced_vcpus = (
			frappe.db.get_value("Virtual Machine", virtual_machine, "vcpu") or 0 if is_resize else 0
		)
		effective_vcpus = current_vcpus - replaced_vcpus

		results: dict[str, bool] = {}
		for mt in machine_types:
			vcpus_needed = self._get_plan_vcpu(mt)
			exceeds_server = not is_resize and server_limit and (current_servers + 1) > server_limit
			exceeds_vcpu = vcpu_limit and (effective_vcpus + vcpus_needed) > vcpu_limit
			results[mt] = not exceeds_server and not exceeds_vcpu

		if isinstance(machine_type, str):
			return results.get(machine_type, True)
		return results

	def _check_oci_quota(self, machine_type: str | list) -> bool | dict[str, bool]:
		"""OCI quota is enforced via IAM and the limits service at creation time; always returns available."""
		if isinstance(machine_type, list):
			return {mt: True for mt in machine_type}
		return True

	def _check_frappe_compute_quota(
		self, machine_type: str | list, instance_id: str | None = None
	) -> bool | dict[str, bool]:
		api_secret = self.get_password("frappe_compute_api_secret")
		client = FrappeComputeClient(
			url=self.frappe_compute_base_url,
			api_key=self.frappe_compute_api_key,
			api_secret=api_secret,
		)
		if not hasattr(client, "check_quota"):
			if isinstance(machine_type, list):
				return {mt: True for mt in machine_type}
			return True
		return client.check_quota(machine_type, instance_id=instance_id)

	def check_quota(
		self,
		machine_type: str | list,
		instance_id: str | None = None,
		virtual_machine: str | None = None,
	) -> bool | dict[str, bool]:
		"Check if sufficient quota exists to provision the machine type in this region"
		if self.cloud_provider == "AWS EC2":
			return self._check_aws_quota(machine_type, virtual_machine=virtual_machine)
		if self.cloud_provider == "OCI":
			return self._check_oci_quota(machine_type)
		if self.cloud_provider == "Hetzner":
			return self._check_hetzner_quota(machine_type, virtual_machine=virtual_machine)
		if self.cloud_provider == "Frappe Compute":
			return self._check_frappe_compute_quota(machine_type, instance_id)

		return True

	def create_firewall(self, rules, is_ingress=True, description=None):
		"""Creates a new firewall/security group and returns the firewall ID.

		rules should be a list of [port, protocol] pairs, e.g. [["22", "tcp"], ["51820", "udp"]].
		"""
		normalized_rules = self._normalize_firewall_rules(rules)

		if self.cloud_provider == "AWS EC2":
			return self.create_aws_firewall(normalized_rules, is_ingress, description)
		if self.cloud_provider == "Hetzner":
			return self.create_hetzner_firewall(normalized_rules, is_ingress, description)
		if self.cloud_provider == "OCI":
			return self.create_oci_firewall(normalized_rules, is_ingress, description)

		return None

	def delete_firewall(self, firewall_id):
		"""Deletes a firewall/security group by its ID."""
		try:
			if self.cloud_provider == "AWS EC2":
				self.delete_aws_firewall(firewall_id)
			elif self.cloud_provider == "Hetzner":
				self.delete_hetzner_firewall(firewall_id)
			elif self.cloud_provider == "OCI":
				self.delete_oci_firewall(firewall_id)
			elif self.cloud_provider == "DigitalOcean":
				self.delete_digital_ocean_firewall(firewall_id)
		except Exception as e:
			frappe.msgprint(f"Failed to delete firewall {firewall_id}: {e!s}")

	def delete_aws_firewall(self, firewall_id):
		client = self.get_aws_client()
		try:
			client.delete_security_group(GroupId=firewall_id)
		except client.exceptions.ClientError as e:
			if e.response["Error"]["Code"] != "InvalidGroup.NotFound":
				raise

	def delete_hetzner_firewall(self, firewall_id):
		client = self.get_hetzner_client()
		try:
			firewall = client.firewalls.get_by_id(firewall_id)
			if firewall:
				firewall.delete()
		except APIException as e:
			if e.code != "not_found":
				raise

	def delete_oci_firewall(self, firewall_id):
		vcn_client = VirtualNetworkClient(self.get_oci_config())
		try:
			vcn_client.delete_network_security_group(firewall_id)
		except oci.exceptions.ServiceError as e:
			if e.status != 404:
				raise

	def delete_digital_ocean_firewall(self, firewall_id):
		api_token = self.get_password("digital_ocean_api_token")
		client = pydo.Client(api_token)
		try:
			client.firewalls.delete(firewall_id)
		except Exception as e:
			if "not found" not in str(e).lower():
				raise

	def create_aws_firewall(self, rules: list[tuple[str | int, str]], is_ingress: bool, description: str):
		client = self.get_aws_client()
		sg_name = f"Frappe Cloud - {self.name} - Custom - {frappe.generate_hash(length=4)}"
		response = client.create_security_group(
			GroupName=sg_name,
			Description=description or "Custom Security Group",
			VpcId=self.vpc_id,
		)
		sg_id = response["GroupId"]

		ip_permissions = []
		for port, protocol in rules:
			from_port, to_port = self._parse_port_range(port)
			ip_permissions.append(
				{
					"FromPort": from_port,
					"ToPort": to_port,
					"IpProtocol": protocol,
					"IpRanges": [{"CidrIp": "0.0.0.0/0", "Description": description or ""}],
				}
			)

		if is_ingress:
			client.authorize_security_group_ingress(GroupId=sg_id, IpPermissions=ip_permissions)
		else:
			client.authorize_security_group_egress(GroupId=sg_id, IpPermissions=ip_permissions)

		return sg_id

	def create_hetzner_firewall(self, rules, is_ingress, description):
		client = self.get_hetzner_client()
		firewall_rules = []
		for port, protocol in rules:
			rule_params = {
				"description": description,
				"direction": "in" if is_ingress else "out",
				"protocol": protocol,
				"port": str(port),
			}
			if is_ingress:
				rule_params["source_ips"] = ["0.0.0.0/0"]
			else:
				rule_params["destination_ips"] = ["0.0.0.0/0"]
			firewall_rules.append(HetznerFirewallRule(**rule_params))

		firewall_response = client.firewalls.create(
			name=f"Frappe Cloud - {self.name} - Custom - {frappe.generate_hash(length=4)}",
			rules=firewall_rules,
		)
		return firewall_response.firewall.id

	def create_oci_firewall(self, rules, is_ingress, description):
		vcn_client = VirtualNetworkClient(self.get_oci_config())
		security_group = vcn_client.create_network_security_group(
			CreateNetworkSecurityGroupDetails(
				compartment_id=self.oci_tenancy,
				display_name=f"Frappe Cloud - {self.name} - Custom - {frappe.generate_hash(length=4)}",
				vcn_id=self.vpc_id,
			)
		).data

		security_rules = []
		if isinstance(is_ingress, str):
			is_ingress = is_ingress.lower() in ["in", "ingress"]
		for port, protocol in rules:
			from_port, to_port = self._parse_port_range(port)
			oci_protocol = "6" if protocol == "tcp" else "17"
			rule_details = {
				"description": description,
				"direction": "INGRESS" if is_ingress else "EGRESS",
				"protocol": oci_protocol,
			}
			if protocol == "tcp":
				rule_details["tcp_options"] = TcpOptions(
					destination_port_range=PortRange(min=from_port, max=to_port)
				)
			else:
				rule_details["udp_options"] = UdpOptions(
					destination_port_range=PortRange(min=from_port, max=to_port)
				)
			if is_ingress:
				rule_details["source"] = "0.0.0.0/0"
			else:
				rule_details["destination"] = "0.0.0.0/0"

			security_rules.append(AddSecurityRuleDetails(**rule_details))

		vcn_client.add_network_security_group_security_rules(
			security_group.id,
			AddNetworkSecurityGroupSecurityRulesDetails(security_rules=security_rules),
		)
		return security_group.id

	def _normalize_firewall_rules(self, rules) -> list[tuple[str | int, str]]:
		if isinstance(rules, (str, int)):
			rules = [[rules, "tcp"]]

		normalized_rules: list[tuple[str | int, str]] = []
		for rule in rules:
			if isinstance(rule, (str, int)):
				port, protocol = rule, "tcp"
			elif isinstance(rule, (list, tuple)) and len(rule) == 2:
				port, protocol = rule
			else:
				frappe.throw(
					"Please provide each firewall rule as [port, protocol], for example: [['22', 'tcp'], ['51820', 'udp']]"
				)

			normalized_rules.append((port, self._normalize_firewall_protocol(protocol)))

		if not normalized_rules:
			frappe.throw("Please provide at least one firewall rule.")

		return normalized_rules

	def _normalize_firewall_protocol(self, protocol: str) -> str:
		protocol = (protocol or "tcp").lower().strip()
		if protocol not in {"tcp", "udp"}:
			frappe.throw("Please use a supported firewall protocol: tcp or udp.")
		return protocol

	def _parse_port_range(self, port: str | int) -> tuple[int, int]:
		if isinstance(port, int):
			return port, port
		if isinstance(port, str) and "-" in port:
			start, end = port.split("-")
			return int(start), int(end)
		return int(port), int(port)

	def create_vm(
		self,
		machine_type: str,
		platform: str,
		disk_size: int,
		domain: str,
		series: str,
		team: str,
		data_disk_snapshot: str | None = None,
		temporary_server: bool = False,
		kms_key_id: str | None = None,
		vmi_series: str | None = None,
		assign_public_ip: bool = True,
	) -> "VirtualMachine":
		"""Creates a Virtual Machine for the cluster
		temporary_server: If you are creating a temporary server for some special purpose, set this to True.
				This will use a different nameing series `t` for the server to avoid conflicts
				with the regular servers.
		"""
		vmi_series = vmi_series or series
		return frappe.get_doc(
			{
				"doctype": "Virtual Machine",
				"cluster": self.name,
				"domain": domain,
				"series": "t" if temporary_server else series,
				"disk_size": disk_size,
				"machine_type": machine_type,
				"platform": platform,
				"virtual_machine_image": self.get_available_vmi(vmi_series, platform=platform),
				"team": team,
				"data_disk_snapshot": data_disk_snapshot,
				"kms_key_id": kms_key_id,
				"assign_public_ip": assign_public_ip,
			},
		).insert()

	def get_default_instance_type(self):
		if self.cloud_provider == "AWS EC2":
			return "t3.medium"
		if self.cloud_provider == "OCI":
			return "VM.Standard.E4.Flex"
		if self.cloud_provider == "Hetzner":
			return "cpx21"
		if self.cloud_provider == "Frappe Compute":
			return "CPX22"
		return None

	def get_or_create_basic_plan(self, server_type) -> ServerPlan:
		plan = frappe.db.exists("Server Plan", f"Basic Cluster - {server_type}")
		if plan:
			return frappe.get_doc("Server Plan", f"Basic Cluster - {server_type}")
		return frappe.get_doc(
			{
				"doctype": "Server Plan",
				"name": f"Basic Cluster - {server_type}",
				"title": f"Basic Cluster - {server_type}",
				"instance_type": self.get_default_instance_type(),
				"price_inr": 0,
				"price_usd": 0,
				"vcpu": 2,
				"memory": 4096,
				"disk": 50,
			}
		).insert(ignore_permissions=True, ignore_if_duplicate=True)

	def create_unified_server(
		self,
		title: str,
		plan: ServerPlan,
		team: str | None = None,
		auto_increase_storage: bool | None = False,
	) -> tuple[Server, DatabaseServer, PressJob]:
		"""Minimal creation of a unified server with app and database on same vmi"""
		# Accepting only arguments allowed via the API to create a server.
		# Other arguments can be added laters.

		nat_server = self.get_nat_server_if_supported()
		team = team or get_current_team()
		vm = self.create_vm(
			machine_type=str(plan.instance_type),
			platform=plan.platform,
			disk_size=plan.disk,
			domain=frappe.db.get_single_value("Press Settings", "domain"),
			series=self.unified_server_series,
			team=team,
			assign_public_ip=not bool(nat_server),
		)
		server, database_server = vm.create_unified_server()

		server.title = f"{title} - Unified"
		database_server.title = f"{title} - Database"

		# Common configurations
		server.ram = database_server.ram = plan.memory
		server.auto_increase_storage = database_server.auto_increase_storage = auto_increase_storage
		server.plan = database_server.plan = plan.name

		# Server configurations
		server.new_worker_allocation = True
		server.database_server = database_server.name
		server.proxy_server = self.proxy_server
		server.nat_server = nat_server

		# Database configurations
		database_server.auto_purge_binlog_based_on_size = True
		database_server.binlog_max_disk_usage_percent = 75 if auto_increase_storage else 20
		database_server.nat_server = nat_server

		server.save()  # Creating server before database server to use the preset agent password
		database_server.save()

		# Deliberately skipping subscription creation for database server
		server.create_subscription(plan.name)

		job = server.run_press_job(
			"Create Server", arguments=None
		)  # Deliberately calling via `Server` and not `Database Server`

		# TODO: Create new press job to create unified server.
		return server, database_server, job

	def create_server(  # noqa: C901
		self,
		doctype: str,
		title: str,
		plan: ServerPlan | None = None,
		domain: str | None = None,
		team: str | None = None,
		create_subscription=True,
		auto_increase_storage: bool = False,
		data_disk_snapshot: str | None = None,
		temporary_server: bool = False,
		is_for_recovery: bool = False,
		setup_db_replication: bool = False,
		master_db_server: str | None = None,
		press_job_arguments: dict[str, typing.Any] | None = None,
		kms_key_id: str | None = None,
		is_secondary: bool = False,
		primary: str | None = None,
		public: bool = False,
	) -> tuple[BaseServer | MonitorServer | LogServer, PressJob]:
		"""Creates a server for the cluster

		temporary_server: If you are creating a temporary server for some special purpose, set this to True.
			This will use a different nameing series `t` for the server to avoid conflicts
			with the regular servers.
		"""

		if press_job_arguments is None:
			press_job_arguments = {}

		if setup_db_replication:
			if doctype != "Database Server":
				frappe.throw(
					"Replication can only be set up for Database Servers",
					frappe.ValidationError,
				)
			if not master_db_server:
				frappe.throw(
					"Please provide the master database server for replication setup", frappe.ValidationError
				)
			if frappe.get_value("Database Server", master_db_server, "status") != "Active":
				frappe.throw(
					"Master Database Server is not active. Please check the status of the server before creating replication.",
					frappe.ValidationError,
				)

		nat_server = self.get_nat_server_if_supported()
		domain = domain or frappe.db.get_single_value("Press Settings", "domain")
		server_series = {**self.base_servers, **self.private_servers}
		team = team or get_current_team()
		plan = plan or self.get_or_create_basic_plan(doctype)
		assert plan.instance_type is not None, "Instance type is required in the plan"
		if not self.check_quota(str(plan.instance_type)):
			frappe.throw(
				f"Insufficient quota to provision {plan.instance_type} in this region. Please try again after a few hours or reach out at support.frappe.io.",
				frappe.ValidationError,
			)
		vm = self.create_vm(
			str(plan.instance_type),
			plan.platform,
			plan.disk,
			domain,
			server_series[doctype] if not is_secondary else self.secondary_server_series,
			team,
			data_disk_snapshot=data_disk_snapshot,
			temporary_server=temporary_server,
			kms_key_id=kms_key_id,
			vmi_series="f" if is_secondary else None,  # Just use `f` series for secondary servers
			assign_public_ip=not (doctype in ("Server", "Database Server") and nat_server),
		)
		server: BaseServer | MonitorServer | LogServer | None = None
		match doctype:
			case "Database Server":
				server = vm.create_database_server()
				server.ram = plan.memory
				server.title = f"{title} - Database"
				server.auto_increase_storage = auto_increase_storage
				server.is_for_recovery = is_for_recovery

				if setup_db_replication:
					server.is_primary = False
					server.primary = master_db_server

				if server.auto_increase_storage:
					server.auto_purge_binlog_based_on_size = True
					server.binlog_max_disk_usage_percent = 75
				else:
					server.auto_purge_binlog_based_on_size = True
					server.binlog_max_disk_usage_percent = 20

				server.nat_server = nat_server
			case "Server":
				server = vm.create_server(is_secondary=is_secondary, primary=primary)
				server.title = f"{title} - Application" if not is_secondary else title
				server.ram = plan.memory
				if hasattr(self, "database_server") and self.database_server:
					server.database_server = self.database_server

				if not hasattr(self, "proxy_server") or not self.proxy_server:
					frappe.throw(
						"Please set the Proxy Server to Cluster record before creating the App Server",
						frappe.ValidationError,
					)
				else:
					server.proxy_server = self.proxy_server

				server.new_worker_allocation = True
				server.auto_increase_storage = auto_increase_storage
				server.is_for_recovery = is_for_recovery
				server.nat_server = nat_server
			case "Proxy Server":
				server = vm.create_proxy_server()
				server.title = f"{title} - Proxy"
			case "Monitor Server":
				server = vm.create_monitor_server()
				server.title = f"{title} - Monitor"
			case "Log Server":
				server = vm.create_log_server()
				server.title = f"{title} - Log"
			case _:
				raise NotImplementedError

		if create_subscription:
			server.plan = plan.name

		# Mark the App Server as public when requested (e.g. auto-cluster
		# creation).  The Server.on_update hook will sync the flag to the
		# linked Database Server automatically.
		if public and doctype == "Server":
			server.public = True

		server.save()

		if create_subscription:
			server.create_subscription(plan.name)

		job_arguments: dict[str, str | bool | None] = {}
		if setup_db_replication:
			job_arguments["master_db_server"] = master_db_server
			job_arguments["setup_db_replication"] = True
			job_arguments.update(press_job_arguments)
		job = server.run_press_job("Create Server", arguments=job_arguments)

		return server, job

	@classmethod
	def get_all_for_new_bench(cls, extra_filters=None) -> list[dict[str, str]]:
		if extra_filters is None:
			extra_filters = {}
		cluster_names = unique(frappe.db.get_all("Server", filters={"status": "Active"}, pluck="cluster"))
		# Temporarily here to skip the Frappe Compute cloud provider
		filters = {"name": ("in", cluster_names), "public": True}

		return frappe.db.get_all(
			"Cluster",
			filters={**filters, **extra_filters},
			fields=["name", "title", "image", "beta"],
		)

	def find_server_plan_with_compute_config(
		self,
		server_type: Literal["Server", "Database Server"],
		vcpu: int,
		memory: int,
		platform: Literal["arm64", "amd64", "x86_64"] | None = None,
	) -> str | None:
		platforms = [platform] if platform else ["arm64", "amd64", "x86_64"]  # Priority of platform
		best_plan = None
		best_score = float("inf")

		for platform in platforms:
			plans = frappe.get_all(
				"Server Plan",
				filters={
					"enabled": True,
					"legacy_plan": False,
					"cluster": self.name,
					"platform": platform,
					"server_type": server_type,
					"premium": False,
				},
				fields=["name", "vcpu", "memory", "platform"],
			)

			# Skip platform if no plans available
			if not plans:
				continue

			# Find best plan for this platform
			for plan in plans:
				vcpu_diff = abs(plan.vcpu - vcpu) / max(vcpu, 1) * 100
				memory_diff = abs(plan.memory - memory) / max(memory, 1) * 100

				# Calculate weighted average difference (you can adjust weights as needed)
				total_score = (vcpu_diff * 0.4) + (memory_diff * 0.2)

				# Prefer plans that meet or exceed requirements rather than fall short
				# Add penalty if plan doesn't meet minimum requirements
				penalty = 0
				if plan.vcpu < vcpu:
					penalty += 50
				if plan.memory < memory:
					penalty += 50

				final_score = total_score + penalty

				# Update best plan if this one is better
				if final_score < best_score:
					best_score = final_score
					best_plan = plan.name

			return best_plan
		return None

	def get_running_vm_count(self) -> int:
		"""Returns count of active (non-terminated, non-stopped) VMs in this cluster."""
		return frappe.db.count(
			"Virtual Machine",
			{
				"cluster": self.name,
				"status": ("!=", "Terminated"),
			},
		)

	@frappe.whitelist()
	def create_auto_cluster(self):
		frappe.enqueue_doc(
			"Cluster",
			self.cluster,
			"create_auto_cluster",
			queue="long",
			timeout=1800,
		)
		return "Queued..."

	def _create_auto_cluster(self):
		"""Provisions a new independent cluster cloned from this one.

		Called as a background job when ``get_running_vm_count()`` reaches
		``max_servers``.  The new cluster is fully self-contained (no parent
		link) and inherits ``enable_auto_cluster`` / ``max_servers`` so it
		will itself spawn the next cluster when it fills up.

		Naming convention: ``mumbai`` -> ``mumbai-1`` -> ``mumbai-2``; a
		re-triggered ``mumbai`` (after some children were archived) produces
		``mumbai-3`` because the global max across all children is used.
		"""
		# Guard: if the flag was cleared between the enqueue and now, bail out.
		if not frappe.db.get_value("Cluster", self.name, "auto_cluster_triggered"):
			return

		# The root cluster is `self` when this is the original cluster, or the
		# value of `derived_cluster_from` when this cluster is itself
		# auto-created.  All auto-generated siblings store the *same* root name,
		# so counting them is a single indexed DB query instead of a regex scan.
		root_name = self.derived_cluster_from or self.name

		# Find the highest sequential suffix already used under this root.
		children = frappe.get_all(
			"Cluster",
			{"derived_cluster_from": root_name},
			pluck="name",
		)

		new_n = len(children) + 1
		new_name = f"{root_name}-{new_n}"
		new_title = f"{self.title or root_name} {new_n}"

		cluster_data: dict = {
			"doctype": "Cluster",
			"name": new_name,
			"title": new_title,
			"status": "Active",
			"cloud_provider": self.cloud_provider,
			"region": self.region,
			"availability_zone": self.availability_zone,
			"ssh_key": self.ssh_key,
			"public": self.public,
			"hybrid": self.hybrid,
			"beta": self.beta,
			"team": self.team,
			"country": self.country,
			# Plans
			"default_app_server_plan": self.default_app_server_plan,
			"default_db_server_plan": self.default_db_server_plan,
			"default_app_server_plan_type": self.default_app_server_plan_type,
			"default_db_server_plan_type": self.default_db_server_plan_type,
			"by_default_select_unified_mode": self.by_default_select_unified_mode,
			# Features
			"has_arm_support": self.has_arm_support,
			"has_unified_server_support": self.has_unified_server_support,
			"has_add_on_storage_support": self.has_add_on_storage_support,
			"enable_autoscaling": self.enable_autoscaling,
			"enable_periodic_flush_table": self.enable_periodic_flush_table,
			"flush_table_execution_hour": self.flush_table_execution_hour,
			"disable_public_ips_for_servers": self.disable_public_ips_for_servers,
			# Auto-cluster (inherited so the new cluster chains when it fills up)
			"enable_auto_cluster": self.enable_auto_cluster,
			"max_servers": self.max_servers,
			# Parent reference - always points to the original root cluster so
			# that siblings share a single `derived_cluster_from` value and
			# can be counted with a single indexed query.
			"derived_cluster_from": root_name,
			# App-server count is configured on the root; children inherit it.
			"auto_cluster_app_server_count": self.auto_cluster_app_server_count or 2,
		}

		# Copy provider-specific credentials
		if self.cloud_provider == "AWS EC2":
			cluster_data["aws_access_key_id"] = self.aws_access_key_id
			cluster_data["aws_secret_access_key"] = self.get_password("aws_secret_access_key")
		elif self.cloud_provider == "Hetzner":
			cluster_data["hetzner_api_token"] = self.get_password("hetzner_api_token")
		elif self.cloud_provider == "OCI":
			cluster_data["oci_user"] = self.oci_user
			cluster_data["oci_tenancy"] = self.oci_tenancy
			cluster_data["oci_public_key"] = self.oci_public_key
			cluster_data["oci_private_key"] = self.get_password("oci_private_key")
		elif self.cloud_provider == "DigitalOcean":
			cluster_data["digital_ocean_api_token"] = self.get_password("digital_ocean_api_token")
		elif self.cloud_provider == "Frappe Compute":
			cluster_data["frappe_compute_base_url"] = self.frappe_compute_base_url
			cluster_data["frappe_compute_api_key"] = self.frappe_compute_api_key
			cluster_data["frappe_compute_api_secret"] = self.get_password("frappe_compute_api_secret")

		new_cluster: Cluster = frappe.get_doc(cluster_data).insert(ignore_permissions=True)
		frappe.db.commit()

		new_cluster.reload()

		# Images are typically already available when the new cluster shares
		# the same region.  Fall back to copying if not.
		if new_cluster.images_available < 1:
			new_cluster._add_images()
			frappe.db.commit()
			new_cluster.reload()

		# Provision: 1 Proxy + 2 public (App + DB) server pairs.
		new_cluster._provision_auto_cluster_servers()
		frappe.db.commit()

	def _provision_auto_cluster_servers(self):
		"""Creates the initial servers for an auto-created cluster.

		Creates 1 Proxy Server and N public App + Database Server pairs,
		where N is ``auto_cluster_app_server_count`` (default 2, set on the
		root cluster and inherited by all children).

		The App Servers are marked ``public = True`` so they are available
		for site / bench placement immediately.  The Database Server's
		``public`` flag is synced automatically by the Server ``on_update``
		hook when the linked App Server is saved.
		"""
		num_pairs = self.auto_cluster_app_server_count or 1

		app_plan = (
			frappe.get_doc("Server Plan", self.default_app_server_plan)
			if self.default_app_server_plan
			else None
		)
		db_plan = (
			frappe.get_doc("Server Plan", self.default_db_server_plan)
			if self.default_db_server_plan
			else None
		)

		# --- 1. Proxy Server ------------------------------------------------
		proxy, _ = self.create_server("Proxy Server", DEFAULT_SERVER_TITLE)
		self.proxy_server = proxy.name
		frappe.db.commit()

		# --- 2. N public App + DB pairs -------------------------------------
		for pair_index in range(1, num_pairs + 1):
			# Database Server for this pair
			db_server, _ = self.create_server(
				"Database Server", f"Public DB Server {pair_index}", plan=db_plan
			)
			self.database_server = db_server.name

			# App Server linked to the DB and proxy above, marked public
			self.create_server(
				"Server",
				f"Public App Server {pair_index}",
				plan=app_plan,
				public=True,
			)
			frappe.db.commit()

	def get_nat_server_if_supported(self):
		if self.disable_public_ips_for_servers and self.cloud_provider in (
			"AWS EC2",
			"Frappe Compute",
			"Hetzner",
			"DigitalOcean",
			"OCI",
		):
			nat_server = frappe.db.get_value(
				"NAT Server",
				{"status": "Active", "cluster": self.name, "secondary_private_ip": ("is", "set")},
				"name",
			)
			if not nat_server:
				nat_server = frappe.db.get_value(
					"NAT Server", {"status": "Active", "cluster": self.name}, "name"
				)
			return nat_server
		return None
