# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from contextlib import contextmanager

import frappe
from frappe.tests.utils import FrappeTestCase

from press.api.account import user_permissions
from press.api.bench import creation_server_options
from press.api.site import _get_team_dedicated_server_info, validate_own_server
from press.guards.role_guard import creation
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.app_source.test_app_source import create_test_app_source
from press.press.doctype.press_role.test_press_role import create_permission_role, create_user
from press.press.doctype.release_group.test_release_group import create_test_release_group
from press.press.doctype.server.test_server import create_test_server
from press.press.doctype.site.test_site import create_test_bench, create_test_site
from press.press.doctype.team.test_team import create_test_team

ONLY_ROLE_SERVERS = "You can only create a Release Group on the dedicated servers of your role."


class TestRoleCreationOnServers(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_team()
		self.app = create_test_app()
		self.app_source = create_test_app_source("Version 14", self.app).name
		self.role_server = create_test_server(team=self.team.name).name
		self.other_server = create_test_server(team=self.team.name).name
		member = create_user(f"{frappe.generate_hash(length=8)}@example.com")
		member.add_roles("Press User")
		self.member = member.name
		self.team.append("team_members", {"user": self.member})
		self.team.save()
		self.role = create_permission_role(self.team.name)
		self.role.allow_creation_on_servers = 1
		self.role.save()
		self.role.add_user(self.member)
		self.role.add_resource([{"document_type": "Server", "document_name": self.role_server}])

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	@contextmanager
	def as_member(self):
		frappe.set_user(self.member)
		frappe.local.request = frappe._dict(method="POST", headers={"X-Press-Team": self.team.name})
		try:
			yield
		finally:
			del frappe.local.request
			frappe.set_user("Administrator")

	def create_release_group(self, server: str):
		return create_test_release_group(
			[self.app], user=self.team.user, servers=[server], app_sources=[self.app_source]
		)

	def role_resources(self, document_type: str) -> list[str]:
		self.role.reload()
		return [row.document_name for row in self.role.resources if row.document_type == document_type]

	def test_member_creates_a_release_group_on_the_dedicated_server_of_their_role(self):
		with self.as_member():
			group = self.create_release_group(self.role_server)
		self.assertIn(group.name, self.role_resources("Release Group"))

	def test_member_cannot_create_a_release_group_on_another_team_server(self):
		with self.as_member(), self.assertRaisesRegex(frappe.PermissionError, ONLY_ROLE_SERVERS):
			self.create_release_group(self.other_server)
		self.assertEqual(self.role_resources("Release Group"), [])

	def test_member_cannot_create_a_release_group_on_a_shared_server_in_role_resources(self):
		frappe.db.set_value("Server", self.role_server, "public", 1)
		with self.as_member(), self.assertRaisesRegex(frappe.PermissionError, ONLY_ROLE_SERVERS):
			self.create_release_group(self.role_server)

	def test_member_with_all_servers_creates_a_release_group_on_any_dedicated_team_server(self):
		frappe.db.set_value("Press Role", self.role.name, "all_servers", 1)
		with self.as_member():
			group = self.create_release_group(self.other_server)
		self.assertIn(group.name, self.role_resources("Release Group"))

	def test_member_with_create_release_groups_creates_a_release_group_on_any_server(self):
		frappe.db.set_value(
			"Press Role", self.role.name, {"allow_creation_on_servers": 0, "allow_bench_creation": 1}
		)
		with self.as_member():
			group = self.create_release_group(self.other_server)
		self.assertTrue(frappe.db.exists("Release Group", group.name))
		self.assertEqual(self.role_resources("Release Group"), [])

	def test_member_without_a_creation_permission_cannot_create_a_release_group(self):
		frappe.db.set_value("Press Role", self.role.name, "allow_creation_on_servers", 0)
		message = "You do not have permission to perform the action."
		with self.as_member(), self.assertRaisesRegex(frappe.PermissionError, message):
			self.create_release_group(self.role_server)

	def test_grant_adds_a_site_on_the_role_server_to_the_role_of_the_member_who_asked_for_it(self):
		site = create_test_site(bench=create_test_bench(server=self.role_server).name, team=self.team.name)
		creation.grant(site, self.member, self.team.name)
		self.assertEqual(self.role_resources("Site"), [site.name])

	def test_grant_skips_a_site_on_a_server_outside_the_role(self):
		site = create_test_site(bench=create_test_bench(server=self.other_server).name, team=self.team.name)
		creation.grant(site, self.member, self.team.name)
		self.assertEqual(self.role_resources("Site"), [])

	def test_new_site_options_offer_only_the_role_dedicated_server_and_no_shared_option(self):
		with self.as_member():
			info = _get_team_dedicated_server_info()
		self.assertEqual(info["case"], "dedicated_only_single")
		self.assertEqual([server.name for server in info["dedicated_servers"]], [self.role_server])

	def test_new_bench_options_list_the_role_dedicated_server(self):
		with self.as_member():
			servers = creation_server_options()
		self.assertEqual([server.name for server in servers], [self.role_server])

	def test_server_is_refused_until_its_create_server_job_and_that_of_its_database_complete(self):
		database_server = frappe.db.get_value("Server", self.role_server, "database_server")
		with self.as_member():
			validate_own_server(self.role_server)
			for doctype, name in (("Database Server", database_server), ("Server", self.role_server)):
				frappe.db.set_value(doctype, name, "is_provisioning_press_job_completed", 0)
				with self.assertRaisesRegex(frappe.ValidationError, "setup of this server is not complete"):
					validate_own_server(self.role_server)
				frappe.db.set_value(doctype, name, "is_provisioning_press_job_completed", 1)

	def test_new_site_and_new_bench_options_hide_a_server_until_its_create_server_job_completes(self):
		frappe.db.set_value("Server", self.role_server, "is_provisioning_press_job_completed", 0)
		with self.as_member():
			self.assertEqual(creation_server_options(), [])
			self.assertEqual(_get_team_dedicated_server_info()["case"], "no_dedicated_server")

	def test_member_with_the_permission_sees_site_and_bench_creation_in_the_dashboard(self):
		frappe.cache.delete_keys("user_permissions")
		with self.as_member():
			permissions = user_permissions()
		self.assertTrue(permissions["site_creation"])
		self.assertTrue(permissions["bench_creation"])
