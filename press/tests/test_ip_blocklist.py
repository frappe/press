import json
import runpy
from pathlib import Path
from subprocess import CalledProcessError, CompletedProcess
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe
import requests
import responses
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, now_datetime

from press.auth import validate_path
from press.press.doctype.network_blocklist.network_blocklist import NetworkBlocklist
from press.press.doctype.press_settings.test_press_settings import create_test_press_settings
from press.press.doctype.proxy_server.test_proxy_server import create_test_proxy_server
from press.security import cloudflare, ip_blocklist
from press.tests.test_staff_role_scopes import create_staff_user
from press.utils.test import foreground_enqueue, foreground_enqueue_doc


def load_server_script():
	role = Path(frappe.get_app_path("press")) / "playbooks" / "roles" / "ip_blocklist"
	return SimpleNamespace(**runpy.run_path(str(role / "files" / "ip-blocklist")))


def spamhaus_response(*networks, records=None):
	lines = [{"cidr": network, "sblid": "SBL1"} for network in networks]
	lines.append({"type": "metadata", "records": len(networks) if records is None else records})
	return "\n".join(json.dumps(line) for line in lines)


class TestIPBlocklist(FrappeTestCase):
	def setUp(self):
		self.settings = create_test_press_settings()
		self.settings.production_server_ip = "192.0.2.1"
		self.settings.save()
		frappe.db.delete("Network Blocklist")
		self.clear_cache()
		frappe.db.delete("Network Blocklist Exception")
		clock = patch(
			"press.press.doctype.network_blocklist.network_blocklist.time",
			Mock(time=Mock(return_value=1798000000)),
		)
		clock.start()
		self.addCleanup(clock.stop)
		# The site name of a test site does not always resolve
		patcher = patch.object(ip_blocklist, "press_host_ips", return_value={"192.0.2.2"})
		self.press_host_ips = patcher.start()
		self.addCleanup(patcher.stop)

	def tearDown(self):
		frappe.db.rollback()
		self.clear_cache()

	def clear_cache(self):
		ip_blocklist.get.clear_cache()

	def refresh(self, *networks, artex="192.168.0.1:8787"):
		"""The default ARTEX address is private, so the list leaves it out."""
		v4_url, v6_url = ip_blocklist.SPAMHAUS_URLS
		with responses.RequestsMock() as spamhaus:
			spamhaus.get(v4_url, body=spamhaus_response(*networks))
			spamhaus.get(v6_url, body=spamhaus_response("2a06:e480::/29"))
			spamhaus.get(ip_blocklist.ARTEX_URL, body=f"# Last updated: 2026-12-23 10:00:01\n{artex}\n")
			ip_blocklist.refresh()
		ip_blocklist.get.clear_cache()

	def test_list_has_spamhaus_networks_and_blocked_ips_of_press_settings(self):
		self.settings.blocked_ips = "198.51.100.7"
		self.settings.save()
		self.refresh("1.10.16.0/20")

		self.assertEqual(ip_blocklist.get(), ["1.10.16.0/20", "198.51.100.7/32", "2a06:e480::/29"])

	def test_list_has_each_artex_ip_once_without_its_ports_also_after_a_rebuild(self):
		self.refresh("1.10.16.0/20", artex="8.134.154.188:80\n8.134.154.188:443\n1.10.16.9:8787")

		networks = ["1.10.16.0/20", "8.134.154.188/32", "2a06:e480::/29"]
		self.assertEqual(ip_blocklist.get(), networks)
		self.assertEqual(ip_blocklist.last("artex_networks").split(), ["8.134.154.188/32", "1.10.16.9/32"])

		ip_blocklist.rebuild()
		self.assertEqual(self.get_new_list(), networks)

	def test_rebuild_works_with_a_list_from_before_the_artex_download(self):
		self.refresh("1.10.16.0/20")
		frappe.db.set_value("Network Blocklist", ip_blocklist.last("name"), "artex_networks", None)

		ip_blocklist.rebuild()

		self.assertEqual(self.get_new_list(), ["1.10.16.0/20", "2a06:e480::/29"])

	def test_failed_empty_or_invalid_artex_download_keeps_the_last_list(self):
		self.refresh("1.10.16.0/20", artex="8.134.154.188:80")

		for artex, error, message in (
			("", frappe.ValidationError, "is empty"),
			("<html>Not found</html>", ValueError, "does not appear to be"),
			("1.2.3.4 }; flush ruleset:80", ValueError, "does not appear to be"),
			("1.2.0.0/16:80", ValueError, "does not appear to be"),
		):
			with self.subTest(artex=artex), responses.RequestsMock() as threatbook:
				threatbook.get(ip_blocklist.ARTEX_URL, body=f"# Last updated\n{artex}\n")
				self.assertRaisesRegex(error, message, ip_blocklist.refresh)
		with responses.RequestsMock() as threatbook:
			threatbook.get(ip_blocklist.ARTEX_URL, status=503)
			self.assertRaises(requests.HTTPError, ip_blocklist.refresh)

		self.assertEqual(self.get_new_list(), ["1.10.16.0/20", "8.134.154.188/32", "2a06:e480::/29"])

	def refresh_with_proxies(self, *proxy_lists, spamhaus="1.10.16.0/20"):
		"""The lists are in the order of PROXY_URLS. The lists after them have a private address, which Press leaves out."""
		with responses.RequestsMock(assert_all_requests_are_fired=False) as api:
			for index, url in enumerate(ip_blocklist.PROXY_URLS):
				api.get(url, body=proxy_lists[index] if index < len(proxy_lists) else "192.168.0.1")
			api.get(ip_blocklist.ARTEX_URL, body="192.168.0.1:8787")
			v4_url, v6_url = ip_blocklist.SPAMHAUS_URLS
			api.get(v4_url, body=spamhaus_response(spamhaus))
			api.get(v6_url, body=spamhaus_response("2a06:e480::/29"))
			ip_blocklist.refresh()

	def block_public_proxies(self, block=1):
		self.settings.reload()
		self.settings.block_public_proxies = block
		self.settings.save()

	def test_servers_get_the_proxies_and_cloudflare_does_not(self):
		self.settings.blocked_ips = "198.51.100.7"
		self.settings.blocked_proxy_ips = "198.51.100.9"
		self.settings.save()
		self.block_public_proxies()

		self.refresh_with_proxies(
			"8.8.1.1\n",
			"socks5://8.8.2.2:1080\nhttp://8.8.2.2:80\n",
			"8.8.3.3:3128\n",
			"# A comment\n#\n8.8.4.4\n8.8.5.4/31\n",
		)

		spamhaus, blocked_ip, spamhaus_ipv6 = "1.10.16.0/20", "198.51.100.7/32", "2a06:e480::/29"
		proxies = ["8.8.1.1/32", "8.8.2.2/32", "8.8.3.3/32", "8.8.4.4/32", "8.8.5.4/31"]
		self.assertEqual(
			self.get_new_list(), [spamhaus, *proxies, blocked_ip, "198.51.100.9/32", spamhaus_ipv6]
		)
		self.assertEqual(ip_blocklist.cloudflare_networks(), [spamhaus, blocked_ip, spamhaus_ipv6])

	def test_proxies_leave_the_list_without_a_download_when_the_setting_is_off(self):
		self.block_public_proxies()
		self.refresh_with_proxies("8.8.1.1")
		self.assertIn("8.8.1.1/32", self.get_new_list())

		with responses.RequestsMock():
			self.block_public_proxies(0)
		self.assertEqual(self.get_new_list(), ["1.10.16.0/20", "2a06:e480::/29"])

		self.refresh("1.10.16.0/20")  # Fails if it downloads a proxy list
		self.assertEqual(self.get_new_list(), ["1.10.16.0/20", "2a06:e480::/29"])

	def test_list_leaves_out_downloaded_proxies_on_cloudflare_addresses(self):
		self.block_public_proxies()

		self.refresh_with_proxies("104.16.1.1\n104.28.1.1\n8.8.1.1")

		self.assertEqual(self.get_new_list(), ["1.10.16.0/20", "8.8.1.1/32", "2a06:e480::/29"])

	def test_invalid_and_wide_lines_of_a_proxy_list_are_skipped(self):
		self.block_public_proxies()

		self.refresh_with_proxies("999.8.1.1\n8.8.0.0/16\n1.2.3.4 }; flush ruleset:80\n8.8.1.1")

		self.assertEqual(self.get_new_list(), ["1.10.16.0/20", "8.8.1.1/32", "2a06:e480::/29"])

	def test_proxy_list_without_ip_addresses_keeps_the_last_list(self):
		self.block_public_proxies()
		self.refresh_with_proxies("8.8.1.1")

		for proxies in ("# Only a comment", "<html>Not found</html>"):
			with self.subTest(proxies=proxies):
				self.assertRaisesRegex(
					frappe.ValidationError,
					"has no IP addresses",
					self.refresh_with_proxies,
					proxies,
					spamhaus="2.57.122.0/24",
				)

		self.assertEqual(self.get_new_list(), ["1.10.16.0/20", "8.8.1.1/32", "2a06:e480::/29"])

	def test_list_leaves_out_networks_that_include_a_proxy_or_the_press_host_or_a_private_network(self):
		create_test_proxy_server().db_set("ip", "1.10.16.9")
		self.settings.db_set("production_server_ip", "1.19.0.5")
		self.refresh("1.10.16.0/20", "1.19.0.0/16", "192.168.4.0/24", "2.57.122.0/24")

		self.assertEqual(ip_blocklist.get(), ["2.57.122.0/24", "2a06:e480::/29"])

	def test_list_leaves_out_networks_that_include_an_ip_of_the_press_host_name(self):
		self.press_host_ips.return_value = {"1.10.16.9", "2a06:e480::1"}
		self.refresh("1.10.16.0/20", "2.57.122.0/24")

		self.assertEqual(ip_blocklist.get(), ["2.57.122.0/24"])

	def test_list_leaves_out_networks_that_are_too_wide(self):
		self.refresh("52.0.0.0/8", "2.57.122.0/24")

		self.assertEqual(ip_blocklist.get(), ["2.57.122.0/24", "2a06:e480::/29"])

	def test_list_merges_networks_that_overlap(self):
		self.settings.blocked_ips = "1.10.16.7"
		self.settings.save()
		self.refresh("1.10.16.0/20")

		self.assertEqual(ip_blocklist.get(), ["1.10.16.0/20", "2a06:e480::/29"])

	@patch("press.auth.log", new=Mock())
	def test_auth_hook_lets_servers_call_the_endpoint_without_a_login(self):
		with self.set_user("Guest"):
			validate_path("/api/method/press.security.ip_blocklist.get")
			self.assertRaises(
				frappe.AuthenticationError, validate_path, "/api/method/press.security.ip_blocklist.refresh"
			)

	def test_endpoint_does_not_call_spamhaus_and_fails_when_there_is_no_list(self):
		with responses.RequestsMock(), self.assertRaises(frappe.ValidationError) as context:
			ip_blocklist.get()

		self.assertIn("The IP blocklist is not ready", str(context.exception))

	def test_list_is_not_made_when_press_settings_has_no_production_server_ip(self):
		self.settings.db_set("production_server_ip", "")

		self.assertRaisesRegex(
			frappe.ValidationError, "Set Production Server IPs", self.refresh, "1.10.16.0/20"
		)

	def test_each_refresh_makes_a_document_with_the_list_that_servers_get(self):
		self.refresh("1.10.16.0/20", "10.0.0.0/24")
		self.refresh("2.57.122.0/24", "10.0.0.0/24")

		current, _ = frappe.get_all("Network Blocklist", ["*"], order_by="creation desc")
		self.assertEqual(current.name, "1798000001")
		self.assertEqual(current.networks.split(), ip_blocklist.get())
		self.assertEqual(current.networks.split(), ["2.57.122.0/24", "2a06:e480::/29"])
		self.assertEqual(current.total, 2)
		self.assertIn("10.0.0.0/24", current.spamhaus_networks)

	def test_change_of_blocked_ips_makes_a_new_list_without_a_download(self):
		self.refresh("1.10.16.0/20")

		with responses.RequestsMock():
			self.settings.reload()
			self.settings.blocked_ips = "198.51.100.7"
			self.settings.save()
			ip_blocklist.get.clear_cache()
			self.assertIn("198.51.100.7/32", ip_blocklist.get())

			self.settings.blocked_ips = ""
			self.settings.save()
			ip_blocklist.get.clear_cache()
			self.assertEqual(ip_blocklist.get(), ["1.10.16.0/20", "2a06:e480::/29"])

	def except_network(self, network):
		return frappe.get_doc(
			doctype="Network Blocklist Exception", network=network, reason="False positive"
		).insert()

	def get_new_list(self):
		ip_blocklist.get.clear_cache()
		return ip_blocklist.get()

	def test_exception_unblocks_only_its_part_of_a_blocked_network_until_someone_deletes_it(self):
		self.refresh("1.10.16.0/22")

		with responses.RequestsMock():
			exception = self.except_network("1.10.17.9/24")
			self.assertEqual(exception.network, "1.10.17.0/24")
			self.assertEqual(self.get_new_list(), ["1.10.16.0/24", "1.10.18.0/23", "2a06:e480::/29"])

			exception.network = "1.10.18.0/23"
			exception.save()
			self.assertEqual(self.get_new_list(), ["1.10.16.0/23", "2a06:e480::/29"])

			exception.delete()
			self.assertEqual(self.get_new_list(), ["1.10.16.0/22", "2a06:e480::/29"])

	def test_security_sre_and_l2_support_change_exceptions_and_l1_support_only_reads(self):
		self.refresh("1.10.16.0/22")

		for profile in (
			"Press Security Engineer",
			"Press Site Reliability Engineer",
			"Press Support Engineer",
		):
			with self.subTest(profile=profile), self.set_user(create_staff_user(profile)):
				self.assertTrue(frappe.has_permission("Network Blocklist", "read"))
				self.assertFalse(frappe.has_permission("Network Blocklist", "write"))
				exception = self.except_network("1.10.16.0/23")
				self.assertEqual(self.get_new_list(), ["1.10.18.0/23", "2a06:e480::/29"])
				exception.reason = "Used by a customer"
				exception.save()
				exception.delete()
				self.assertEqual(self.get_new_list(), ["1.10.16.0/22", "2a06:e480::/29"])

		with self.set_user(create_staff_user("Press Support L1")):
			self.assertTrue(frappe.has_permission("Network Blocklist", "read"))
			self.assertTrue(frappe.has_permission("Network Blocklist Exception", "read"))
			self.assertRaises(frappe.PermissionError, self.except_network, "1.10.16.0/23")

	def test_exception_applies_to_blocked_ips_to_smaller_networks_and_to_later_downloads(self):
		self.settings.blocked_ips = "198.51.100.7"
		self.settings.save()
		self.except_network("198.51.100.0/24")
		self.except_network("2a06:e480::/29")

		self.refresh("1.10.16.0/20")

		self.assertEqual(ip_blocklist.get(), ["1.10.16.0/20"])

	def test_exception_rejects_a_value_that_is_invalid_or_too_wide_or_that_exists(self):
		self.except_network("203.0.113.7")

		for network, message in (
			("frappe.cloud", "frappe.cloud is not an IP address or network"),
			("203.0.113.7 203.0.113.8", "is not an IP address or network"),
			("0.0.0.0/0", "0.0.0.0/0 is too wide"),
		):
			self.assertRaisesRegex(frappe.ValidationError, message, self.except_network, network)
		self.assertRaises(frappe.UniqueValidationError, self.except_network, "203.0.113.7/32")

	def test_log_settings_deletes_lists_after_30_days_and_keeps_newer_lists(self):
		self.refresh("1.10.16.0/20")
		self.refresh("2.57.122.0/24")
		old, new = frappe.get_all("Network Blocklist", order_by="name", pluck="name")
		frappe.db.set_value("Network Blocklist", old, "creation", add_days(now_datetime(), -31))
		frappe.db.set_value("Network Blocklist", new, "creation", add_days(now_datetime(), -29))

		NetworkBlocklist.clear_old_logs()

		self.assertEqual(frappe.get_all("Network Blocklist", pluck="name"), [new])
		self.assertEqual(frappe.get_hooks("default_log_clearing_doctypes")["Network Blocklist"], [30])

	def test_press_settings_saves_when_a_new_proxy_is_inside_an_old_blocked_network(self):
		self.settings.blocked_ips = "198.51.100.0/24"
		self.settings.save()
		create_test_proxy_server().db_set("ip", "198.51.100.7")

		self.settings.reload()
		self.settings.save()

		self.refresh("1.10.16.0/20")
		self.assertNotIn("198.51.100.0/24", ip_blocklist.get())

	def test_failed_incomplete_or_invalid_spamhaus_download_keeps_the_last_list(self):
		self.refresh("1.10.16.0/20")
		url = ip_blocklist.SPAMHAUS_URLS[0]
		artex = patch.object(ip_blocklist, "fetch_artex", return_value=[])
		artex.start()
		self.addCleanup(artex.stop)

		with responses.RequestsMock() as spamhaus:
			spamhaus.get(url, status=503)
			self.assertRaises(requests.HTTPError, ip_blocklist.refresh)
		with responses.RequestsMock() as spamhaus:
			spamhaus.get(url, body=spamhaus_response("2.57.122.0/24", records=1700))
			self.assertRaisesRegex(frappe.ValidationError, "is incomplete", ip_blocklist.refresh)
		with responses.RequestsMock() as spamhaus:
			spamhaus.get(url, body=spamhaus_response("1.2.3.4 }; flush ruleset"))
			self.assertRaisesRegex(ValueError, "does not appear to be", ip_blocklist.refresh)

		self.assertIn("1.10.16.0/20", ip_blocklist.get())

	def test_press_settings_rejects_blocked_ips_that_are_invalid_or_protected(self):
		for value, message in (
			("frappe.cloud", "frappe.cloud in Blocked IPs is not an IP address"),
			("0.0.0.0/0", "0.0.0.0/0 in Blocked IPs is too wide"),
			("10.1.2.3", "10.1.2.3/32 in Blocked IPs is too wide, or includes a private network"),
		):
			self.settings.reload()
			self.settings.blocked_ips = value
			with self.assertRaises(frappe.ValidationError) as context:
				self.settings.save()
			self.assertIn(message, str(context.exception))

	def test_press_settings_rejects_a_private_network_in_the_blocked_proxy_ips(self):
		self.settings.blocked_proxy_ips = "10.1.2.3"

		self.assertRaisesRegex(
			frappe.ValidationError, "10.1.2.3/32 in Blocked Proxy IPs is too wide", self.settings.save
		)

	def use_cloudflare_list(self):
		self.settings.cloudflare_account_id = "account"
		self.settings.cloudflare_ip_list_id = "list"
		self.settings.cloudflare_api_token = "token"
		self.settings.save()
		return f"{cloudflare.API_URL}/accounts/account/rules/lists/list/items"

	@patch("frappe.enqueue", new=foreground_enqueue)
	def test_each_new_list_replaces_the_items_of_the_cloudflare_list(self):
		url = self.use_cloudflare_list()

		with responses.RequestsMock() as api:
			api.put(url, json={"success": True})
			ip_blocklist.create("1.10.16.0/20\n10.0.0.0/24", "8.134.154.188/32")
			request = api.calls[0].request

		self.assertEqual(json.loads(request.body), [{"ip": "1.10.16.0/20"}, {"ip": "8.134.154.188/32"}])
		self.assertEqual(request.headers["Authorization"], "Bearer token")

	@patch("frappe.enqueue", new=foreground_enqueue)
	def test_new_list_does_not_call_cloudflare_without_a_cloudflare_list_in_press_settings(self):
		self.settings.db_set("cloudflare_ip_list_id", "")

		with responses.RequestsMock():
			ip_blocklist.create("1.10.16.0/20", "")

		self.assertEqual(self.get_new_list(), ["1.10.16.0/20"])

	def test_cloudflare_sync_raises_when_cloudflare_rejects_the_list(self):
		url = self.use_cloudflare_list()
		ip_blocklist.create("1.10.16.0/20", "")

		with responses.RequestsMock() as api:
			api.put(url, status=403, json={"success": False})
			self.assertRaisesRegex(requests.HTTPError, "403", cloudflare.sync_ip_blocklist)

	@patch("frappe.enqueue_doc", new=foreground_enqueue_doc)
	@patch("press.press.doctype.server.server.Ansible")
	def test_setup_ip_blocklist_runs_the_play_with_the_url_of_the_endpoint(self, ansible: Mock):
		create_test_proxy_server().setup_ip_blocklist()

		self.assertEqual(ansible.call_args.kwargs["playbook"], "ip_blocklist.yml")
		url = ansible.call_args.kwargs["variables"]["ip_blocklist_url"]
		self.assertTrue(url.endswith("/api/method/press.security.ip_blocklist.get"))
		self.assertTrue(frappe.get_attr(url.split("/")[-1]) in frappe.guest_methods)
		ansible.return_value.run.assert_called_once()


