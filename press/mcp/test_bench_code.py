# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.api.tests.test_troubleshoot import sign_in
from press.mcp.bench_code import read_bench_code
from press.press.doctype.press_role.test_press_role import create_permission_role, create_user
from press.press.doctype.team.test_team import create_test_team

AGENT = "press.mcp.bench_code.Agent"


def create_bench_record(team: str, group: str) -> str:
	"""Insert a bare Bench row without running any hooks. For use in tests only."""
	name = f"bench-{frappe.generate_hash(length=6)}"
	Bench = frappe.qb.DocType("Bench")
	frappe.qb.into(Bench).columns("name", "team", "group", "server", "status").insert(
		name, team, group, "test-server", "Active"
	).run()
	return name


def create_group_record(team: str) -> str:
	"""Insert a bare Release Group row without running any hooks. For use in tests only."""
	name = f"group-{frappe.generate_hash(length=6)}"
	Group = frappe.qb.DocType("Release Group")
	frappe.qb.into(Group).columns("name", "team", "title").insert(name, team, name).run()
	return name


class TestReadBenchCode(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_team()
		self.group = create_group_record(self.team.name)
		self.bench = create_bench_record(self.team.name, self.group)
		sign_in(self.team.user, self.team.name)
		frappe.flags.in_team_context = True

	def tearDown(self):
		frappe.flags.in_team_context = False
		if hasattr(frappe.local, "request"):
			del frappe.local.request
		frappe.set_user("Administrator")
		frappe.db.rollback()

	@patch(AGENT)
	def test_a_read_goes_to_the_benchs_server(self, agent):
		agent.return_value.read_bench_code.return_value = {"output": "x", "returncode": 0, "truncated": False}

		result = read_bench_code(self.bench, "grep", ["-rn", "-e", "def execute", "myapp"])

		self.assertEqual(result["output"], "x")
		agent.assert_called_once_with("test-server")
		agent.return_value.read_bench_code.assert_called_once_with(
			self.bench, "grep", ["-rn", "-e", "def execute", "myapp"]
		)

	@patch(AGENT)
	def test_the_agents_refusal_reaches_the_model(self, agent):
		agent.return_value.read_bench_code.return_value = {"error": "find doesn't allow -exec"}

		with self.assertRaisesRegex(frappe.ValidationError, "find doesn't allow -exec"):
			read_bench_code(self.bench, "find", ["myapp", "-exec", "rm", "{}", ";"])

	@patch(AGENT)
	def test_tools_that_can_write_are_refused_before_the_agent(self, agent):
		for tool, args in (("sed", ["-i", "s/a/b/", "x"]), ("cat", "not a list"), ("cat", [""])):
			with self.subTest(tool=tool), self.assertRaises(frappe.ValidationError):
				read_bench_code(self.bench, tool, args)
		agent.assert_not_called()

	@patch(AGENT)
	def test_another_teams_bench_is_refused(self, agent):
		other = create_bench_record(create_test_team().name, "elsewhere")

		with self.assertRaisesRegex(frappe.PermissionError, f"You don't have access to Bench {other}"):
			read_bench_code(other, "ls", [])
		agent.assert_not_called()

	@patch(AGENT)
	def test_a_member_needs_a_press_role_that_allows_the_group(self, agent):
		frappe.set_user("Administrator")
		member = create_user(f"{frappe.generate_hash(length=8)}@example.com").name
		team = frappe.get_doc("Team", self.team.name)
		team.append("team_members", {"user": member})
		team.save()
		role = create_permission_role(self.team.name)
		role.add_user(member)
		other_group = create_group_record(self.team.name)
		role.add_resource([{"document_type": "Release Group", "document_name": other_group}])
		sign_in(member, self.team.name)
		frappe.flags.in_team_context = True

		with self.assertRaises(frappe.PermissionError):
			read_bench_code(self.bench, "ls", [])
		agent.assert_not_called()
