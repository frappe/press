# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from contextlib import contextmanager
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.api.partner import get_lead_owners
from press.press.doctype.team.test_team import create_test_press_admin_team


class TestLeadOwners(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		self.other_team = create_test_press_admin_team()
		self.create_lead(self.team)
		self.create_lead(self.other_team)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def create_lead(self, team):
		frappe.get_doc(
			{
				"doctype": "Partner Lead",
				"lead_name": "Test Lead",
				"partner_team": team.name,
				"lead_owner": team.user,
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)

	@contextmanager
	def as_partner(self):
		frappe.set_user(self.team.user)
		frappe.local.request = frappe._dict(method="POST", headers={"X-Press-Team": self.team.name})
		try:
			yield
		finally:
			del frappe.local.request
			frappe.set_user("Administrator")

	def owners(self, **kwargs) -> set[str]:
		return {owner["value"] for owner in get_lead_owners(**kwargs)}

	def test_partner_sees_only_owners_of_their_own_teams_leads(self):
		with self.as_partner():
			self.assertEqual(self.owners(), {self.team.user})

	def test_partner_cannot_request_owners_of_all_teams(self):
		with self.as_partner(), patch.object(frappe.local, "system_user", return_value=False):
			self.assertEqual(self.owners(all_teams=True), {self.team.user})

	def test_staff_can_request_owners_of_all_teams(self):
		with patch.object(frappe.local, "system_user", return_value=True):
			self.assertLessEqual({self.team.user, self.other_team.user}, self.owners(all_teams=True))
