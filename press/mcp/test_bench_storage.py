# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.api.tests.test_troubleshoot import sign_in
from press.mcp.bench_storage import NOT_LISTED, cache_key, get_bench_storage_breakdown
from press.mcp.test_bench_code import create_bench_record, create_group_record
from press.press.doctype.team.test_team import create_test_team

SERVER = "press.mcp.bench_storage.Server"


def scanned(*benches: str):
	"""A Server whose Agent's storage breakdown lists these benches."""
	children = [{"name": name, "size": 10, "size_formatted": "10 B", "children": []} for name in benches]
	result = {"total": {"size": "100"}, "benches": {"name": "Benches", "size": 100, "children": children}}
	server = patch(SERVER)
	server.start().return_value.get_storage_usage.return_value = result
	return server


class TestBenchStorage(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_team()
		self.bench = create_bench_record(self.team.name, create_group_record(self.team.name))
		sign_in(self.team.user, self.team.name)
		frappe.flags.in_team_context = True
		frappe.flags.fresh_storage_scans = 0
		frappe.cache.delete_value(cache_key("test-server"))

	def tearDown(self):
		frappe.cache.delete_value(cache_key("test-server"))
		frappe.flags.fresh_storage_scans = 0
		frappe.flags.in_team_context = False
		if hasattr(frappe.local, "request"):
			del frappe.local.request
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_returns_only_the_benchs_own_branch_of_the_server_breakdown(self):
		self.addCleanup(scanned("bench-of-another-team", self.bench).stop)
		result = get_bench_storage_breakdown(self.bench)

		self.assertTrue(result["listed"])
		self.assertEqual(result["usage"]["name"], self.bench)
		self.assertNotIn("bench-of-another-team", str(result))
		self.assertNotIn("total", result)

	def test_a_bench_left_out_of_the_top_five_says_so(self):
		self.addCleanup(scanned("bench-a", "bench-b").stop)
		result = get_bench_storage_breakdown(self.bench)

		self.assertEqual(result, {"bench": self.bench, "listed": False, "note": NOT_LISTED})

	def test_a_second_call_reuses_the_servers_scan(self):
		with patch(SERVER) as server:
			server.return_value.get_storage_usage.return_value = {"benches": {"children": []}}
			get_bench_storage_breakdown(self.bench)
			get_bench_storage_breakdown(self.bench)

		server.return_value.get_storage_usage.assert_called_once()

	def test_fresh_scans_again_once_per_run_and_refreshes_the_cache(self):
		with patch(SERVER) as server:
			usage = server.return_value.get_storage_usage
			usage.return_value = {"benches": {"children": []}}
			get_bench_storage_breakdown(self.bench)
			get_bench_storage_breakdown(self.bench, fresh=True)
			with self.assertRaisesRegex(frappe.ValidationError, "scanned fresh once for this answer"):
				get_bench_storage_breakdown(self.bench, fresh=True)
			get_bench_storage_breakdown(self.bench)

		self.assertEqual(usage.call_count, 2)

	def test_a_bench_of_another_team_is_refused_before_the_scan(self):
		other = create_test_team()
		bench = create_bench_record(other.name, create_group_record(other.name))
		with (
			patch(SERVER) as server,
			self.assertRaisesRegex(frappe.PermissionError, f"You don't have access to Bench {bench}"),
		):
			get_bench_storage_breakdown(bench)

		server.assert_not_called()