class TestIPBlocklistServerScript(FrappeTestCase):
	def setUp(self):
		patcher = patch("subprocess.run", return_value=self.nft_result())
		self.run_nft = patcher.start()
		self.addCleanup(patcher.stop)

	def nft_result(self, error=""):
		return CompletedProcess(["nft", "-f", "-"], returncode=1 if error else 0, stderr=error)

	def rulesets(self):
		return [call.kwargs["input"] for call in self.run_nft.call_args_list]

	def test_script_loads_ipv4_and_ipv6_networks_into_their_own_sets(self):
		load_server_script().apply(["1.10.16.0/20", "198.51.100.7/32", "2a06:e480::/29"])

		(ruleset,) = self.rulesets()
		self.assertIn("networks4 { 1.10.16.0/20, 198.51.100.7/32 }", ruleset)
		self.assertIn("networks6 { 2a06:e480::/29 }", ruleset)

	def test_script_deletes_the_sets_and_loads_again_when_a_network_overlaps_a_loaded_one(self):
		overlap = self.nft_result("/dev/stdin:25:42-56: Error: interval overlaps with an existing one")
		self.run_nft.side_effect = [overlap, self.nft_result(), self.nft_result()]
		script = load_server_script()

		script.apply(["198.51.100.6/32"])

		first, delete, second = self.rulesets()
		self.assertEqual(delete, script.DELETE_SETS)
		self.assertIn("networks4 { 198.51.100.6/32 }", second)
		self.assertEqual(first, second)

	def test_script_fails_and_keeps_the_loaded_networks_on_another_nft_error(self):
		self.run_nft.return_value = self.nft_result("Error: Could not process rule: Operation not permitted")

		self.assertRaises(CalledProcessError, load_server_script().apply, ["198.51.100.6/32"])

		self.assertEqual(self.run_nft.call_count, 1)

	def test_script_fails_when_the_networks_still_overlap_without_the_old_sets(self):
		overlap = self.nft_result("Error: interval overlaps with an existing one")
		self.run_nft.side_effect = [overlap, self.nft_result(), overlap]

		self.assertRaises(CalledProcessError, load_server_script().apply, ["198.51.100.6/32"])
