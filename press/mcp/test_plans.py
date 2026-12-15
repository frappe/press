# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.api.tests.test_troubleshoot import sign_in
from press.mcp.plans import list_server_plans, list_site_plans
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.release_group.test_release_group import create_test_release_group
from press.press.doctype.site_plan.test_site_plan import create_test_plan
from press.press.doctype.team.test_team import create_test_press_admin_team

SERVER_PLANS = "press.mcp.plans.server_plans"


def create_server_record(team: str) -> str:
	"""Insert a bare Server row without running any hooks. For use in tests only."""
	name = f"f{frappe.generate_hash(length=6)}.example.com"
	Server = frappe.qb.DocType("Server")
	frappe.qb.into(Server).columns("name", "team", "status", "cluster").insert(
		name, team, "Active", "Mumbai"
	).run()
	return name


class TestPlans(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()

	def sign_in(self):
		"""After the records are made: a customer can't create plans or teams."""
		sign_in(self.team.user, self.team.name)
		frappe.flags.in_team_context = True

	def tearDown(self):
		frappe.flags.in_team_context = False
		if hasattr(frappe.local, "request"):
			del frappe.local.request
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def plan_for_this_user(self, **kwargs) -> str:
		"""A site plan whose roles include the signed-in user's, as the picker requires."""
		plan = create_test_plan("Site", **kwargs)
		for role in frappe.get_roles(self.team.user):
			plan.append("roles", {"role": role})
		plan.save(ignore_permissions=True)
		return plan.name

	def test_site_plans_leave_out_plans_kept_for_particular_benches(self):
		open_plan = self.plan_for_this_user()
		kept = self.plan_for_this_user(release_groups=[create_test_release_group([create_test_app()]).name])
		self.sign_in()

		names = [plan.name for plan in list_site_plans()["plans"]]

		self.assertIn(open_plan, names)
		self.assertNotIn(kept, names)

	def test_site_plans_dont_say_which_benches_or_apps_a_plan_is_kept_for(self):
		self.plan_for_this_user()
		self.sign_in()

		for plan in list_site_plans()["plans"]:
			self.assertFalse({"clusters", "allowed_apps", "bench_versions", "restricted_plan"} & set(plan))

	def test_server_plans_for_an_own_server_are_the_ones_it_can_move_to(self):
		server = create_server_record(self.team.name)
		self.sign_in()
		with patch(SERVER_PLANS, return_value={"plans": []}) as plans:
			list_server_plans(server)

		plans.assert_called_once_with("Server", cluster="Mumbai", resource_name=server)

	def test_server_plans_for_another_teams_server_are_refused(self):
		server = create_server_record(create_test_press_admin_team().name)
		self.sign_in()
		with (
			patch(SERVER_PLANS) as plans,
			self.assertRaisesRegex(frappe.PermissionError, f"You don't have access to server {server}"),
		):
			list_server_plans(server)

		plans.assert_not_called()

	def test_server_plans_without_a_server_are_the_ones_for_a_new_server_in_a_region(self):
		self.sign_in()
		with patch(SERVER_PLANS, return_value={"plans": []}) as plans:
			list_server_plans(cluster="Mumbai")

		plans.assert_called_once_with("Server", cluster="Mumbai")

	def test_server_plans_need_a_server_or_a_region(self):
		self.sign_in()
		with patch(SERVER_PLANS) as plans, self.assertRaisesRegex(frappe.ValidationError, "Pass a server"):
			list_server_plans()

		plans.assert_not_called()
