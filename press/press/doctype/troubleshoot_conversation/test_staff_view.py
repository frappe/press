# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from press.api.tests.test_troubleshoot import enable_troubleshoot, sign_in
from press.api.troubleshoot import get_conversation, save_feedback
from press.press.doctype.team.test_team import create_test_press_admin_team, create_test_team
from press.press.doctype.troubleshoot_conversation.test_troubleshoot_conversation import QUESTION
from press.press.doctype.troubleshoot_conversation.troubleshoot_conversation import TroubleshootConversation
from press.tests.test_staff_role_scopes import create_staff_user


class TestStaffView(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_team()
		enable_troubleshoot(self.team.name)
		self.conversation = TroubleshootConversation(
			{
				"doctype": "Troubleshoot Conversation",
				"team": self.team.name,
				"user": self.team.user,
				"provider": "OpenAI",
			}
		).insert(ignore_permissions=True)
		self.conversation.add_message(QUESTION)
		# Staff may have any team picked in the dashboard
		self.elsewhere = create_test_team().name

	def tearDown(self):
		frappe.flags.in_team_context = False
		if hasattr(frappe.local, "request"):
			del frappe.local.request
		frappe.set_user("Administrator")
		frappe.cache.delete_keys("troubleshoot-staff-view:")
		frappe.db.rollback()

	def sign_in_staff(self, staff: str, team: str):
		"""As a request does: a staff member's session says they're a System User."""
		sign_in(staff, team)
		frappe.session.data.user_type = "System User"

	def views_logged(self, user: str) -> int:
		filters = {
			"user": user,
			"reference_document": self.conversation.name,
			"method": "Troubleshoot staff view",
		}
		return frappe.db.count("Access Log", filters)

	def test_a_support_engineer_reads_a_customers_chat_read_only_from_any_team(self):
		staff = create_staff_user("Press Support Engineer")
		self.sign_in_staff(staff, self.elsewhere)

		view = get_conversation(self.conversation.name)

		self.assertTrue(view["read_only"])
		self.assertEqual(view["owner"], self.team.user)
		self.assertEqual(view["messages"], [{"role": "user", "content": QUESTION["content"]}])

	def test_each_staff_view_is_logged_once_an_hour(self):
		staff = create_staff_user("Press Support Engineer")
		self.sign_in_staff(staff, self.elsewhere)

		get_conversation(self.conversation.name)
		get_conversation(self.conversation.name)

		self.assertEqual(self.views_logged(staff), 1)

	def test_staff_cant_change_a_customers_chat(self):
		staff = create_staff_user("Press Support Engineer")
		self.sign_in_staff(staff, self.team.name)

		with self.assertRaisesRegex(frappe.PermissionError, "Not permitted"):
			save_feedback(self.conversation.name, "Looks fine")

	def test_press_support_l1_cant_read_a_customers_chat(self):
		staff = create_staff_user("Press Support L1")
		self.sign_in_staff(staff, self.elsewhere)

		with self.assertRaisesRegex(frappe.PermissionError, "Not permitted"):
			get_conversation(self.conversation.name)
		self.assertEqual(self.views_logged(staff), 0)

	def test_another_member_of_the_team_cant_read_the_chat(self):
		# A plain customer: create_test_team's user has every role, Desk ones too
		member = create_test_press_admin_team().user
		# enable_troubleshoot changed the team after setUp loaded it
		self.team.reload()
		self.team.append("team_members", {"user": member})
		self.team.save(ignore_permissions=True)
		sign_in(member, self.team.name)

		with self.assertRaisesRegex(frappe.PermissionError, "Not permitted"):
			get_conversation(self.conversation.name)

	def test_the_owner_still_gets_their_chat_to_write_in(self):
		sign_in(self.team.user, self.team.name)

		view = get_conversation(self.conversation.name)

		self.assertFalse(view["read_only"])
		self.assertIsNone(view["owner"])
