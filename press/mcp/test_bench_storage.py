# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.api.tests.test_troubleshoot import sign_in
from press.mcp.bench_storage import NOT_LISTED, SCAN_FAILED, cache_key, get_bench_storage_breakdown
from press.mcp.test_bench_code import create_bench_record, create_group_record
from press.mcp.test_plans import create_server_record
from press.press.doctype.team.test_team import create_test_team

SERVER = "press.mcp.bench_storage.Server"


def breakdown(*benches: str) -> dict:
	children = [{"name": name, "size": 10, "size_formatted": "10 B", "children": []} for name in benches]
	return {"total": {"size": "100"}, "benches": {"name": "Benches", "size": 100, "children": children}}


class TestBenchStorage(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_team()
		self.server = create_server_record(self.team.name)
		self.bench = self.bench_on(self.server, self.team.name)
		frappe.cache.delete_keys("troubleshoot-storage-")

	def tearDown(self):
		frappe.cache.delete_keys("troubleshoot-storage-")
		frappe.flags.in_team_context = False
		if hasattr(frappe.local, "request"):
			del frappe.local.request
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def bench_on(self, server: str, team: str) -> str:
		bench = create_bench_record(team, create_group_record(team))
		frappe.db.set_value("Bench", bench, "server", server)
		return bench

	def sign_in(self):
		sign_in(self.team.user, self.team.name)
		frappe.flags.in_team_context = True

	def scan(self, result: dict):
		"""The server's Agent answers every storage scan with `result`."""
		patcher = patch(SERVER)
		usage = patcher.start().return_value.get_storage_usage
		usage.return_value = result
		self.addCleanup(patcher.stop)
		return usage

	def test_returns_only_the_benchs_own_branch_of_the_server_breakdown(self):
		self.scan(breakdown("bench-of-another-team", self.bench))
		self.sign_in()

		result = get_bench_storage_breakdown(self.bench)

		self.assertTrue(result["listed"])
		self.assertEqual(result["usage"]["name"], self.bench)
		self.assertNotIn("bench-of-another-team", str(result))

	def test_a_bench_left_out_of_the_top_five_says_so(self):
		self.scan(breakdown("bench-a", "bench-b"))
		self.sign_in()

		result = get_bench_storage_breakdown(self.bench)

		self.assertEqual(result, {"bench": self.bench, "listed": False, "note": NOT_LISTED})

	def test_a_failed_scan_says_so_and_isnt_cached(self):
		self.scan({"error": "Failed to analyze storage"})
		self.sign_in()

		result = get_bench_storage_breakdown(self.bench)

		self.assertEqual(result["note"], SCAN_FAILED)
		self.assertIsNone(frappe.cache.get_value(cache_key(self.server)))

	def test_a_second_call_reuses_the_servers_scan(self):
		usage = self.scan(breakdown(self.bench))
		self.sign_in()

		get_bench_storage_breakdown(self.bench)
		get_bench_storage_breakdown(self.bench)

		usage.assert_called_once()

	def test_fresh_doesnt_scan_a_server_scanned_in_the_last_two_minutes(self):
		usage = self.scan(breakdown(self.bench))
		self.sign_in()

		get_bench_storage_breakdown(self.bench)
		result = get_bench_storage_breakdown(self.bench, fresh=True)

		usage.assert_called_once()
		self.assertTrue(result["listed"])

	def test_fresh_scans_again_once_the_window_has_passed(self):
		usage = self.scan(breakdown(self.bench))
		self.sign_in()

		get_bench_storage_breakdown(self.bench)
		frappe.cache.delete_value(f"troubleshoot-storage-scanned:{self.server}")
		get_bench_storage_breakdown(self.bench, fresh=True)

		self.assertEqual(usage.call_count, 2)

	def test_a_bench_on_a_shared_server_is_refused_before_the_scan(self):
		shared = create_server_record(create_test_team().name, public=1)
		bench = self.bench_on(shared, self.team.name)
		usage = self.scan(breakdown(bench))
		self.sign_in()

		with self.assertRaisesRegex(
			frappe.PermissionError, f"Bench {bench} runs on a shared Frappe Cloud server"
		):
			get_bench_storage_breakdown(bench)

		usage.assert_not_called()

	def test_a_bench_of_another_team_is_refused_before_the_scan(self):
		other = create_test_team()
		bench = self.bench_on(create_server_record(other.name), other.name)
		usage = self.scan(breakdown(bench))
		self.sign_in()

		with self.assertRaisesRegex(frappe.PermissionError, f"You don't have access to Bench {bench}"):
			get_bench_storage_breakdown(bench)

		usage.assert_not_called()
