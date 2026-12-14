# Copyright (c) 2021, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
import stripe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, now_datetime, set_request
from frappe.utils.background_jobs import get_job
from frappe.utils.verified_command import get_signed_params
from rq.timeouts import JobTimeoutException

from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.team_deletion_request.team_deletion_request import (
	DELETION_STEPS,
	MAX_FAILED_ATTEMPTS,
	TeamDeletionRequest,
	describe_active_resources,
	process_team_deletion_requests,
)
from press.utils.deleted_user import DELETED_USER, create_deleted_user
from press.utils.test import request_locally_with_host_rewrite


@patch("frappe.sendmail", new=Mock())
class TestTeamDeletionRequest(FrappeTestCase):
	def setUp(self) -> None:
		super().setUp()
		self.team = create_test_team()

	def tearDown(self) -> None:
		requests = frappe.get_all("Team Deletion Request", {"team": self.team.name}, pluck="name")
		if requests:
			for name in requests:
				if job := get_job(f"team_deletion||{name}"):
					job.cancel()
					job.delete()
			frappe.db.delete("Team Member Deletion Request", {"parent": ("in", requests)})
			frappe.db.delete("Team Deletion Request", {"name": ("in", requests)})
		frappe.db.delete("Team", {"name": self.team.name})
		super().tearDown()

	@property
	def team_deletion_request(self) -> TeamDeletionRequest:
		if not getattr(self, "_tdr", None):
			try:
				self._tdr = frappe.get_last_doc("Team Deletion Request", filters={"team": self.team.name})
			except frappe.DoesNotExistError:
				self._tdr = self.team.delete(workflow=True)
		return self._tdr

	def test_team_doc_deletion_raise(self):
		self.assertRaises(frappe.ValidationError, self.team.delete)

	def test_team_doc_deletion(self):
		self.assertIsInstance(self.team_deletion_request, TeamDeletionRequest)
		self.assertEqual(self.team_deletion_request.status, "Pending Verification")

	def test_url_for_verification(self):
		deletion_url = self.team_deletion_request.generate_url_for_confirmation()
		self.assertTrue(
			deletion_url.startswith(frappe.utils.get_url("/api/method/press.api.account.delete_team"))
		)

	def test_team_deletion_api(self):
		deletion_url = self.team_deletion_request.generate_url_for_confirmation()
		res = request_locally_with_host_rewrite(deletion_url, allow_redirects=True)
		self.assertTrue(res.ok)
		self.assertIn("Confirm deletion", res.text)
		self.team_deletion_request.reload()
		self.assertEqual(self.team_deletion_request.status, "Pending Verification")
		self.assertTrue(frappe.db.get_value("Team", self.team.name, "enabled"))


