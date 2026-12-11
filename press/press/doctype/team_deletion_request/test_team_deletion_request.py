# Copyright (c) 2021, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
import stripe
from frappe.tests.utils import FrappeTestCase
from rq.timeouts import JobTimeoutException

from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.team_deletion_request.team_deletion_request import (
	DELETION_STEPS,
	MAX_FAILED_ATTEMPTS,
	TeamDeletionRequest,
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
		super().tearDown()
		frappe.db.delete("Team", {"name": self.team.name})
		frappe.db.truncate("Team Deletion Request")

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
		# TODO: Test if the API flow actually sets the status
		deletion_url = self.team_deletion_request.generate_url_for_confirmation()
		res = request_locally_with_host_rewrite(deletion_url, allow_redirects=True)
		self.assertTrue(res.ok)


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
		frappe.db.rollback()

	def test_request_mails_the_confirmation_link_to_the_team_owner(self, get_stripe: Mock):
		frappe.delete_doc(self.request.doctype, self.request.name, force=True)

		with patch("frappe.sendmail") as sendmail:
			self.team.delete(workflow=True)

		mail = sendmail.call_args.kwargs
		self.assertEqual(mail["recipients"], self.user)
		self.assertIn("press.api.account.delete_team", mail["args"]["link"])

	def test_request_created_like_the_rest_api_gets_the_owner_email(self, get_stripe: Mock):
		frappe.delete_doc(self.request.doctype, self.request.name, force=True)

		with patch("frappe.sendmail") as sendmail:
			request = frappe.new_doc("Team Deletion Request", team=self.team.name).insert()

		self.assertTrue(request.name.startswith("deleted-user-"))
		self.assertEqual(sendmail.call_args.kwargs["recipients"], self.user)

	def test_request_lists_only_members_that_belong_to_no_other_team(self, get_stripe: Mock):
		self.assertEqual(self.request.pending_users, [self.user])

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

	def test_user_who_joined_another_team_after_the_request_is_skipped(self, get_stripe: Mock):
		other_team = create_test_team()
		other_team.append("team_members", {"user": self.user})
		other_team.save()

		self.request.delete_team_data()

		self.request.reload()
		self.assertEqual(self.request.users_anonymized[0].deletion_status, "Skipped")
		self.assertTrue(frappe.db.get_value("User", self.user, "enabled"))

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
		enqueue_deletion.assert_called_once()

	@patch.object(TeamDeletionRequest, "disable_team", new=Mock(side_effect=JobTimeoutException))
	def test_timeout_is_not_counted_as_a_failed_attempt(self, get_stripe: Mock):
		with self.assertRaises(JobTimeoutException):
			self.request.delete_team_data()

		self.assertEqual(frappe.db.get_value(self.request.doctype, self.request.name, "failed_attempts"), 0)

	def test_scheduler_enqueues_verified_requests_one_job_each(self, get_stripe: Mock):
		self.assertEqual(enqueued_requests().count(self.request.name), 1)


def enqueued_requests() -> list[str]:
	"""Names of the requests that the scheduler enqueues. Other requests on the site can be in the list."""
	with patch.object(TeamDeletionRequest, "enqueue_deletion", autospec=True) as enqueue_deletion:
		process_team_deletion_requests()
	return [call.args[0].name for call in enqueue_deletion.call_args_list]
