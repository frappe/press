# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import unittest

import frappe
from frappe.tests.utils import FrappeTestCase

from press.api.tests.test_troubleshoot import enable_troubleshoot, sign_in
from press.mcp import frappe_mcp
from press.mcp.test_bench_code import create_bench_record, create_group_record
from press.press.doctype.press_role.test_press_role import create_test_site_record
from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.troubleshoot_conversation import access
from press.press.doctype.troubleshoot_conversation.troubleshoot_conversation import TroubleshootConversation


class TestAccess(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_team()
		enable_troubleshoot(self.team.name)
		self.group = create_group_record(self.team.name)
		self.bench = create_bench_record(self.team.name, self.group)
		self.site = self.site_on(self.bench, self.group)
		self.conversation = TroubleshootConversation(
			{
				"doctype": "Troubleshoot Conversation",
				"team": self.team.name,
				"user": self.team.user,
				"provider": "OpenAI",
			}
		).insert(ignore_permissions=True)
		sign_in(self.team.user, self.team.name)
		frappe.flags.in_team_context = True

	def tearDown(self):
		frappe.flags.in_team_context = False
		if hasattr(frappe.local, "request"):
			del frappe.local.request
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def site_on(self, bench: str, group: str, team: str | None = None) -> str:
		site = f"site-{frappe.generate_hash(length=6)}.example.com"
		create_test_site_record(site, site.split(".")[0], team or self.team.name)
		frappe.db.set_value("Site", site, {"bench": bench, "group": group})
		return site

	def grant(self, resource_type: str, resource: str, database: int = 0, bench: int = 0):
		self.conversation.reload()
		self.conversation.append(
			"access_grants",
			{"resource_type": resource_type, "resource": resource, "database": database, "bench": bench},
		)
		self.conversation.save(ignore_permissions=True)

	def test_a_sites_bench_access_covers_the_site_and_its_bench_only(self):
		self.grant("Site", self.site, bench=1)
		now = access.Access(self.conversation.name)

		self.assertTrue(now.bench("Site", self.site))
		self.assertTrue(now.bench("Bench", self.bench))
		self.assertFalse(now.bench("Bench", create_bench_record(self.team.name, self.group)))
		self.assertFalse(now.database(self.site))

	def test_a_bench_groups_access_covers_its_benches_and_their_sites(self):
		self.grant("Release Group", self.group, bench=1)
		now = access.Access(self.conversation.name)
		other_group = create_group_record(self.team.name)

		self.assertTrue(now.bench("Bench", create_bench_record(self.team.name, self.group)))
		self.assertTrue(now.bench("Site", self.site))
		self.assertFalse(now.bench("Bench", create_bench_record(self.team.name, other_group)))

	def test_the_picked_sites_switches_count_and_a_servers_dont(self):
		self.conversation.db_set(
			{
				"resource_type": "Site",
				"resource": self.site,
				"allow_database_queries": 1,
				"allow_bench_access": 0,
			}
		)
		self.assertTrue(access.Access(self.conversation.name).database(self.site))
		self.assertFalse(access.Access(self.conversation.name).any_bench)

		self.conversation.db_set(
			{"resource_type": "Server", "resource": "f1.example.com", "allow_bench_access": 1}
		)
		self.assertFalse(access.Access(self.conversation.name).any_bench)

	def test_rows_keep_only_the_access_each_resource_can_have(self):
		rows = access.clean_rows(
			[
				{"resource_type": "Release Group", "resource": self.group, "database": 1, "bench": 1},
				{"resource_type": "Site", "resource": self.site, "database": 0, "bench": 0},
				{"resource_type": "Server", "resource": "f1.example.com", "bench": 1},
			]
		)
		self.assertEqual(
			rows, [{"resource_type": "Release Group", "resource": self.group, "database": 0, "bench": 1}]
		)

	def test_rows_for_another_teams_site_are_refused(self):
		other = create_test_team().name
		elsewhere = self.site_on(create_bench_record(other, create_group_record(other)), "g", team=other)
		with self.assertRaisesRegex(frappe.PermissionError, f"You don't have access to Site {elsewhere}"):
			access.clean_rows([{"resource_type": "Site", "resource": elsewhere, "database": 1}])

	def test_a_request_asks_only_for_what_the_chat_doesnt_have(self):
		self.grant("Site", self.site, database=1)
		asked = [
			{"resource_type": "Site", "resource": self.site, "database": 1, "bench": 1, "reason": "logs"}
		]

		with self.assertRaises(access.NeedsAccess) as paused:
			access.request(self.conversation.name, asked)

		self.assertEqual(
			paused.exception.resources,
			[{"resource_type": "Site", "resource": self.site, "database": 0, "bench": 1, "reason": "logs"}],
		)
		self.grant("Site", self.site, bench=1)
		self.assertEqual(access.request(self.conversation.name, asked), access.ALREADY_ALLOWED)

	def test_a_request_with_no_row_to_ask_for_says_so_rather_than_that_the_chat_has_it(self):
		for asked in (
			"not a list",
			[{"resource_type": "Server", "resource": "any", "bench": 1}],
			[{"resource_type": "Release Group", "resource": self.group, "database": 1}],
		):
			self.assertEqual(access.request(self.conversation.name, asked), access.NOTHING_TO_ASK)

	def test_requests_of_several_calls_make_one_row_per_resource(self):
		first = {"resource_type": "Site", "resource": self.site, "database": 1, "bench": 0, "reason": "rows"}
		second = {"resource_type": "Site", "resource": self.site, "database": 0, "bench": 1}
		group = {"resource_type": "Release Group", "resource": self.group, "database": 0, "bench": 1}

		self.assertEqual(access.merged([first, group, second]), [{**first, "bench": 1}, group])

	@unittest.skipUnless(frappe_mcp, "the assistant's tools need frappe-mcp")
	def test_every_bench_tool_in_the_map_is_a_registered_tool(self):
		from press.mcp import runner

		self.assertLessEqual(set(access.BENCH_TOOL_TARGETS), set(runner.registry()))