@patch("frappe.db.commit", new=Mock())
@patch("press.press.doctype.team_deletion_request.payment_erasure.get_stripe")
class TestTeamDeletionFlow(FrappeTestCase):
	def setUp(self):
		super().setUp()
		create_deleted_user()
		self.team = create_test_team()
		self.user = str(self.team.user)
		# Test users get every role, and staff accounts are never erased
		frappe.db.set_value("User", self.user, "user_type", "Website User")
		with patch("frappe.sendmail"):
			self.request: TeamDeletionRequest = self.team.delete(workflow=True)  # type: ignore[assignment]
		self.request.db_set("status", "Deletion Verified")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.request = None
		frappe.local.session_obj = None
		frappe.db.rollback()

	def add_member(self, *other_teams) -> str:
		"""A member who is not the owner, also in `other_teams`, then confirm to refresh the users."""
		member = f"{frappe.generate_hash(length=10)}@example.com"
		user = {"doctype": "User", "email": member, "first_name": "Member", "send_welcome_email": 0}
		frappe.get_doc(user).insert()
		frappe.db.set_value("User", member, "user_type", "Website User")
		for team in (self.team, *other_teams):
			team.append("team_members", {"user": member})
			team.save()
		self.request.confirm_deletion()
		return member

	def row_of(self, user: str):
		return next(row for row in self.request.users_anonymized if row.team_member == user)

	def test_request_mails_the_confirmation_link_to_the_team_owner(self, get_stripe: Mock):
		frappe.delete_doc(self.request.doctype, self.request.name, force=True)

		with patch("frappe.sendmail") as sendmail:
			self.team.delete(workflow=True)

		mail = sendmail.call_args.kwargs
		self.assertEqual(mail["recipients"], self.user)
		self.assertEqual(mail["template"], "delete_team_confirmation")
		self.assertEqual(mail["args"]["team"], self.team.team_title or self.team.name)
		self.assertIn("press.api.account.delete_team", mail["args"]["link"])

	def test_request_created_like_the_rest_api_gets_the_owner_email(self, get_stripe: Mock):
		frappe.delete_doc(self.request.doctype, self.request.name, force=True)

		with patch("frappe.sendmail") as sendmail:
			request = frappe.new_doc("Team Deletion Request", team=self.team.name).insert()

		self.assertTrue(request.name.startswith("deleted-user-"))
		self.assertEqual(sendmail.call_args.kwargs["recipients"], self.user)

	def test_request_lists_only_members_that_belong_to_no_other_team(self, get_stripe: Mock):
		self.assertEqual(self.request.pending_users, [self.user])

	def test_confirmation_enqueues_after_committing_the_access_lock(self, get_stripe: Mock):
		from press.api.account import confirm_team_deletion

		self.request.db_set("status", "Pending Verification")
		set_confirmation_request(str(self.team.name))
		commit_before_enqueue = []
		with (
			patch("frappe.db.commit") as commit,
			patch("frappe.respond_as_web_page"),
			patch.object(TeamDeletionRequest, "clear_user_sessions"),
			patch.object(TeamDeletionRequest, "enqueue_deletion") as enqueue,
		):
			enqueue.side_effect = lambda: commit_before_enqueue.append(commit.called)
			confirm_team_deletion(str(self.team.name))

		enqueue.assert_called_once()
		self.assertEqual(commit_before_enqueue, [True])
		self.assertFalse(frappe.db.get_value("User", self.user, "enabled"))
		self.assertEqual(
			frappe.db.get_value(self.request.doctype, self.request.name, "status"), "Deletion Verified"
		)

	def test_confirmation_keeps_the_lock_when_enqueue_fails(self, get_stripe: Mock):
		from press.api.account import confirm_team_deletion

		self.request.db_set("status", "Pending Verification")
		set_confirmation_request(str(self.team.name))
		with (
			patch("frappe.db.commit"),
			patch("frappe.respond_as_web_page"),
			patch("frappe.log_error") as log_error,
			patch.object(TeamDeletionRequest, "clear_user_sessions"),
			patch.object(
				TeamDeletionRequest, "enqueue_deletion", side_effect=ConnectionError("queue unavailable")
			),
		):
			confirm_team_deletion(str(self.team.name))

		log_error.assert_called_once()
		self.assertFalse(frappe.db.get_value("User", self.user, "enabled"))
		self.assertEqual(
			frappe.db.get_value(self.request.doctype, self.request.name, "status"), "Deletion Verified"
		)
		self.assertIn(self.request.name, enqueued_requests())

	def test_forged_confirmation_does_not_lock_or_enqueue(self, get_stripe: Mock):
		from press.api.account import confirm_team_deletion

		self.request.db_set("status", "Pending Verification")
		set_request(
			method="POST",
			path=f"/api/method/press.api.account.confirm_team_deletion?team={self.team.name}&_signature=forged",
		)
		with (
			patch("frappe.respond_as_web_page"),
			patch.object(TeamDeletionRequest, "enqueue_deletion") as enqueue,
		):
			confirm_team_deletion(str(self.team.name))

		enqueue.assert_not_called()
		self.assertTrue(frappe.db.get_value("User", self.user, "enabled"))
		self.assertEqual(
			frappe.db.get_value(self.request.doctype, self.request.name, "status"), "Pending Verification"
		)

	def test_confirmation_preserves_the_shared_users_session(self, get_stripe: Mock):
		from press.api.account import confirm_team_deletion

		member = self.add_member(create_test_team())
		self.request.db_set("status", "Pending Verification")
		frappe.set_user(member)
		frappe.session.sid = "shared-session"
		frappe.session.data = frappe._dict({"marker": "unchanged"})
		session = frappe.session.copy()
		session_obj = frappe.local.session_obj = object()
		set_confirmation_request(str(self.team.name))
		with (
			patch("frappe.respond_as_web_page"),
			patch.object(TeamDeletionRequest, "clear_user_sessions"),
			patch.object(TeamDeletionRequest, "enqueue_deletion"),
		):
			confirm_team_deletion(str(self.team.name))

		self.assertEqual(frappe.session, session)
		self.assertIs(frappe.local.session_obj, session_obj)
		self.assertTrue(frappe.db.get_value("User", member, "enabled"))

	def test_confirmation_does_not_restore_the_disabled_callers_session(self, get_stripe: Mock):
		from press.api.account import confirm_team_deletion

		self.request.db_set("status", "Pending Verification")
		frappe.set_user(self.user)
		frappe.local.session_obj = object()
		set_confirmation_request(str(self.team.name))
		with (
			patch("frappe.respond_as_web_page"),
			patch("frappe.local.login_manager", create=True) as login_manager,
			patch.object(TeamDeletionRequest, "clear_user_sessions"),
			patch.object(TeamDeletionRequest, "enqueue_deletion"),
		):
			confirm_team_deletion(str(self.team.name))

		self.assertIsNone(frappe.local.session_obj)
		login_manager.clear_cookies.assert_called_once()
		self.assertFalse(frappe.db.get_value("User", self.user, "enabled"))

	def test_confirmation_preserves_the_guest_session(self, get_stripe: Mock):
		from press.api.account import confirm_team_deletion

		self.request.db_set("status", "Pending Verification")
		frappe.set_user("Guest")
		frappe.session.data = frappe._dict({"marker": "unchanged"})
		session = frappe.session.copy()
		session_obj = frappe.local.session_obj = object()
		set_confirmation_request(str(self.team.name))
		with (
			patch("frappe.respond_as_web_page"),
			patch.object(TeamDeletionRequest, "clear_user_sessions"),
			patch.object(TeamDeletionRequest, "enqueue_deletion"),
		):
			confirm_team_deletion(str(self.team.name))

		self.assertEqual(frappe.session, session)
		self.assertIs(frappe.local.session_obj, session_obj)

	def test_confirmation_replay_does_not_enqueue_twice(self, get_stripe: Mock):
		from press.api.account import confirm_team_deletion

		self.request.db_set("status", "Pending Verification")
		set_confirmation_request(str(self.team.name))
		with (
			patch("frappe.respond_as_web_page") as response,
			patch.object(TeamDeletionRequest, "clear_user_sessions"),
			patch.object(TeamDeletionRequest, "enqueue_deletion") as enqueue,
		):
			confirm_team_deletion(str(self.team.name))
			confirm_team_deletion(str(self.team.name))

		enqueue.assert_called_once()
		self.assertEqual(response.call_args.args[0], "Link Expired")

	def test_confirmation_uses_the_latest_request_if_legacy_duplicates_exist(self, get_stripe: Mock):
		from press.api.account import confirm_team_deletion

		self.request.db_set("status", "Pending Verification")
		other = create_test_team()
		with patch("frappe.sendmail"):
			newer = other.delete(workflow=True)
		assert isinstance(newer, TeamDeletionRequest)
		newer.db_set(
			{"team": self.team.name, "status": "Deleted", "creation": add_to_date(now_datetime(), minutes=1)}
		)
		set_confirmation_request(str(self.team.name))
		with (
			patch("frappe.respond_as_web_page") as response,
			patch.object(TeamDeletionRequest, "enqueue_deletion") as enqueue,
		):
			confirm_team_deletion(str(self.team.name))

		enqueue.assert_not_called()
		self.assertEqual(response.call_args.args[0], "Link Expired")
		self.assertTrue(frappe.db.get_value("User", self.user, "enabled"))

	def test_confirmation_shows_validation_error_without_locking(self, get_stripe: Mock):
		from press.api.account import confirm_team_deletion

		self.request.db_set("status", "Pending Verification")
		frappe.set_user(self.user)
		frappe.session.data = frappe._dict({"marker": "unchanged"})
		session = frappe.session.copy()
		session_obj = frappe.local.session_obj = object()
		set_confirmation_request(str(self.team.name))
		with (
			patch("frappe.db.rollback") as rollback,
			patch("frappe.respond_as_web_page") as response,
			patch.object(
				TeamDeletionRequest, "confirm_deletion", side_effect=frappe.ValidationError("<invalid>")
			),
			patch.object(TeamDeletionRequest, "enqueue_deletion") as enqueue,
		):
			confirm_team_deletion(str(self.team.name))

		rollback.assert_called_once()
		enqueue.assert_not_called()
		self.assertEqual(response.call_args.kwargs["http_status_code"], 417)
		self.assertEqual(str(response.call_args.args[1]), "&lt;invalid&gt;")
		self.assertEqual(frappe.session, session)
		self.assertIs(frappe.local.session_obj, session_obj)

	def test_confirmation_disables_access_and_revokes_oauth_before_the_job(self, get_stripe: Mock):
		self.request.db_set("status", "Pending Verification")
		token = create_oauth_record("OAuth Bearer Token", self.user, "access_token")
		code = create_oauth_record("OAuth Authorization Code", self.user, "authorization_code")

		self.request.confirm_deletion()

		self.assertEqual(self.request.status, "Deletion Verified")
		self.assertTrue(self.request.team_disabled)
		self.assertFalse(frappe.db.get_value("Team", self.team.name, "enabled"))
		self.assertFalse(frappe.db.get_value("User", self.user, "enabled"))
		self.assertFalse(frappe.db.exists("OAuth Bearer Token", token))
		self.assertFalse(frappe.db.exists("OAuth Authorization Code", code))

	def test_confirmation_refreshes_members_and_keeps_shared_users_enabled(self, get_stripe: Mock):
		self.request.db_set("status", "Pending Verification")
		late_member = f"{frappe.generate_hash(length=10)}@example.com"
		frappe.get_doc(
			{"doctype": "User", "email": late_member, "first_name": "Member", "send_welcome_email": 0}
		).insert()
		frappe.db.set_value("User", late_member, "user_type", "Website User")
		shared_team = create_test_team()
		shared_user = str(shared_team.user)
		for user in (late_member, shared_user):
			self.team.append("team_members", {"user": user})
		self.team.save()

		self.request.confirm_deletion()

		self.assertIn(late_member, self.request.pending_users)
		self.assertFalse(frappe.db.get_value("User", late_member, "enabled"))
		self.assertNotIn(shared_user, self.request.pending_users)
		self.assertTrue(frappe.db.get_value("User", shared_user, "enabled"))

	def test_a_confirmed_team_cannot_be_reactivated(self, get_stripe: Mock):
		self.request.confirm_deletion()
		self.team.reload()

		with self.assertRaisesRegex(frappe.ValidationError, "marked for deletion"):
			self.team.enable_account()
		self.team.enabled = 1
		with self.assertRaisesRegex(frappe.ValidationError, "marked for deletion"):
			self.team.save()

	def test_confirmation_clears_sessions_in_all_batches(self, get_stripe: Mock):
		with (
			patch(
				"press.press.doctype.team_deletion_request.team_deletion_request.get_sessions_to_clear",
				side_effect=[["first", "second"], ["third"], []],
			),
			patch("press.press.doctype.team_deletion_request.team_deletion_request.delete_session") as delete,
		):
			self.request.clear_user_sessions()

		self.assertEqual([call.args[0] for call in delete.call_args_list], ["first", "second", "third"])

	def test_member_joining_another_team_after_confirmation_is_reenabled_and_skipped(self, get_stripe: Mock):
		member = self.add_member()
		other = create_test_team()
		other.append("team_members", {"user": member})
		other.save()

		self.request.skip_users_that_must_stay()

		self.assertEqual(self.row_of(member).deletion_status, "Skipped")
		self.assertTrue(frappe.db.get_value("User", member, "enabled"))

	def test_member_who_joins_another_team_during_erasure_needs_manual_review(self, get_stripe: Mock):
		member = self.add_member()
		self.row_of(member).db_set("erased_columns", '["tabTeam.owner"]')
		other = create_test_team()
		other.append("team_members", {"user": member})
		other.save()

		with self.assertRaisesRegex(frappe.ValidationError, "manual review is required"):
			self.request.skip_users_that_must_stay()
		self.assertFalse(frappe.db.get_value("User", member, "enabled"))

	def test_previously_disabled_member_is_not_reenabled_when_skipped(self, get_stripe: Mock):
		member = f"{frappe.generate_hash(length=10)}@example.com"
		user = {"doctype": "User", "email": member, "first_name": "Member", "send_welcome_email": 0}
		frappe.get_doc(user | {"enabled": 0}).insert()
		frappe.db.set_value("User", member, "user_type", "Website User")
		self.team.append("team_members", {"user": member})
		self.team.save()
		self.request.confirm_deletion()
		other = create_test_team()
		other.append("team_members", {"user": member})
		other.save()

		self.request.skip_users_that_must_stay()

		self.assertFalse(frappe.db.get_value("User", member, "enabled"))

	def test_owner_who_joins_another_team_after_confirmation_is_still_erased(self, get_stripe: Mock):
		self.request.confirm_deletion()
		other = create_test_team()
		other.append("team_members", {"user": self.user})
		other.save()
		self.request.users_anonymized[0].db_set("erased_columns", '["tabTeam.owner"]')

		self.request.skip_users_that_must_stay()

		self.assertEqual(self.row_of(self.user).deletion_status, "Pending")

	def test_deletion_runs_every_step_erases_the_owner_and_keeps_the_team_record(self, get_stripe: Mock):
		self.request.delete_team_data()

		self.request.reload()
		self.assertEqual(self.request.status, "Deleted")
		self.assertTrue(all(self.request.get(flag) for flag, _ in DELETION_STEPS))
		self.assertEqual(self.request.users_anonymized[0].team_member, DELETED_USER)
		self.assertFalse(frappe.db.exists("User", self.user))
		self.assertEqual(frappe.db.get_value("Team", self.team.name, ["user", "enabled"]), (DELETED_USER, 0))

	def test_deletion_retry_skips_the_steps_that_are_already_done(self, get_stripe: Mock):
		self.team.db_set("stripe_customer_id", "cus_test")
		for flag, method in DELETION_STEPS:
			if method != "erase_users":
				self.request.db_set(flag, True)

		self.request.delete_team_data()

		get_stripe.assert_not_called()
		self.assertFalse(frappe.db.exists("User", self.user))
		self.assertEqual(step_durations(self.request.name), ["erase_users"])

	def test_deletion_records_the_duration_of_each_step(self, get_stripe: Mock):
		self.request.delete_team_data()

		self.assertEqual(step_durations(self.request.name), [method for _, method in DELETION_STEPS])

	@patch("frappe.db.rollback", new=Mock())
	def test_failed_step_keeps_the_request_in_processing_with_a_comment(self, get_stripe: Mock):
		self.team.db_set("stripe_customer_id", "cus_test")
		get_stripe.return_value.error.InvalidRequestError = stripe.error.InvalidRequestError
		get_stripe.return_value.Customer.delete.side_effect = RuntimeError("stripe is down")

		with self.assertRaises(RuntimeError):
			self.request.delete_team_data()

		self.assertEqual(
			frappe.db.get_value(self.request.doctype, self.request.name, "status"), "Processing Deletion"
		)
		self.assertTrue(
			frappe.db.exists(
				"Comment", {"reference_name": self.request.name, "content": ("like", "%stripe is down%")}
			)
		)

	def test_team_named_by_email_is_renamed_to_the_request_name(self, get_stripe: Mock):
		legacy = f"legacy-{frappe.generate_hash(length=6)}@example.com"
		frappe.rename_doc("Team", self.team.name, legacy, force=True)
		self.request.reload()

		self.request.delete_team_data()

		self.assertFalse(frappe.db.exists("Team", legacy))
		self.assertTrue(frappe.db.exists("Team", self.request.name))
		self.assertEqual(
			frappe.db.get_value(self.request.doctype, self.request.name, "team"), self.request.name
		)

	def test_renaming_a_legacy_team_leaves_no_comment_with_the_owner_email(self, get_stripe: Mock):
		legacy = f"legacy-{frappe.generate_hash(length=6)}@example.com"
		frappe.rename_doc("Team", self.team.name, legacy, force=True)
		self.request.reload()

		self.request.delete_team_data()

		self.assertFalse(frappe.db.exists("Comment", {"content": ("like", f"%{legacy}%")}))

	def test_invitation_accepted_after_confirmation_does_not_add_a_member(self, get_stripe: Mock):
		from press.api.account import add_invited_member_to_team

		self.request.db_set("status", "Pending Verification")
		self.request.confirm_deletion()
		invitee = f"{frappe.generate_hash(length=10)}@example.com"
		invitation = frappe._dict(team=self.team.name, email=invitee, first_name="Invited", last_name=None)
		invitation |= {"invite_press_roles": [], "invite_role_label": None}

		with self.assertRaisesRegex(
			frappe.ValidationError, "Cannot add members to a team marked for deletion"
		):
			add_invited_member_to_team(invitation)
		self.assertFalse(frappe.db.exists("User", invitee))
		self.assertFalse(frappe.db.exists("Team Member", {"parent": self.team.name, "user": invitee}))

	def test_owner_is_still_erased_on_retry_after_the_team_owner_was_reassigned(self, get_stripe: Mock):
		self.request.confirm_deletion()
		row = self.row_of(self.user)
		row.db_set("erased_columns", '["tabTeam.user"]')
		self.team.db_set("user", DELETED_USER)

		self.request.skip_users_that_must_stay()

		self.assertEqual(row.deletion_status, "Pending")

	def test_owner_in_another_team_leaves_it_and_is_erased(self, get_stripe: Mock):
		other = create_test_team()
		other.append("team_members", {"user": self.user})
		other.save()
		role = create_press_role(other, [self.user])
		self.request.confirm_deletion()
		self.assertIn(self.user, self.request.pending_users)
		self.assertFalse(frappe.db.get_value("User", self.user, "enabled"))

		self.request.delete_team_data()

		self.assertFalse(frappe.db.exists("User", self.user))
		self.assertEqual(frappe.db.get_value("Team", other.name, "user"), other.user)
		members = frappe.get_all("Team Member", {"parent": other.name}, pluck="user")
		self.assertNotIn(self.user, members)
		self.assertNotIn(DELETED_USER, members)
		self.assertFalse(frappe.db.exists("Press Role User", {"parent": role}))

	def test_shared_member_keeps_the_account_and_leaves_the_deleted_team(self, get_stripe: Mock):
		other = create_test_team()
		other.last_used_team = self.team.name
		member = self.add_member(other)
		self.assertNotIn(member, self.request.pending_users)
		deleted_role = create_press_role(self.team, [member])
		kept_role = create_press_role(other, [member])

		self.request.delete_team_data()

		self.assertTrue(frappe.db.get_value("User", member, "enabled"))
		self.assertFalse(frappe.db.exists("Team Member", {"parent": self.team.name}))
		self.assertFalse(frappe.db.exists("Press Role User", {"parent": deleted_role}))
		self.assertTrue(frappe.db.exists("Team Member", {"parent": other.name, "user": member}))
		self.assertTrue(frappe.db.exists("Press Role User", {"parent": kept_role, "user": member}))
		self.assertIsNone(frappe.db.get_value("Team", other.name, "last_used_team"))

	def test_team_without_stripe_records_does_not_need_stripe(self, get_stripe: Mock):
		self.request.delete_team_data()

		get_stripe.assert_not_called()
		self.assertTrue(self.request.stripe_data_deleted)

	def test_stripe_customers_come_from_press_records_and_never_from_an_email_search(self, get_stripe: Mock):
		self.team.db_set("stripe_customer_id", "cus_team")
		frappe.get_doc(
			{
				"doctype": "Stripe Payment Method",
				"name": frappe.generate_hash(),
				"team": self.team.name,
				"stripe_customer_id": "cus_card",
			}
		).db_insert()

		self.request.delete_team_data()

		deleted = {call.args[0] for call in get_stripe.return_value.Customer.delete.call_args_list}
		self.assertEqual(deleted, {"cus_team", "cus_card"})
		get_stripe.return_value.Customer.list.assert_not_called()

	@patch("frappe.db.rollback", new=Mock())
	def test_request_stops_after_the_last_allowed_failed_attempt(self, get_stripe: Mock):
		self.team.db_set("stripe_customer_id", "cus_test")
		get_stripe.return_value.error.InvalidRequestError = stripe.error.InvalidRequestError
		get_stripe.return_value.Customer.delete.side_effect = RuntimeError("stripe is down")

		for _ in range(MAX_FAILED_ATTEMPTS):
			with self.assertRaises(RuntimeError):
				self.request.delete_team_data()

		self.request.reload()
		self.assertEqual((self.request.status, self.request.failed_attempts), ("Failed", MAX_FAILED_ATTEMPTS))
		self.assertNotIn(self.request.name, enqueued_requests())

	@patch.object(TeamDeletionRequest, "enqueue_deletion")
	def test_retry_puts_a_failed_request_back_in_the_queue(self, enqueue_deletion: Mock, get_stripe: Mock):
		self.request.db_set({"status": "Failed", "failed_attempts": MAX_FAILED_ATTEMPTS})

		self.request.retry_deletion()

		self.request.reload()
		self.assertEqual((self.request.status, self.request.failed_attempts), ("Processing Deletion", 0))
		enqueue_deletion.assert_called_once_with(enqueue_after_commit=True)

	def test_unconfirmed_request_cannot_be_retried_or_processed(self, get_stripe: Mock):
		self.request.db_set("status", "Pending Verification")
		with self.assertRaisesRegex(frappe.ValidationError, "Only a failed deletion request"):
			self.request.retry_deletion()
		with self.assertRaisesRegex(frappe.ValidationError, "Only a confirmed deletion request"):
			self.request.delete_team_data()
		self.assertTrue(frappe.db.get_value("User", self.user, "enabled"))

	@patch.object(TeamDeletionRequest, "disable_team", new=Mock(side_effect=JobTimeoutException))
	def test_timeout_is_not_counted_as_a_failed_attempt(self, get_stripe: Mock):
		with self.assertRaises(JobTimeoutException):
			self.request.delete_team_data()

		self.assertEqual(frappe.db.get_value(self.request.doctype, self.request.name, "failed_attempts"), 0)

	def test_scheduler_enqueues_verified_requests_one_job_each(self, get_stripe: Mock):
		self.assertEqual(enqueued_requests().count(self.request.name), 1)


