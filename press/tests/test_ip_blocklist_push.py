from subprocess import CompletedProcess, TimeoutExpired
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.database_server.test_database_server import create_test_database_server
from press.press.doctype.proxy_server.test_proxy_server import create_test_proxy_server
from press.press.doctype.server.test_server import create_test_server
from press.security import ip_blocklist, ip_blocklist_push


@patch("frappe.db.commit", new=Mock())
class TestIPBlocklistPush(FrappeTestCase):
	def setUp(self):
		for doctype in (
			*ip_blocklist_push.EDGE_SERVERS,
			*ip_blocklist_push.APP_SERVERS,
			*ip_blocklist_push.OTHER_SERVERS,
		):
			frappe.db.set_value(doctype, {"status": "Active"}, "status", "Archived")
		self.proxy = create_test_proxy_server().name
		self.database = create_test_database_server().name
		self.server = create_test_server(self.proxy, self.database).name
		frappe.db.set_value("Server", self.server, "ip", None)
		frappe.db.set_value("Database Server", self.database, "ip", "198.51.100.8")
		frappe.db.delete("Network Blocklist")
		self.create_list("1.10.16.0/20")

		self.errors = {}
		self.updated = []
		patcher = patch("press.security.ip_blocklist_push.subprocess.run", side_effect=self.run_ssh)
		self.ssh = patcher.start()
		self.addCleanup(patcher.stop)

	def tearDown(self):
		frappe.db.rollback()
		ip_blocklist.get.clear_cache()

	def create_list(self, networks):
		"""Without the controller, which needs the DNS of the Press host."""
		name = str(1798000000 + frappe.db.count("Network Blocklist"))
		frappe.get_doc(doctype="Network Blocklist", name=name, networks=networks).db_insert()
		return name

	def run_ssh(self, command, stderr, **kwargs):
		if command[-1] != ip_blocklist_push.UPDATE:
			return CompletedProcess(command, 0)
		server = command[-2].removeprefix("root@")
		self.updated.append(server)
		error = self.errors.get(server)
		if isinstance(error, Exception):
			raise error
		stderr.write(error or "")
		return CompletedProcess(command, 255 if error else 0)

	def result(self, name=None):
		return frappe.db.get_value(
			"Network Blocklist", name or ip_blocklist.last("name"), ["updated_servers", "failed_servers"]
		)

	def test_targets_are_proxies_then_public_servers_then_private_servers_through_their_proxy(self):
		targets = ip_blocklist_push.get_targets()

		self.assertEqual([target.name for target in targets], [self.proxy, self.database, self.server])
		self.assertEqual([target.bastion for target in targets], [None, None, self.proxy])

	def test_push_updates_each_server_once_and_saves_the_number_of_servers(self):
		ip_blocklist_push.push()

		self.assertCountEqual(self.updated, [self.proxy, self.database, self.server])
		self.assertEqual(self.result(), (3, ""))

	def test_private_servers_use_the_shared_connection_of_their_proxy_which_closes_after_the_push(self):
		ip_blocklist_push.push()

		commands = [" ".join(call.args[0]) for call in self.ssh.call_args_list]
		(update,) = [command for command in commands if f"root@{self.server}" in command]
		self.assertRegex(
			update, rf"ProxyCommand=ssh .*ControlPath=\S+/{self.proxy} -W %h:%p root@{self.proxy}"
		)
		self.assertIn("-MNf", commands[0])
		self.assertIn("-O exit", commands[-1])

	def test_failed_servers_get_a_second_try_and_then_the_document_shows_the_reason(self):
		self.errors = {
			self.proxy: "Warning: banner\nHost key verification failed.\n",
			self.database: TimeoutExpired("ssh", 45),
		}

		ip_blocklist_push.push()

		self.assertEqual(self.updated.count(self.proxy), 2)
		self.assertEqual(self.updated.count(self.server), 1)
		updated, failed = self.result()
		self.assertEqual(updated, 1)
		self.assertCountEqual(
			failed.splitlines(), [f"{self.proxy}: Host key verification failed.", f"{self.database}: Timeout"]
		)

	def test_push_stops_at_the_time_limit(self):
		with patch.object(ip_blocklist_push, "TIME_LIMIT", -1):
			ip_blocklist_push.push()

		self.assertEqual(self.updated, [])
		self.assertIn(f"{self.server}: No time left", self.result()[1])

	def test_push_clears_the_cached_list_before_servers_fetch_it(self):
		ip_blocklist.get()
		self.create_list("2.57.122.0/24")

		ip_blocklist_push.push()

		self.assertEqual(ip_blocklist.get(), ["2.57.122.0/24"])

	def test_connections_to_the_bastions_close_when_the_push_fails(self):
		with (
			patch.object(ip_blocklist_push.BlocklistPush, "update_all", side_effect=ValueError("Broken")),
			self.assertRaisesRegex(ValueError, "Broken"),
		):
			ip_blocklist_push.push()

		self.assertIn("-O exit", " ".join(self.ssh.call_args.args[0]))

	def test_list_with_the_same_networks_that_is_made_during_a_push_is_not_pushed_again(self):
		self.push_and_create_list_during_it("1.10.16.0/20")

		self.assertEqual(self.updated.count(self.server), 1)

	def test_list_that_is_made_during_a_push_is_pushed_too(self):
		first = self.push_and_create_list_during_it("2.57.122.0/24")

		self.assertEqual(self.updated.count(self.server), 2)
		self.assertNotEqual(ip_blocklist.last("name"), first)
		self.assertEqual(self.result(first), (3, ""))
		self.assertEqual(self.result(), (3, ""))

	def push_and_create_list_during_it(self, networks):
		first = ip_blocklist.last("name")
		save = ip_blocklist_push.BlocklistPush.save

		def save_and_create_list(push, errors):
			save(push, errors)
			if push.blocklist == first:
				self.create_list(networks)

		with patch.object(ip_blocklist_push.BlocklistPush, "save", save_and_create_list):
			ip_blocklist_push.push()
		return first
