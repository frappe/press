# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.api.tests.test_troubleshoot import sign_in
from press.mcp.plans import PICKER_FIELDS, list_server_plans, list_site_plans
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.press_role.test_press_role import create_test_site_record
from press.press.doctype.release_group.test_release_group import create_test_release_group
from press.press.doctype.site_plan.test_site_plan import create_test_plan
from press.press.doctype.team.test_team import create_test_press_admin_team

SERVER_PLANS = "press.mcp.plans.server_plans"


def create_server_record(team: str, public: int = 0) -> str:
	"""Insert a bare Server row without running any hooks. For use in tests only."""
	name = f"f{frappe.generate_hash(length=6)}.example.com"
	Server = frappe.qb.DocType("Server")
	frappe.qb.into(Server).columns("name", "team", "status", "cluster", "public", "provider").insert(
		name, team, "Active", "Mumbai", public, "AWS EC2"
	).run()
	return name


def create_group_record(team: str, public: int = 0) -> str:
	"""Insert a bare Release Group row without running any hooks. For use in tests only."""
	name = f"group-{frappe.generate_hash(length=6)}"
	Group = frappe.qb.DocType("Release Group")
	frappe.qb.into(Group).columns("name", "team", "title", "public").insert(name, team, name, public).run()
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

	def plan_for_this_user(self, cloud_providers: list[str] | None = None, **kwargs) -> str:
		"""A site plan whose roles include the signed-in user's, as the picker requires."""
		plan = create_test_plan("Site", **kwargs)
		for provider in cloud_providers or []:
			if not frappe.db.exists("Cloud Provider", provider):
				frappe.get_doc({"doctype": "Cloud Provider", "name": provider, "title": provider}).insert()
			plan.append("cloud_providers", {"cloud_provider": provider})
		for role in frappe.get_roles(self.team.user):
			plan.append("roles", {"role": role})
		plan.save(ignore_permissions=True)
		return plan.name

	def shared_site(self) -> str:
		"""A site of this team on a shared AWS server and a public bench group."""
		server = create_server_record(create_test_press_admin_team().name, public=1)
		group = create_group_record(self.team.name, public=1)
		name = f"shared-{frappe.generate_hash(length=6)}.example.com"
		Site = frappe.qb.DocType("Site")
		frappe.qb.into(Site).columns("name", "team", "subdomain", "status", "server", "group").insert(
			name, self.team.name, name.split(".")[0], "Active", server, group
		).run()
		return name

	def listed(self, site: str) -> list[str]:
		return [plan["name"] for plan in list_site_plans(site)["plans"]]

	def test_a_shared_server_site_gets_shared_plans_of_its_provider_only(self):
		site = self.shared_site()
		shared = self.plan_for_this_user()
		dedicated = self.plan_for_this_user(dedicated_server_plan=True)
		other_provider = self.plan_for_this_user(cloud_providers=["Hetzner"])
		self.sign_in()

		listed = self.listed(site)

		self.assertIn(shared, listed)
		self.assertNotIn(dedicated, listed)
		self.assertNotIn(other_provider, listed)

	def test_site_plans_leave_out_the_current_plan_and_downgrades_it_would_refuse(self):
		site = self.shared_site()
		current = self.plan_for_this_user(price_usd=25)
		frappe.db.set_value("Site", site, "plan", current)
		tiny = self.plan_for_this_user(price_usd=5, allow_downgrading_from_other_plan=False)
		cheaper = self.plan_for_this_user(price_usd=10)
		bigger = self.plan_for_this_user(price_usd=50, allow_downgrading_from_other_plan=False)
		self.sign_in()

		listed = self.listed(site)

		self.assertNotIn(current, listed)
		self.assertNotIn(tiny, listed)
		self.assertIn(cheaper, listed)
		# Only a downgrade needs the plan to allow it
		self.assertIn(bigger, listed)

	def test_site_plans_leave_out_plans_kept_for_other_benches(self):
		site = self.shared_site()
		kept = self.plan_for_this_user(release_groups=[create_test_release_group([create_test_app()]).name])
		self.sign_in()

		self.assertNotIn(kept, self.listed(site))

	def test_site_plans_dont_say_how_the_picker_chose_them(self):
		site = self.shared_site()
		self.plan_for_this_user()
		self.sign_in()

		for plan in list_site_plans(site)["plans"]:
			self.assertFalse(set(PICKER_FIELDS) & set(plan))

	def test_site_plans_for_another_teams_site_are_refused(self):
		other = create_test_press_admin_team()
		site = f"elsewhere-{frappe.generate_hash(length=6)}.example.com"
		create_test_site_record(site, site.split(".")[0], other.name)
		self.sign_in()

		with self.assertRaisesRegex(frappe.PermissionError, f"You don't have access to Site {site}"):
			list_site_plans(site)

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
