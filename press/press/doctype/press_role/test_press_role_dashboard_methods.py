# Copyright (c) 2026, Frappe and Contributors
# See license.txt
"""Press Role methods called the way the dashboard calls them, through `run_doc_method`."""

from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.press_role.test_press_role import create_permission_role
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.team.test_team import create_test_press_admin_team
from press.press.doctype.team.test_team_dashboard_methods import add_plain_member
from press.utils.test import call_from_dashboard


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestPressRoleDashboardMethods(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		self.member = add_plain_member(self.team)
		self.role = create_permission_role(self.team.name)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def call(self, method: str, args: dict | list | None = None, user: str | None = None):
		return call_from_dashboard(self.team, "Press Role", self.role.name, method, args, user=user)

	def role_users(self) -> list[str]:
		return frappe.get_all("Press Role User", {"parent": self.role.name}, pluck="user")

	def role_resources(self) -> list[tuple[str, str]]:
		rows = frappe.get_all(
			"Press Role Resource", {"parent": self.role.name}, ["document_type", "document_name"]
		)
		return [(row.document_type, row.document_name) for row in rows]

	def test_owner_adds_a_member_to_the_role(self):
		self.call("add_user", {"user": self.member})

		self.assertIn(self.member, self.role_users())

	def test_owner_removes_a_member_from_the_role(self):
		self.role.add_user(self.member)

		self.call("remove_user", {"user": self.member})

		self.assertNotIn(self.member, self.role_users())

	def test_add_resource_takes_the_bare_list_the_dashboard_sends(self):
		site = create_test_site(team=self.team.name)
		resources = [
			{"document_type": "Site", "document_name": site.name, "label": site.name, "value": site.name}
		]

		self.call("add_resource", resources)

		self.assertIn(("Site", site.name), self.role_resources())

	def test_remove_resource_takes_the_resource_out_of_the_role(self):
		site = create_test_site(team=self.team.name)
		self.role.add_resource([{"document_type": "Site", "document_name": site.name}])

		self.call("remove_resource", {"document_type": "Site", "document_name": site.name})

		self.assertFalse(self.role_resources())
