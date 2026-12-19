from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.patches.v0_8_0.allow_dns_to_metadata_address_on_oci_servers import execute
from press.press.doctype.server.server import BaseServer
from press.press.doctype.server.test_server import create_test_server
from press.utils.test import foreground_enqueue_doc


@patch.object(BaseServer, "after_insert", new=Mock())
@patch("press.press.doctype.server.server.frappe.enqueue_doc", new=foreground_enqueue_doc)
@patch("press.press.doctype.server.server.Ansible")
class TestAllowDnsToMetadataAddressOnOciServers(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def servers_with_iptables_play(self, Ansible) -> list[str]:
		return [
			call.kwargs["server"].name
			for call in Ansible.call_args_list
			if call.kwargs["playbook"] == "iptables.yml"
		]

	def test_runs_iptables_play_on_active_oci_server(self, Ansible):
		server = create_test_server(provider="OCI")

		execute()

		self.assertIn(server.name, self.servers_with_iptables_play(Ansible))

	def test_skips_active_server_on_another_provider(self, Ansible):
		server = create_test_server(provider="AWS EC2")

		execute()

		self.assertNotIn(server.name, self.servers_with_iptables_play(Ansible))

	def test_skips_archived_oci_server(self, Ansible):
		server = create_test_server(provider="OCI")
		frappe.db.set_value("Server", server.name, "status", "Archived")

		execute()

		self.assertNotIn(server.name, self.servers_with_iptables_play(Ansible))