def step_durations(request: str) -> list[str]:
	"""The steps that recorded their duration on the request, in the order they ran."""
	filters = {"parent": request, "step": ("not like", "erase_users: %")}
	return frappe.get_all("Team Deletion Step Timing", filters, pluck="step", order_by="idx asc")


def set_confirmation_request(team: str):
	query = get_signed_params({"team": team})
	set_request(method="POST", path=f"/api/method/press.api.account.confirm_team_deletion?{query}")


def create_press_role(team, users: list[str]) -> str:
	role = {"doctype": "Press Role", "title": frappe.generate_hash(length=8), "team": team.name}
	role["users"] = [{"user": user} for user in users]
	return frappe.get_doc(role).insert(ignore_permissions=True).name


def create_oauth_record(doctype: str, user: str, token_field: str) -> str:
	token = frappe.generate_hash(length=24)
	frappe.get_doc({"doctype": doctype, "user": user, token_field: token}).db_insert()
	return token


def enqueued_requests() -> list[str]:
	"""Names of the requests that the scheduler enqueues. Other requests on the site can be in the list."""
	with patch.object(TeamDeletionRequest, "enqueue_deletion", autospec=True) as enqueue_deletion:
		process_team_deletion_requests()
	return [call.args[0].name for call in enqueue_deletion.call_args_list]


