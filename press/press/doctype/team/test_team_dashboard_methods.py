# Copyright (c) 2026, Frappe and Contributors
# See license.txt
"""Team methods called the way the dashboard calls them, through `run_doc_method`."""

from unittest.mock import Mock, patch

import frappe
from frappe.tests.ui_test_helpers import create_test_user
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.team.test_team import create_test_press_admin_team
from press.utils.test import call_from_dashboard


def add_plain_member(team) -> str:
	"""A member of `team` with no admin role, the way an accepted invite leaves them."""
	email = frappe.mock("email")
	create_test_user(email)
	user = frappe.get_doc("User", email)
	user.remove_roles(*frappe.get_all("Role", pluck="name"))
	user.add_roles("Press User")
	team.append("team_members", {"user": email})
	team.save()
	return email


@patch("frappe.sendmail", new=Mock())
class TestTeamDashboardMethods(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		self.member = add_plain_member(self.team)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def call(self, method: str, args: dict | None = None, user: str | None = None):
		return call_from_dashboard(self.team, "Team", self.team.name, method, args, user=user)

	def members(self) -> list[str]:
		return frappe.get_all("Team Member", {"parent": self.team.name, "parenttype": "Team"}, pluck="user")

	def test_owner_removes_a_member(self):
		self.call("remove_team_member", {"member": self.member})

		self.assertNotIn(self.member, self.members())

	def test_owner_invites_a_member(self):
		self.call("invite_team_member", {"email": "new-member@example.com"})

		self.assertTrue(
			frappe.db.exists("Account Request", {"team": self.team.name, "email": "new-member@example.com"})
		)

	def test_cancel_invitation_without_an_invitation_names_the_email(self):
		with self.assertRaisesRegex(
			frappe.ValidationError, "No pending invitation found for nobody@example.com"
		):
			self.call("cancel_invitation", {"email": "nobody@example.com"})

	def test_cancel_invitation_expires_the_invitation(self):
		self.call("invite_team_member", {"email": "new-member@example.com"})

		self.call("cancel_invitation", {"email": "new-member@example.com"})

		self.assertFalse(
			frappe.db.get_value(
				"Account Request", {"team": self.team.name, "email": "new-member@example.com"}, "request_key"
			)
		)

	def test_communication_infos_are_saved(self):
		values = [{"channel": "Email", "type": "Billing", "value": "billing@example.com"}]

		self.call("update_communication_infos", {"values": values})

		self.assertEqual(
			frappe.db.get_value(
				"Communication Info", {"parenttype": "Team", "parent": self.team.name}, "value"
			),
			"billing@example.com",
		)
