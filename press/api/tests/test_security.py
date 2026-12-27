# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, now_datetime

from press.access.test_employee_consent import create_test_employee
from press.api.security import get_overview
from press.press.doctype.press_role.test_press_role import create_permission_role, create_user
from press.press.doctype.press_webhook.test_press_webhook import create_test_webhook
from press.press.doctype.server.test_server import create_test_server
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.site_activity.site_activity import log_site_activity
from press.press.doctype.team.test_team import as_member, create_test_press_admin_team
from press.press.doctype.user_2fa.test_user_2fa import create_test_user_2fa


class TestSecurityOverview(FrappeTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.set_single_value("Press Settings", "show_security_page", 1)
		self.team = create_test_press_admin_team()
		self.member = create_user(f"{frappe.generate_hash(length=8)}@example.com").name
		self.team.append("team_members", {"user": self.member})
		self.team.save()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def get_overview(self, user: str | None = None) -> dict:
		with as_member(user or self.team.user, self.team.name):
			return get_overview()

	def get_steps(self, user: str | None = None) -> dict[str, str]:
		return {step["title"]: step["target"] for step in self.get_overview(user)["steps"]}

	def test_customers_cannot_open_the_page_while_the_setting_is_off(self):
		frappe.db.set_single_value("Press Settings", "show_security_page", 0)
		with self.assertRaisesRegex(frappe.PermissionError, "permission to see the security page"):
			self.get_overview()

	def test_employee_switched_into_the_team_cannot_open_the_page(self):
		employee = create_test_employee("Press Marketplace Manager").user
		with (
			as_member(employee, self.team.name),
			self.assertRaisesRegex(frappe.PermissionError, "permission to see the security page"),
		):
			frappe.session.data.user_type = "System User"
			get_overview()

	def test_members_without_2fa_are_a_step_until_the_team_enforces_it(self):
		title = "1 team member does not use two-factor login"
		self.assertEqual(self.get_steps()[title], "/settings/team")

		self.team.db_set("enforce_2fa", 1)
		self.assertNotIn(title, self.get_steps())

	def test_step_for_own_2fa_goes_away_when_it_is_on(self):
		title = "You don't use two-factor login"
		self.assertEqual(self.get_steps()[title], "/settings/profile")

		create_test_user_2fa(self.team.user)
		self.assertNotIn(title, self.get_steps())

	def test_restricted_member_sees_only_permitted_sites_and_no_people_or_access(self):
		permitted = create_test_site(team=self.team.name).name
		hidden = create_test_site(team=self.team.name).name
		for site in (permitted, hidden):
			log_site_activity(site, "Login as Administrator", reason="Test")
		role = create_permission_role(self.team.name)
		role.add_user(self.member)
		role.add_resource([{"document_type": "Site", "document_name": permitted}])

		overview = self.get_overview(self.member)

		self.assertEqual([site.name for site in overview["sites"]], [permitted])
		self.assertEqual([event["site"] for event in overview["activity"]], [permitted])
		self.assertNotIn("people", overview)
		self.assertNotIn("access", overview)

	def test_only_sites_of_the_team_are_listed(self):
		site = create_test_site(team=self.team.name).name
		create_test_site()
		self.assertEqual([row.name for row in self.get_overview()["sites"]], [site])

	def test_site_on_an_unsupported_version_is_a_step_that_opens_the_site(self):
		site = create_test_site(team=self.team.name)
		version = frappe.db.get_value("Release Group", site.group, "version")
		frappe.db.set_value("Frappe Version", version, "status", "End of Life")

		self.assertEqual(self.get_steps()["1 site runs an unsupported Frappe version"], f"/sites/{site.name}")

	def test_servers_without_a_firewall_point_to_the_list_of_servers(self):
		for _ in range(2):
			create_test_server(team=self.team.name)
		create_test_server(team=self.team.name, public=True)

		self.assertEqual(self.get_steps()["2 servers have their firewall off"], "#servers")

	def test_only_the_host_of_a_webhook_is_sent(self):
		webhook = create_test_webhook(self.team.name, "http://example.com/hooks/secret-path")
		webhook.db_set("enabled", 1)

		overview = self.get_overview()

		self.assertEqual(overview["access"]["webhooks"], [{"host": "example.com", "is_encrypted": False}])
		self.assertNotIn("secret-path", str(overview))
		self.assertIn("1 webhook uses http instead of https", self.get_steps())

	def test_only_support_access_that_has_not_ended_is_listed(self):
		site = create_test_site(team=self.team.name).name
		open_request = self.create_support_access(site, hours=2)
		self.create_support_access(site, hours=-2)

		overview = self.get_overview()

		self.assertEqual([row["name"] for row in overview["access"]["support"]], [open_request])
		self.assertEqual(len(overview["activity"]), 2)

	def create_support_access(self, site: str, hours: int) -> str:
		access = frappe.get_doc(
			{
				"doctype": "Support Access",
				"requested_by": "Administrator",
				"target_team": self.team.name,
				"allowed_for": "3",
				"resources": [{"document_type": "Site", "document_name": site}],
			}
		)
		# Requests are accepted from an email or the dashboard, which this test skips
		access.db_insert()
		for resource in access.resources:
			resource.db_insert()
		ends_on = add_to_date(now_datetime(), hours=hours)
		access.db_set({"status": "Accepted", "access_allowed_till": ends_on})
		return access.name