@patch("frappe.sendmail", new=Mock())
class TestActiveResourcesBlockDeletion(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_team()

	def tearDown(self):
		frappe.db.rollback()

	def test_request_for_a_team_with_active_sites_and_servers_asks_to_move_or_drop_them(self):
		from press.press.doctype.server.test_server import create_test_server
		from press.press.doctype.site.test_site import create_test_site

		create_test_site(team=self.team.name)
		create_test_site(team=self.team.name)
		create_test_server(team=self.team.name)

		message = "This team has 2 active sites and 1 active server. Move them to another team or drop them"
		with self.assertRaisesRegex(frappe.ValidationError, message):
			self.team.delete(workflow=True)

	def test_archived_sites_and_servers_do_not_block_deletion(self):
		from press.press.doctype.server.test_server import create_test_server
		from press.press.doctype.site.test_site import create_test_site

		site = create_test_site(team=self.team.name)
		server = create_test_server(team=self.team.name)
		frappe.db.set_value("Site", site.name, "status", "Archived")
		frappe.db.set_value("Server", server.name, "status", "Archived")

		self.assertEqual(describe_active_resources(str(self.team.name)), "")
		self.assertEqual(self.team.delete(workflow=True).status, "Pending Verification")


class TestDeletionConfirmationEmail(FrappeTestCase):
	def test_email_names_the_team_links_the_confirmation_and_warns_it_cannot_be_undone(self):
		link = "https://example.com/api/method/press.api.account.delete_team?team=t1"
		html = frappe.render_template(
			"templates/emails/delete_team_confirmation.html", {"team": "Acme Inc", "link": link}
		)

		self.assertIn("<b>Acme Inc</b>", html)
		self.assertIn(f'href="{link}"', html)
		self.assertIn("This cannot be undone.", html)
