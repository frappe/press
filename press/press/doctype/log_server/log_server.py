# Copyright (c) 2021, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

import frappe

from press.press.doctype.server.server import BaseServer
from press.runner import Ansible
from press.security import fail2ban
from press.utils import log_error


class LogServer(BaseServer):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		agent_password: DF.Password | None
		cluster: DF.Link | None
		domain: DF.Link | None
		frappe_public_key: DF.Code | None
		frappe_user_password: DF.Password | None
		hostname: DF.Data
		ip: DF.Data | None
		is_server_setup: DF.Check
		is_wazuh_agent_installed: DF.Check
		kibana_password: DF.Password | None
		monitoring_password: DF.Password | None
		plan: DF.Link | None
		private_ip: DF.Data
		private_mac_address: DF.Data | None
		private_vlan_id: DF.Data | None
		provider: DF.Literal[
			"Generic", "Scaleway", "AWS EC2", "OCI", "Hetzner", "Vodacom", "DigitalOcean", "Frappe Compute"
		]
		root_public_key: DF.Code | None
		ssh_port: DF.Int
		ssh_user: DF.Data | None
		status: DF.Literal["Pending", "Installing", "Active", "Broken", "Archived"]
		tls_certificate_renewal_failed: DF.Check
		virtual_machine: DF.Link | None
		wazuh_agent_status: DF.Data | None
		wazuh_install_last_attempt: DF.Datetime | None
	# end: auto-generated types

	def validate(self):
		self.validate_agent_password()
		self.validate_monitoring_password()
		self.validate_kibana_password()

	def validate_monitoring_password(self):
		if not self.monitoring_password:
			self.monitoring_password = frappe.generate_hash()

	def validate_kibana_password(self):
		if not self.kibana_password:
			self.kibana_password = frappe.generate_hash()

	def _setup_server(self):
		agent_password = self.get_password("agent_password")
		agent_repository_url = self.get_agent_repository_url()
		kibana_password = self.get_password("kibana_password")
		monitoring_password = self.get_password("monitoring_password")
		certificate_name = frappe.db.get_value(
			"TLS Certificate", {"wildcard": True, "domain": self.domain}, "name"
		)
		certificate = frappe.get_doc("TLS Certificate", certificate_name)
		try:
			ansible = Ansible(
				playbook="log.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
				variables={
					"fail2ban_ignore_ips": fail2ban.ignore_ips(),
					"server": self.name,
					"workers": 1,
					"domain": self.domain,
					"log_server": self.name,
					"agent_password": agent_password,
					"agent_repository_url": agent_repository_url,
					"kibana_password": kibana_password,
					"monitoring_password": monitoring_password,
					"private_ip": self.private_ip,
					"certificate_private_key": certificate.get_private_key(),
					"certificate_full_chain": certificate.full_chain,
					"certificate_intermediate_chain": certificate.intermediate_chain,
				},
			)
			play = ansible.run()
			self.reload()
			if play.status == "Success":
				self.status = "Active"
				self.is_server_setup = True
			else:
				self.status = "Broken"
		except Exception:
			self.status = "Broken"
			log_error("Log Server Setup Exception", server=self.as_dict())
		self.save()

	@frappe.whitelist()
	def show_kibana_password(self):
		frappe.only_for("System Manager")
		return self.get_password("kibana_password")

	@frappe.whitelist()
	def install_elasticsearch_exporter(self):
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"_install_elasticsearch_exporter",
			queue="long",
			timeout=1200,
		)

	def _install_elasticsearch_exporter(self):
		try:
			ansible = Ansible(
				playbook="elasticsearch_exporter.yml",
				server=self,
				user=self._ssh_user(),
				port=self._ssh_port(),
			)
			ansible.run()
		except Exception:
			log_error("Elasticsearch Exporter Install Exception", server=self.as_dict())
