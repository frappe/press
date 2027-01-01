# Copyright (c) 2020, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

import json
import shlex

import frappe
from frappe.utils import unique

from press.access.staff_roles import safe_for_readers
from press.press.doctype.ansible_console.ansible_console import AnsibleAdHoc
from press.press.doctype.server.server import BaseServer
from press.press.doctype.ssh_certificate_authority.ssh_certificate_authority import (
	SSHCertificateAuthority,
)
from press.runner import Ansible
from press.security import fail2ban
from press.utils import log_error

# ProxySQL image version rolled out to all proxies. Bumped from 2.3.2 to fix
# ProxySQL failing to serve newly issued Let's Encrypt certificates.
PROXYSQL_VERSION = "3.0.9"

# Host key of the `ssh` container, as the ssh_proxy role mounts it on the proxy.
SSH_PROXY_HOST_KEY = "/home/frappe/ssh/etc/ssh/ssh_host_rsa_key"


class ProxyServer(BaseServer):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from press.press.doctype.proxy_server_domain.proxy_server_domain import ProxyServerDomain

		agent_password: DF.Password | None
		auto_add_storage_max: DF.Int
		auto_add_storage_min: DF.Int
		auto_increase_storage: DF.Check
		bastion_server: DF.Link | None
		cluster: DF.Link | None
		disable_agent_job_auto_retry: DF.Check
		disable_agent_update: DF.Check
		domain: DF.Link | None
		domains: DF.Table[ProxyServerDomain]
		enabled_default_routing: DF.Check
		exclude_from_auto_selection: DF.Check
		frappe_public_key: DF.Code | None
		frappe_user_password: DF.Password | None
		halt_agent_jobs: DF.Check
		hostname: DF.Data
		hostname_abbreviation: DF.Data | None
		ip: DF.Data | None
		is_auditd_setup: DF.Check
		is_primary: DF.Check
		is_proxysql_setup: DF.Check
		is_replication_setup: DF.Check
		is_self_hosted: DF.Check
		is_server_setup: DF.Check
		is_ssh_proxy_setup: DF.Check
		is_static_ip: DF.Check
		is_wazuh_agent_installed: DF.Check
		wazuh_agent_status: DF.Data | None
		wazuh_install_last_attempt: DF.Datetime | None
		is_wireguard_setup: DF.Check
		mem_limits: DF.Code | None
		plan: DF.Link | None
		primary: DF.Link | None
		private_ip: DF.Data | None
		private_ip_interface_id: DF.Data | None
		private_mac_address: DF.Data | None
		private_vlan_id: DF.Data | None
		provider: DF.Literal[
			"Generic", "Scaleway", "AWS EC2", "OCI", "Hetzner", "Vodacom", "DigitalOcean", "Frappe Compute"
		]
		proxysql_admin_password: DF.Password | None
		public: DF.Check
		root_public_key: DF.Code | None
		self_hosted_server_domain: DF.Data | None
		ssh_certificate_authority: DF.Link | None
		ssh_port: DF.Int
		ssh_user: DF.Data | None
		status: DF.Literal["Pending", "Installing", "Active", "Broken", "Archived"]
		team: DF.Link | None
		tls_certificate_renewal_failed: DF.Check
		use_as_proxy_for_agent_and_metrics: DF.Check
		virtual_machine: DF.Link | None
		wireguard_interface_id: DF.Data | None
		wireguard_network: DF.Data | None
		wireguard_network_ip: DF.Data | None
		wireguard_port: DF.Int
		wireguard_private_key: DF.Password | None
		wireguard_public_key: DF.Password | None
	# end: auto-generated types

	def validate(self):
		super().validate()
		self.validate_domains()
		self.validate_proxysql_admin_password()

		if (
			not frappe.db.get_value(
				self.doctype,
				{
					"status": ["!=", "Archived"],
					"cluster": self.cluster,
					"use_as_proxy_for_agent_and_metrics": 1,
				},
			)
			and self.status != "Archived"
		):
			self.use_as_proxy_for_agent_and_metrics = 1

	def validate_domains(self):
		domains_to_validate = unique([self.domain] + [row.domain for row in self.domains])
		for domain in domains_to_validate:
			if not frappe.db.exists(
				"TLS Certificate", {"wildcard": True, "status": "Active", "domain": domain}
			):
				# frappe.throw(f"Valid wildcard TLS Certificate not found for {domain}")
				...

	def validate_proxysql_admin_password(self):
		if not self.proxysql_admin_password:
			self.proxysql_admin_password = frappe.generate_hash(length=32)

	def _setup_server(self):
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
				playbook="self_hosted_proxy.yml" if getattr(self, "is_self_hosted", False) else "proxy.yml",
				server=self,
				user=self.ssh_user or "root",
				port=self.ssh_port or 22,
				variables={
					"fail2ban_ignore_ips": fail2ban.ignore_ips(),
					"server": self.name,
					"workers": 1,
					"domain": self.domain,
					"agent_password": agent_password,
					"agent_repository_url": agent_repository_url,
					"monitoring_password": monitoring_password,
					"log_server": log_server,
					"kibana_password": kibana_password,
					"certificate_private_key": certificate.get_private_key(),
					"certificate_full_chain": certificate.full_chain,
					"certificate_intermediate_chain": certificate.intermediate_chain,
					"press_url": frappe.utils.get_url(),
				},
			)
			play = ansible.run()
			self.reload()
			if play.status == "Success":
				self.status = "Active"
				self.is_server_setup = True
				self.set_auditd_setup_from_base_playbook()
				self.install_wazuh_agent_if_configured()
			else:
				self.status = "Broken"
		except Exception:
			self.status = "Broken"
			log_error("Proxy Server Setup Exception", server=self.as_dict())
		self.save()

	def _install_exporters(self):
		monitoring_password = frappe.get_doc("Cluster", self.cluster).get_password("monitoring_password")
		try:
			ansible = Ansible(
				playbook="proxy_exporters.yml",
				server=self,
				user=self.ssh_user or "root",
				port=self.ssh_port or 22,
				variables={
					"private_ip": self.private_ip,
					"monitoring_password": monitoring_password,
				},
			)
			ansible.run()
		except Exception:
			log_error("Exporters Install Exception", server=self.as_dict())

	@frappe.whitelist()
	def setup_ssh_proxy(self):
		if not self.ssh_certificate_authority:
			frappe.throw("Please configure an SSH Certificate Authority before setting up the SSH Proxy.")

		frappe.enqueue_doc(self.doctype, self.name, "_setup_ssh_proxy", queue="long", timeout=1200)

	def _setup_ssh_proxy(self):
		settings = frappe.db.get_value(
			"Press Settings",
			None,
			["docker_registry_url", "docker_registry_username", "docker_registry_password"],
			as_dict=True,
		)
		ca = frappe.get_doc("SSH Certificate Authority", self.ssh_certificate_authority)
		try:
			ansible = Ansible(
				playbook="ssh_proxy.yml",
				server=self,
				user=self.ssh_user or "root",
				port=self.ssh_port or 22,
				variables={
					"registry_url": settings.docker_registry_url,
					"registry_username": settings.docker_registry_username,
					"registry_password": settings.docker_registry_password,
					"docker_image": ca.docker_image,
				},
			)
			play = ansible.run()
			if play.status == "Success":
				self.reload()
				self.is_ssh_proxy_setup = True
				self.save()
				# The image's certificate can be expired. Sign the new host key again.
				self._renew_ssh_host_certificate()
		except Exception:
			log_error("SSH Proxy Setup Exception", server=self.as_dict())

	@frappe.whitelist()
	def renew_ssh_host_certificate(self):
		if not self.ssh_certificate_authority:
			frappe.throw(
				"This proxy has no SSH Certificate Authority. Set one, then renew the host certificate again."
			)

		frappe.enqueue_doc(self.doctype, self.name, "_renew_ssh_host_certificate", queue="long", timeout=600)

	def _renew_ssh_host_certificate(self):
		"""Sign the existing host key again, so clients that pin the key keep working."""
		try:
			ca = SSHCertificateAuthority("SSH Certificate Authority", self.ssh_certificate_authority)
			public_key = self._run_on_proxy("Read the host key", f"cat {SSH_PROXY_HOST_KEY}.pub")
			self._install_ssh_host_certificate(ca.sign_host_key(public_key))
			# SIGHUP makes sshd re-exec and load the new certificate. Open sessions stay.
			self._run_on_proxy("Reload sshd", "docker kill --signal HUP ssh")
		except Exception:
			log_error("SSH Host Certificate Renewal Exception", doc=self)
			raise

	def _install_ssh_host_certificate(self, certificate: str):
		"""Replace the certificate only after the new file is complete and valid."""
		path = f"{SSH_PROXY_HOST_KEY}-cert.pub"
		self._run_on_proxy(
			"Write the host certificate",
			f"echo {shlex.quote(certificate.strip())} > {path}.new"
			f" && ssh-keygen -L -f {path}.new > /dev/null && mv {path}.new {path}",
		)

	def _run_on_proxy(self, step: str, command: str) -> str:
		result = AnsibleAdHoc(sources=f"{self.name},").run(command, self.name, raw_params=True)[0]
		if result["status"] != "Success":
			frappe.throw(f"{step} failed on {self.name}: {result['error'] or result['exception']}")
		return result["output"]

	@frappe.whitelist()
	def setup_proxysql(self):
		frappe.enqueue_doc(self.doctype, self.name, "_setup_proxysql", queue="long", timeout=1200)

	def _setup_proxysql(self):
		try:
			ansible = Ansible(
				playbook="proxysql.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables=self.get_proxysql_monitor_variables(),
			)
			play = ansible.run()
			if play.status == "Success":
				self.reload()
				self.is_proxysql_setup = True
				self.save()
				if self.provider == "DigitalOcean":
					# To adjust docker permissions
					self.reboot()
		except Exception:
			log_error("ProxySQL Setup Exception", server=self.as_dict())

	@frappe.whitelist()
	def update_proxysql(self):
		frappe.enqueue_doc(self.doctype, self.name, "_update_proxysql", queue="long", timeout=1200)

	def _update_proxysql(self):
		try:
			ansible = Ansible(
				playbook="update_proxysql.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={"proxysql_version": PROXYSQL_VERSION},
			)
			ansible.run()
		except Exception:
			log_error("ProxySQL Update Exception", server=self.as_dict())

	@frappe.whitelist()
	def setup_replication(self):
		self.status = "Installing"
		self.save()
		frappe.enqueue_doc(self.doctype, self.name, "_setup_replication", queue="long", timeout=1200)

	def _setup_replication(self):
		self._setup_secondary()
		if self.status == "Active":
			primary = frappe.get_doc("Proxy Server", self.primary)
			primary._setup_primary(self.name)
			if primary.status == "Active":
				self.is_replication_setup = True
				self.save()

	def _setup_primary(self, secondary):
		secondary_private_ip = frappe.db.get_value("Proxy Server", secondary, "private_ip")
		try:
			ansible = Ansible(
				playbook="primary_proxy.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={"secondary_private_ip": secondary_private_ip},
			)
			play = ansible.run()
			self.reload()
			if play.status == "Success":
				self.status = "Active"
			else:
				self.status = "Broken"
		except Exception:
			self.status = "Broken"
			log_error("Primary Proxy Server Setup Exception", server=self.as_dict())
		self.save()

	def _setup_secondary(self):
		try:
			ansible = Ansible(
				playbook="secondary_proxy.yml",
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
			log_error("Secondary Proxy Server Setup Exception", server=self.as_dict())
		self.save()

	@frappe.whitelist()
	def trigger_failover(self):
		# TODO: should also be automatic based on monitoring/some kind of health check mechanism
		if self.is_primary:
			return None

		failover = frappe.get_doc(
			{
				"doctype": "Proxy Failover",
				"primary": self.primary,
				"secondary": self.name,
			}
		).insert()

		return f"Failover Reference: {frappe.get_desk_link(failover.doctype, failover.name)}"

	@frappe.whitelist()
	def setup_proxysql_monitor(self):
		frappe.enqueue_doc(self.doctype, self.name, "_setup_proxysql_monitor", queue="long", timeout=1200)

	def _setup_proxysql_monitor(self):
		try:
			ansible = Ansible(
				playbook="proxysql_monitor.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables=self.get_proxysql_monitor_variables(),
			)
			ansible.run()
		except Exception:
			log_error("ProxySQL Monitor Setup Exception", server=self.as_dict())

	def get_proxysql_monitor_variables(self) -> dict:
		"""ProxySQL health checks and the exporter both log in to MariaDB as the monitor user."""
		variables = {
			"proxysql_admin_password": self.get_password("proxysql_admin_password"),
			"mariadb_monitor_password": frappe.get_doc("Cluster", self.cluster).get_password(
				"mariadb_monitor_password"
			),
		}
		# Without these, proxysql.yml skips the exporter and proxysql_monitor.yml fails
		if database_server := self.get_monitored_database_server():
			variables["database_server_private_ip"] = database_server.private_ip
			variables["database_server_port"] = database_server.db_port or 3306
		return variables

	def get_monitored_database_server(self) -> frappe._dict | None:
		"""The exporter connects straight to the first active database server of the cluster."""
		database_servers = frappe.get_all(
			"Database Server",
			filters={"status": "Active", "cluster": self.cluster},
			fields=["private_ip", "db_port"],
			order_by="server_id asc",
			limit=1,
		)
		return database_servers[0] if database_servers else None

	@frappe.whitelist()
	def setup_wireguard(self):
		if not self.private_ip_interface_id:
			play = frappe.get_last_doc("Ansible Play", {"play": "Ping Server", "server": self.name})
			task = frappe.get_doc("Ansible Task", {"play": play.name, "task": "Gather Facts"})
			import json

			task_res = json.loads(task.result)["ansible_facts"]
			for i in task_res["interfaces"]:
				if task_res[i]["ipv4"]["address"] == self.private_ip:
					self.private_ip_interface_id = task_res[i]["device"]
			self.save()
		frappe.enqueue_doc(self.doctype, self.name, "_setup_wireguard", queue="long", timeout=1200)

	def _setup_wireguard(self):
		try:
			ansible = Ansible(
				playbook="wireguard.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={
					"server": self.name,
					"wireguard_port": self.wireguard_port,
					"wireguard_network": self.wireguard_network_ip
					+ "/"
					+ self.wireguard_network.split("/")[1],
					"external_interface_id": self.private_ip_interface_id,
					"wireguard_private_key": False,
					"wireguard_public_key": False,
					"peers": "",
					"reload_wireguard": bool(self.is_wireguard_setup),
				},
			)
			play = ansible.run()
			if play.status == "Success":
				self.reload()
				self.is_wireguard_setup = True
				if not self.wireguard_private_key and not self.wireguard_public_key:
					self.wireguard_private_key = frappe.get_doc(
						"Ansible Task", {"play": play.name, "task": "Generate Wireguard Private Key"}
					).output
					self.wireguard_public_key = frappe.get_doc(
						"Ansible Task", {"play": play.name, "task": "Generate Wireguard Public Key"}
					).output
				self.save()
		except Exception:
			log_error("Wireguard Setup Exception", server=self.as_dict())

	@frappe.whitelist()
	def reload_wireguard(self):
		frappe.enqueue_doc("Proxy Server", self.name, "_reload_wireguard", queue="default", timeout=1200)

	def _reload_wireguard(self):
		import json

		peers = frappe.get_list(
			"Wireguard Peer",
			filters={"upstream_proxy": self.name, "status": "Active"},
			fields=["peer_name as name", "public_key", "ip as peer_ip", "allowed_ips"],
			order_by="creation asc",
		)
		try:
			ansible = Ansible(
				playbook="reload_wireguard.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={
					"server": self.name,
					"wireguard_port": self.wireguard_port,
					"wireguard_network": self.wireguard_network_ip
					+ "/"
					+ self.wireguard_network.split("/")[1],
					"external_interface_id": self.private_ip_interface_id,
					"wireguard_private_key": self.get_password("wireguard_private_key"),
					"wireguard_public_key": self.get_password("wireguard_public_key"),
					"peers": json.dumps(peers),
				},
			)
			ansible.run()
		except Exception:
			log_error("Wireguard Setup Exception", server=self.as_dict())

	@frappe.whitelist()
	def pre_failover_tasks(self):
		from press.press.doctype.proxy_failover.proxy_failover import reduce_ttl_of_sites

		primary = frappe.db.get_value("Proxy Server", self.primary, ["cluster", "is_static_ip"], as_dict=True)
		if self.cluster != primary.cluster:
			frappe.throw(
				"Failover can only be initiated between proxy servers in the same cluster. Please choose a target proxy server in the same cluster."
			)

		if (not primary.is_static_ip and not self.is_static_ip) or (
			primary.is_static_ip and self.is_static_ip
		):
			frappe.throw(
				"Failover needs one of the proxy servers to have a static IP. Please assign a static IP to a proxy server first."
			)

		frappe.get_doc(
			{
				"doctype": "Dashboard Banner",
				"enabled": 1,
				"type": "Warning",
				"message": f"There is currently an issue with the proxy server in {self.cluster} region. You may experience some interruptions while accessing your sites in that region. Our team is working to resolve this as quickly as possible.",
				"is_scheduled": 1,
				"scheduled_start_time": frappe.utils.now(),
				"scheduled_end_time": frappe.utils.add_to_date(frappe.utils.now(), hours=6),
				"is_global": 1,
			}
		).insert()

		frappe.enqueue(
			reduce_ttl_of_sites,
			primary_proxy_name=self.primary,
			secondary_proxy_name=self.name,
			queue="long",
			timeout=3600,
			enqueue_after_commit=True,
			at_front=True,
		)

		return "Added a dashboard banner and queued reduction of dns record ttl on sites"

	@frappe.whitelist()
	@safe_for_readers
	def get_memory_limits(self):
		if self.mem_limits:
			return json.loads(self.mem_limits)
		return None

	@frappe.whitelist()
	def setup_user_ssh_certificate(self):
		frappe.enqueue_doc(self.doctype, self.name, "_setup_user_ssh_certificate", queue="long", timeout=1200)

	def _setup_user_ssh_certificate(self):
		try:
			ansible = Ansible(
				playbook="user_ssh_certificate.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={
					"server": self.name,
				},
			)
			ansible.run()
		except Exception:
			log_error("User SSH Certificate Setup Exception", doc=self)

	@frappe.whitelist()
	def set_memory_limits(self, limits: list):
		already_seen_processes = set()
		for limit in limits:
			if limit["process"] in already_seen_processes:
				frappe.throw(f"Duplicate process {limit['process']} found in memory limits")

			if int(limit["memory_high"]) > int(limit["memory_max"]):
				frappe.throw(f"MemoryHigh cannot be more than MemoryMax for process {limit['process']}")

			for key in list(limit.keys()):
				if key not in ("process", "memory_high", "memory_max"):
					del limit[key]

			already_seen_processes.add(limit["process"])

		self.mem_limits = json.dumps(limits, indent=1)
		self.save()

		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"_set_memory_limits",
			enqueue_after_commit=True,
		)

		return "Queued memory limit update"

	def _set_memory_limits(self):
		Ansible(
			playbook="set_proxy_memory_limits.yml",
			server=self,
			user=self._ssh_user(),
			port=self._ssh_port(),
			variables={
				"memory_limits": json.loads(self.mem_limits),
			},
		).run()


def process_update_nginx_job_update(job):
	proxy_server = frappe.get_doc("Proxy Server", job.server)
	if job.status == "Success":
		proxy_server.status = "Active"
	elif job.status in ["Failure", "Undelivered", "Delivery Failure"]:
		proxy_server.status = "Broken"
	elif job.status in ["Pending", "Running"]:
		proxy_server.status = "Installing"
	proxy_server.save()
