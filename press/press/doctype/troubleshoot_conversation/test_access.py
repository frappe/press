# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json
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

# The server create_bench_record puts benches on
SERVER = "test-server"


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

	def site_on(self, bench: str, group: str, team: str | None = None, server: str = SERVER) -> str:
		site = f"site-{frappe.generate_hash(length=6)}.example.com"
		create_test_site_record(site, site.split(".")[0], team or self.team.name)
		frappe.db.set_value("Site", site, {"bench": bench, "group": group, "server": server})
		return site

	def grant(self, resource_type: str, resource: str, database: int = 0, bench: int = 0):
		self.conversation.reload()
		self.conversation.append(
			"access_grants",
			{"resource_type": resource_type, "resource": resource, "database": database, "bench": bench},
		)
		# The test bench's server is a name without a record
		self.conversation.flags.ignore_links = True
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

	def test_the_picked_resources_switches_cover_what_it_holds(self):
		self.conversation.db_set(
			{
				"resource_type": "Site",
				"resource": self.site,
				"allow_database_queries": 1,
				"allow_bench_access": 0,
			}
		)
		self.assertTrue(access.Access(self.conversation.name).database(self.site))
		self.assertFalse(access.Access(self.conversation.name).bench("Site", self.site))

		self.conversation.db_set(
			{
				"resource_type": "Server",
				"resource": SERVER,
				"allow_database_queries": 1,
				"allow_bench_access": 1,
			}
		)
		now = access.Access(self.conversation.name)
		elsewhere = self.site_on(self.bench, self.group, server="other-server")
		self.assertTrue(now.database(self.site))
		self.assertTrue(now.bench("Site", self.site))
		self.assertTrue(now.bench("Bench", self.bench))
		self.assertFalse(now.database(elsewhere))

	def test_a_bench_groups_database_access_covers_its_sites(self):
		self.grant("Release Group", self.group, database=1)
		now = access.Access(self.conversation.name)
		other_group = create_group_record(self.team.name)

		self.assertTrue(now.database(self.site))
		self.assertFalse(
			now.database(self.site_on(create_bench_record(self.team.name, other_group), other_group))
		)
		self.assertFalse(now.bench("Site", self.site))

	def test_rows_without_any_access_or_of_another_type_are_dropped(self):
		rows = access.clean_rows(
			[
				{"resource_type": "Release Group", "resource": self.group, "database": 1, "bench": 1},
				{"resource_type": "Site", "resource": self.site, "database": 0, "bench": 0},
				{"resource_type": "Bench", "resource": self.bench, "bench": 1},
			]
		)
		self.assertEqual(
			rows, [{"resource_type": "Release Group", "resource": self.group, "database": 1, "bench": 1}]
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
			[{"resource_type": "Bench", "resource": self.bench, "bench": 1}],
			[{"resource_type": "Release Group", "resource": self.group, "database": 0, "bench": 0}],
		):
			self.assertEqual(access.request(self.conversation.name, asked), access.NOTHING_TO_ASK)

	def test_a_site_its_server_or_group_already_covers_isnt_asked_for_but_the_group_is(self):
		self.grant("Server", SERVER, bench=1)
		site = {"resource_type": "Site", "resource": self.site, "bench": 1}
		group = {"resource_type": "Release Group", "resource": self.group, "bench": 1}

		self.assertEqual(access.request(self.conversation.name, [site]), access.ALREADY_ALLOWED)
		# A grant covers what it holds, never what holds it
		with self.assertRaises(access.NeedsAccess) as paused:
			access.request(self.conversation.name, [site, group])
		self.assertEqual(paused.exception.resources, [{**group, "database": 0}])

	def test_an_answer_grants_only_what_was_asked(self):
		asked = {"resource_type": "Site", "resource": self.site, "database": 1, "bench": 0}
		self.conversation.reload()
		self.conversation.access_request = json.dumps([asked])
		ticked = [
			{**asked, "bench": 1},
			{"resource_type": "Release Group", "resource": self.group, "database": 1, "bench": 1},
		]

		result = access.answer(self.conversation, ticked)

		self.assertEqual(
			[(g.resource_type, g.resource, g.database, g.bench) for g in self.conversation.access_grants],
			[("Site", self.site, 1, 0)],
		)
		self.assertEqual(result, f"Site {self.site}: the user allowed Site Database Access.")

	def test_requests_of_several_calls_make_one_row_per_resource(self):
		first = {"resource_type": "Site", "resource": self.site, "database": 1, "bench": 0, "reason": "rows"}
		second = {"resource_type": "Site", "resource": self.site, "database": 0, "bench": 1}
		group = {"resource_type": "Release Group", "resource": self.group, "database": 0, "bench": 1}

		self.assertEqual(access.merged([first, group, second]), [{**first, "bench": 1}, group])

	@unittest.skipUnless(frappe_mcp, "the assistant's tools need frappe-mcp")
	def test_every_bench_tool_in_the_map_is_a_registered_tool(self):
		from press.mcp import runner

		self.assertLessEqual(set(access.BENCH_TOOL_TARGETS), set(runner.registry()))
