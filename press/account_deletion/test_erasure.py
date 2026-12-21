# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json
from unittest.mock import Mock, call, patch

import frappe

from press.account_deletion import erasure
from press.account_deletion.access import is_team_marked_for_deletion
from press.account_deletion.erasure import FAILURE_COMMENT, MAX_FAILURES, erase, retry_erasures
from press.account_deletion.request import PressPersonalDataDeletionRequest
from press.account_deletion.test_confirmation import DeletionRequestTestCase
from press.account_deletion.user_erasure import Column, UserErasure
from press.press.doctype.team.test_team import create_test_team
from press.utils.deleted_user import DELETED_USER, REDACTED


@patch("frappe.db.commit", new=Mock())
class TestErasure(DeletionRequestTestCase):
	def erase(self) -> Mock:
		with patch("frappe.sendmail") as sendmail:
			erase(str(self.request.name))
		return sendmail

	def confirm_and_erase(self) -> Mock:
		self.confirm()
		return self.erase()

	def fail_at(self, target: object, method: str):
		with (
			patch.object(target, method, side_effect=Exception("boom")),
			patch("frappe.db.rollback"),
			patch("frappe.log_error"),
		):
			return self.erase()

	def last_comment(self) -> str:
		filters = {"reference_doctype": self.request.doctype, "reference_name": self.request.name}
		return frappe.get_last_doc("Comment", filters=filters).content

	def add_member(self, team, user: str):
		team.append("team_members", {"user": user})
		team.save(ignore_permissions=True)

	def steps(self) -> dict[str, str]:
		rows = frappe.get_all(
			"Personal Data Deletion Step",
			{"parent": self.request.name},
			["document_type", "status"],
			order_by="idx",
		)
		return {row.document_type: row.status for row in rows}

	def create_version(self, doctype: str, name: str, data: dict) -> str:
		version = {"doctype": "Version", "ref_doctype": doctype, "docname": name, "data": json.dumps(data)}
		return str(frappe.get_doc(version).insert().name)

	def create_account_request(self, **values) -> str:
		request = frappe.get_doc({"doctype": "Account Request", **values})
		request.db_insert()
		return str(request.name)

	def test_member_deletion_removes_the_user_from_teams_and_mails_them(self):
		team = create_test_team()
		self.add_member(team, self.email)

		sendmail = self.confirm_and_erase()

		self.assertEqual(self.status(), "Deleted")
		self.assertFalse(frappe.db.exists("User", self.email))
		self.assertFalse(frappe.db.exists("Team Member", {"user": self.email}))
		self.assertEqual(frappe.db.get_value("Team", team.name, ["user", "enabled"]), (team.user, 1))
		self.assertEqual(sendmail.call_args.kwargs["recipients"], self.email)
		self.assertEqual(sendmail.call_args.kwargs["template"], "account_deletion_complete")
		self.assertEqual(sendmail.call_args.kwargs["args"], {"account": True})
		self.assertEqual(
			frappe.db.get_value(self.request.doctype, self.request.name, "email"), self.request.name
		)

	def test_owner_deletion_disables_and_redacts_the_team_and_removes_its_members(self):
		team = create_test_team(email=self.email)
		team.db_set({"billing_name": "Jane Corp Pvt Ltd", "team_title": "Jane's team"})
		member = create_test_team().user
		self.add_member(team, str(member))

		self.confirm_and_erase()

		self.assertEqual(self.status(), "Deleted")
		self.assertFalse(frappe.db.exists("User", self.email))
		fields = ["user", "enabled", "billing_name", "team_title"]
		self.assertEqual(frappe.db.get_value("Team", team.name, fields), (DELETED_USER, 0, None, None))
		self.assertFalse(frappe.db.exists("Team Member", {"parent": team.name}))
		self.assertEqual(frappe.db.get_value("User", member, "enabled"), 1)
		self.assertTrue(is_team_marked_for_deletion(str(team.name)))

	def test_legacy_team_named_by_the_owner_email_gets_the_request_name(self):
		team = create_test_team(email=self.email)
		frappe.rename_doc("Team", str(team.name), self.email, force=True, show_alert=False)

		self.confirm_and_erase()

		self.assertFalse(frappe.db.exists("Team", self.email))
		self.assertEqual(frappe.db.get_value("Team", self.request.name, "user"), DELETED_USER)
		comments = {"reference_doctype": "Team", "reference_name": self.request.name, "comment_type": "Edit"}
		self.assertFalse(frappe.db.exists("Comment", comments))

	def test_confirmed_team_takes_no_new_members(self):
		team = create_test_team(email=self.email)
		self.confirm()

		self.assertTrue(is_team_marked_for_deletion(str(team.name)))
		with self.assertRaises(frappe.ValidationError):
			team.create_user_for_member(email=f"{frappe.generate_hash(length=10)}@example.com")

	def test_large_tables_are_erased_in_each_team_of_the_user(self):
		scoped = {team: Column("tabLarge", "owner", team=team) for team in ("t1", "t2")}
		with (
			patch(
				"press.account_deletion.user_erasure.get_columns", return_value=[Column("tabSmall", "owner")]
			),
			patch(
				"press.account_deletion.user_erasure.get_audit_columns",
				side_effect=lambda team: [Column("tabSmall", "owner"), scoped[team]],
			),
		):
			columns = UserErasure(self.email, ["t1", "t2"]).get_columns()

		self.assertEqual(columns, [Column("tabSmall", "owner"), scoped["t1"], scoped["t2"]])

	def test_request_without_an_account_is_done_and_says_so(self):
		frappe.db.delete("User", {"name": self.email})

		sendmail = self.confirm_and_erase()

		self.assertEqual(self.status(), "Deleted")
		self.assertEqual(sendmail.call_args.kwargs["args"], {"account": False})

	def test_deletion_redacts_the_signup_of_the_owner_and_its_change_history(self):
		create_test_team(email=self.email)
		signup = frappe.get_last_doc("Account Request", {"email": self.email})
		# A legacy team carries the owner's email as its name
		signup.db_set("team", self.email)
		version = self.create_version("Account Request", str(signup.name), {"team": self.email})
		other = self.create_account_request(email=f"{frappe.generate_hash(length=10)}@example.com")

		self.confirm_and_erase()

		self.assertEqual(
			frappe.db.get_value("Account Request", signup.name, ["email", "team"]), (DELETED_USER, None)
		)
		self.assertFalse(frappe.db.exists("Version", version))
		self.assertNotEqual(frappe.db.get_value("Account Request", other, "email"), DELETED_USER)

	def test_deletion_keeps_the_invitee_of_an_invitation_and_revokes_its_key(self):
		invitee = f"{frappe.generate_hash(length=10)}@example.com"
		invitation = self.create_account_request(email=invitee, invited_by=self.email, request_key="key")

		self.confirm_and_erase()

		values = frappe.db.get_value("Account Request", invitation, ["email", "invited_by", "request_key"])
		self.assertEqual(values, (invitee, None, None))

	def test_deletion_redacts_the_email_in_payment_disputes(self):
		dispute = frappe.get_doc({"doctype": "Payment Dispute", "email": self.email})
		dispute.db_insert()

		self.confirm_and_erase()

		self.assertEqual(frappe.db.get_value("Payment Dispute", dispute.name, "email"), DELETED_USER)

	def test_deletion_erases_the_history_of_owned_teams_and_redacts_member_teams_only(self):
		owned, member, other = create_test_team(email=self.email), create_test_team(), create_test_team()
		self.add_member(member, self.email)
		added = {"added": [["team_members", {"user": self.email}]]}
		versions = {
			team.name: self.create_version("Team", str(team.name), added) for team in (owned, member, other)
		}

		self.confirm_and_erase()

		self.assertFalse(frappe.db.exists("Version", versions[owned.name]))
		self.assertNotIn(self.email, str(frappe.db.get_value("Version", versions[member.name], "data")))
		self.assertIn(self.email, str(frappe.db.get_value("Version", versions[other.name], "data")))

	def test_job_keeps_the_account_if_the_team_cannot_be_disabled(self):
		team = create_test_team(email=self.email)
		self.confirm()

		with (
			patch("press.press.doctype.team.team.has_unsettled_invoices", return_value=True),
			patch("frappe.db.rollback"),
			patch("frappe.log_error"),
		):
			self.erase()

		self.assertEqual(self.status(), "Pending Approval")
		self.assertEqual(self.last_comment(), FAILURE_COMMENT)
		self.assertTrue(frappe.db.exists("User", self.email))
		self.assertEqual(frappe.db.get_value("Team", team.name, "enabled"), 1)

	def test_job_catches_a_site_created_while_the_team_was_disabled(self):
		team = create_test_team(email=self.email)
		self.confirm()
		checks = Mock(side_effect=["", "1 active site"])

		with (
			patch("press.account_deletion.owned_teams.describe_active_resources", checks),
			patch("frappe.db.rollback"),
			patch("frappe.log_error"),
		):
			self.erase()

		self.assertEqual(self.status(), "Pending Approval")
		self.assertTrue(frappe.db.exists("User", self.email))
		self.assertEqual(frappe.db.get_value("Team", team.name, "enabled"), 0)

	def test_job_keeps_the_account_if_resources_became_active_after_confirming(self):
		team = create_test_team(email=self.email)
		self.confirm()

		with self.active_resources(), patch("frappe.db.rollback"), patch("frappe.log_error"):
			sendmail = self.erase()

		self.assertEqual(self.status(), "Pending Approval")
		self.assertEqual(self.last_comment(), FAILURE_COMMENT)
		self.assertTrue(frappe.db.exists("User", self.email))
		self.assertEqual(frappe.db.get_value("Team", team.name, "enabled"), 1)
		sendmail.assert_not_called()

	def test_staff_account_is_deleted(self):
		frappe.db.set_value("User", self.email, "user_type", "System User")

		self.confirm_and_erase()

		self.assertEqual(self.status(), "Deleted")
		self.assertFalse(frappe.db.exists("User", self.email))

	def test_retry_erases_in_the_teams_that_a_failed_run_left(self):
		team = create_test_team()
		self.add_member(team, self.email)
		self.assertEqual(erasure.get_teams(self.request), [team.name])

		frappe.db.delete("Team Member", {"user": self.email})

		self.assertEqual(erasure.get_teams(self.request), [team.name])

	def test_failed_deletion_waits_for_staff(self):
		self.confirm()

		with (
			patch.object(erasure, "erase_user", side_effect=Exception("boom")),
			patch("frappe.db.rollback"),
			patch("frappe.log_error") as log_error,
		):
			sendmail = self.erase()

		self.assertEqual(self.status(), "Pending Approval")
		self.assertEqual(self.last_comment(), FAILURE_COMMENT)
		log_error.assert_called_once()
		sendmail.assert_not_called()

	def test_deletion_records_each_step_and_only_the_replacement_values(self):
		create_test_team(email=self.email)

		self.confirm_and_erase()

		self.assertEqual(len(self.steps()), 7)
		self.assertEqual(set(self.steps().values()), {"Deleted"})
		matrix = str(frappe.db.get_value(self.request.doctype, self.request.name, "anonymization_matrix"))
		self.assertEqual(json.loads(matrix), {"Email": DELETED_USER, "Name": REDACTED})

	def test_failed_deletion_shows_the_step_where_it_stopped(self):
		create_test_team(email=self.email)
		self.confirm()

		self.fail_at(UserErasure, "erase")

		steps = self.steps()
		self.assertEqual(self.status(), "Pending Approval")
		self.assertEqual(steps.pop("User Erased"), "Pending")
		self.assertEqual(steps.pop("Legacy Team Renamed"), "Pending")
		self.assertEqual(set(steps.values()), {"Deleted"})

	def test_retry_skips_the_steps_that_the_failed_run_completed(self):
		create_test_team(email=self.email)
		self.confirm()
		self.fail_at(UserErasure, "erase")

		with patch("press.account_deletion.owned_teams.TeamRedaction") as redaction:
			self.erase()

		redaction.assert_not_called()
		self.assertEqual(self.status(), "Deleted")
		self.assertEqual(len(self.steps()), 7)
		self.assertEqual(set(self.steps().values()), {"Deleted"})

	def test_retry_after_the_user_erasure_completes_the_later_steps(self):
		team = create_test_team(email=self.email)
		frappe.rename_doc("Team", str(team.name), self.email, force=True, show_alert=False)
		self.confirm()
		self.fail_at(erasure, "rename_legacy_team")
		self.assertFalse(frappe.db.exists("User", self.email))

		sendmail = self.erase()

		self.assertEqual(self.status(), "Deleted")
		self.assertFalse(frappe.db.exists("Team", self.email))
		self.assertEqual(sendmail.call_args.kwargs["args"], {"account": True})

	def test_owned_team_without_a_member_row_is_one_of_the_teams_of_the_user(self):
		team = create_test_team(email=self.email)
		frappe.db.delete("Team Member", {"parent": team.name})

		self.assertEqual(erasure.get_teams(self.request), [team.name])

	def test_deletion_removes_the_record_of_the_teams_whose_names_can_be_emails(self):
		create_test_team(email=self.email)

		self.confirm_and_erase()

		filters = {"reference_name": self.request.name, "content": ("like", f"{erasure.TEAMS_COMMENT}%")}
		self.assertFalse(frappe.db.exists("Comment", filters))

	def test_failed_mail_keeps_the_request_and_its_email_for_a_retry(self):
		self.confirm()

		self.fail_at(PressPersonalDataDeletionRequest, "notify_user_after_deletion")

		self.assertEqual(self.status(), "Pending Approval")
		self.assertEqual(frappe.db.get_value(self.request.doctype, self.request.name, "email"), self.email)
		self.erase()
		self.assertEqual(self.status(), "Deleted")

	def test_hourly_retry_stops_after_the_last_allowed_failure(self):
		self.confirm()
		with patch.object(erasure, "enqueue_erasure") as enqueue:
			retry_erasures()
		self.assertIn(call(self.request.name), enqueue.call_args_list)

		for _ in range(MAX_FAILURES):
			self.request.add_comment("Comment", FAILURE_COMMENT)
		with patch.object(erasure, "enqueue_erasure") as enqueue:
			retry_erasures()

		self.assertNotIn(call(self.request.name), enqueue.call_args_list)
