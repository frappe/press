# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, call, patch

import frappe

from press.account_deletion import erasure
from press.account_deletion.erasure import erase
from press.account_deletion.members import TeamMembers
from press.account_deletion.user_erasure import UserErasure
from press.press.doctype.account_deletion_request.test_account_deletion_request import (
	DeletionRequestTestCase,
)
from press.press.doctype.team.test_team import create_test_team

DOCTYPE = "Account Deletion Request"


@patch("frappe.db.commit", new=Mock())
class TestTeamMembers(DeletionRequestTestCase):
	"""The owner deletes their account. A member of their teams in no other team loses their account."""

	def setUp(self):
		super().setUp()
		self.team = create_test_team(email=self.email)
		self.member = create_user()
		add_member(self.team, self.member)

	def erase(self, name: str | None = None) -> tuple[Mock, Mock]:
		with patch("frappe.sendmail") as sendmail, patch.object(erasure, "enqueue_erasure") as enqueue:
			erase(name or str(self.request.name))
		return sendmail, enqueue

	def start_and_erase(self) -> tuple[Mock, Mock]:
		self.start()
		return self.erase()

	def member_request(self) -> str | None:
		return frappe.db.get_value(DOCTYPE, {"email": self.member, "deleted_with": self.request.name})

	def test_member_in_no_other_team_gets_a_linked_request_and_is_disabled(self):
		_, enqueue = self.start_and_erase()

		name = self.member_request()
		values = frappe.db.get_value(DOCTYPE, name, ["status", "teams", "verification"], as_dict=True)
		self.assertEqual((values.status, values.teams), ("Confirmed", self.team.name))
		self.assertNotIn(self.email, values.verification)
		self.assertEqual(frappe.db.get_value("User", self.member, "enabled"), 0)
		enqueue.assert_called_once_with(name, enqueue_after_commit=True)
		self.assertIsNone(frappe.db.get_value(DOCTYPE, self.request.name, "members"))

	def test_member_request_erases_the_member_without_an_email(self):
		self.start_and_erase()
		name = self.member_request()

		sendmail, _ = self.erase(name)

		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "status"), "Deleted")
		self.assertFalse(frappe.db.exists("User", self.member))
		sendmail.assert_not_called()

	def test_staff_member_in_no_other_team_is_deleted_too(self):
		frappe.db.set_value("User", self.member, "user_type", "System User")

		self.start_and_erase()

		self.assertTrue(self.member_request())

	def test_member_of_another_team_keeps_the_account(self):
		add_member(create_test_team(), self.member)

		_, enqueue = self.start_and_erase()

		self.assertIsNone(self.member_request())
		self.assertEqual(frappe.db.get_value("User", self.member, "enabled"), 1)
		self.assertNotIn(self.member, str(enqueue.call_args_list))

	def test_retry_finds_the_members_that_the_failed_run_removed(self):
		self.start()
		with (
			patch.object(UserErasure, "erase", side_effect=Exception("boom")),
			patch("frappe.db.rollback"),
			patch("frappe.log_error"),
		):
			self.erase()
		self.assertFalse(frappe.db.exists("Team Member", {"parent": self.team.name}))

		self.erase()

		self.assertTrue(self.member_request())

	def test_retry_before_the_erasure_forgets_a_member_who_left(self):
		self.start()
		with (
			patch.object(erasure.OwnedTeams, "erase", side_effect=Exception("boom")),
			patch("frappe.db.rollback"),
			patch("frappe.log_error"),
		):
			self.erase()
		frappe.db.delete("Team Member", {"parent": self.team.name, "user": self.member})

		self.erase()

		self.assertIsNone(self.member_request())
		self.assertEqual(frappe.db.get_value("User", self.member, "enabled"), 1)

	def test_second_run_of_the_step_makes_no_second_request(self):
		self.start_and_erase()
		self.request.reload()
		frappe.db.set_value(DOCTYPE, self.request.name, "members", f"{self.team.name} {self.member}")
		self.request.reload()

		self.assertEqual(TeamMembers(self.request).delete_accounts(), [])

	def test_member_of_a_legacy_team_gets_the_new_team_name(self):
		frappe.rename_doc("Team", str(self.team.name), self.email, force=True, show_alert=False)

		_, enqueue = self.start_and_erase()

		name = self.member_request()
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "teams"), self.request.name)
		self.assertIn(call(name, enqueue_after_commit=True), enqueue.call_args_list)


def create_user() -> str:
	email = f"{frappe.generate_hash(length=10)}@example.com"
	user = {"doctype": "User", "email": email, "first_name": "Member", "send_welcome_email": 0}
	frappe.get_doc({**user, "user_type": "Website User"}).insert(ignore_permissions=True)
	return email


def add_member(team, user: str):
	team.append("team_members", {"user": user})
	team.save(ignore_permissions=True)
