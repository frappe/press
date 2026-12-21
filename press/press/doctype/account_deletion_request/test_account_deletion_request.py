# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from typing import cast
from unittest.mock import Mock, patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import set_request, today
from frappe.utils.file_lock import LockTimeoutError

from press.account_deletion import owned_teams
from press.auth import WEB_FORM_ACCEPT
from press.auth import hook as press_auth_hook
from press.press.doctype.account_deletion_request import account_deletion_request
from press.press.doctype.account_deletion_request.account_deletion_request import (
	FRAPPE_WEB_FORM,
	AccountDeletionRequest,
	unpublish_frappe_web_form,
)
from press.press.doctype.team.test_team import create_test_team

FRAPPE_CONFIRMATION = (
	"frappe.website.doctype.personal_data_deletion_request.personal_data_deletion_request.confirm_deletion"
)


class DeletionRequestTestCase(IntegrationTestCase):
	"""A user with a request that has not started. No tests of its own."""

	def setUp(self):
		super().setUp()
		self.email = f"{frappe.generate_hash(length=10)}@example.com"
		user = {"doctype": "User", "email": self.email, "first_name": "Someone", "send_welcome_email": 0}
		frappe.get_doc({**user, "user_type": "Website User"}).insert(ignore_permissions=True)
		self.request = create_request(self.email)

	def tearDown(self):
		frappe.db.rollback()

	def start(self) -> Mock:
		"""The Start Deletion button. Returns the mock of the enqueue."""
		with (
			patch("frappe.sendmail") as sendmail,
			patch.object(account_deletion_request, "enqueue_erasure") as enqueue,
		):
			self.request.start_deletion()
		sendmail.assert_not_called()
		return enqueue

	def status(self) -> str:
		return frappe.db.get_value(self.request.doctype, self.request.name, "status")

	def active_resources(self):
		"""Every team has an active site. Sites and servers need a whole bench to create."""
		return patch.object(owned_teams, "describe_active_resources", return_value="1 active site")


def create_request(email: str) -> AccountDeletionRequest:
	request = {"doctype": "Account Deletion Request", "email": email, "verification": "Ticket 1"}
	return cast("AccountDeletionRequest", frappe.get_doc(request).insert())


@patch("frappe.db.commit", new=Mock())
class TestAccountDeletionRequest(DeletionRequestTestCase):
	def test_request_for_an_email_without_an_account_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "No account uses the email"):
			create_request("nobody@example.com")

	def test_second_open_request_for_the_same_email_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "is open for this email already"):
			create_request(self.email)

	def test_start_disables_the_user_and_starts_the_job(self):
		enqueue = self.start()

		self.assertEqual(self.status(), "Confirmed")
		self.assertEqual(frappe.db.get_value("User", self.email, "enabled"), 0)
		values = frappe.db.get_value(self.request.doctype, self.request.name, ["verified_by", "verified_on"])
		self.assertEqual(values[0], "Administrator")
		self.assertIsNotNone(values[1])
		enqueue.assert_called_once_with(self.request.name)

	def test_start_by_the_user_does_not_restore_their_session(self):
		frappe.local.session_obj = Mock()
		frappe.db.set_value("User", self.email, "user_type", "System User")
		frappe.set_user(self.email)
		try:
			with patch.object(self.request, "check_permission"):
				self.start()
		finally:
			frappe.set_user("Administrator")

		self.assertIsNone(frappe.local.session_obj)

	def test_reader_cannot_start_the_deletion(self):
		reader = f"{frappe.generate_hash(length=10)}@example.com"
		user = {"doctype": "User", "email": reader, "first_name": "Reader", "send_welcome_email": 0}
		frappe.get_doc({**user, "roles": [{"role": "Press Support L1"}]}).insert(ignore_permissions=True)
		frappe.set_user(reader)
		try:
			with self.assertRaises(frappe.PermissionError):
				self.start()
		finally:
			frappe.set_user("Administrator")

		self.assertEqual(self.status(), "Pending")

	def test_second_click_while_the_first_runs_changes_nothing(self):
		locked = Mock(side_effect=LockTimeoutError("held by the first click"))
		with (
			patch.object(account_deletion_request, "filelock", locked),
			self.assertRaisesRegex(frappe.ValidationError, "starting already"),
		):
			self.start()

		self.assertEqual(self.status(), "Pending")

	def test_started_request_cannot_start_again_change_email_or_be_deleted(self):
		self.start()
		self.request.reload()

		with self.assertRaisesRegex(frappe.ValidationError, "has started already"):
			self.start()
		self.request.email = "other@example.com"
		with self.assertRaisesRegex(frappe.ValidationError, "cannot change"):
			self.request.save()
		with self.assertRaises(frappe.ValidationError):
			self.request.delete()

	def test_owner_with_active_resources_cannot_start_until_they_drop_them(self):
		create_test_team(email=self.email)

		with self.active_resources(), self.assertRaisesRegex(frappe.ValidationError, "1 active site"):
			self.start()

		self.assertEqual(self.status(), "Pending")
		self.assertEqual(frappe.db.get_value("User", self.email, "enabled"), 1)
		self.start().assert_called_once()

	def test_member_of_a_team_with_active_resources_can_start(self):
		team = create_test_team()
		team.append("team_members", {"user": self.email})
		team.save(ignore_permissions=True)

		with self.active_resources():
			self.start()

		self.assertEqual(self.status(), "Confirmed")

	def test_start_finalizes_the_draft_invoices_of_owned_teams(self):
		team = create_test_team(email=self.email)
		invoice = frappe.get_doc(doctype="Invoice", team=team.name, period_start=today(), period_end=today())
		invoice.insert(ignore_permissions=True)

		with patch("press.press.doctype.invoice.invoice.Invoice.finalize_invoice", autospec=True) as finalize:
			self.start()

		self.assertIn(invoice.name, [call.args[0].name for call in finalize.call_args_list])
		self.assertEqual(self.status(), "Confirmed")

	def test_user_without_a_team_ignores_draft_invoices_without_a_team(self):
		invoice = {"doctype": "Invoice", "name": frappe.generate_hash(), "status": "Unpaid", "docstatus": 0}
		frappe.get_doc({**invoice, "type": "Subscription", "total": 25}).db_insert()

		with patch("press.press.doctype.invoice.invoice.Invoice.finalize_invoice", autospec=True) as finalize:
			self.start()

		finalize.assert_not_called()
		self.assertEqual(self.status(), "Confirmed")

	def test_owner_with_unpaid_invoices_cannot_start_until_they_pay(self):
		create_test_team(email=self.email)

		with (
			patch.object(owned_teams, "has_unsettled_invoices", return_value=True),
			self.assertRaisesRegex(frappe.ValidationError, "unpaid invoices"),
		):
			self.start()

		self.assertEqual(self.status(), "Pending")

	def test_owner_with_a_payment_in_progress_cannot_start(self):
		team = create_test_team(email=self.email)
		invoice = frappe.get_doc(doctype="Invoice", team=team.name, period_start=today(), period_end=today())
		invoice.insert(ignore_permissions=True)
		invoice.db_set({"docstatus": 1, "status": "Invoice Created"})

		with self.assertRaisesRegex(frappe.ValidationError, "unpaid invoices"):
			self.start()

	def test_a_failed_invoice_does_not_stop_the_others(self):
		create_test_team(email=self.email)
		finalize = Mock(side_effect=[Exception("card declined"), None])

		with (
			patch.object(owned_teams.OwnedTeams, "get_draft_invoices", return_value=["one", "two"]),
			patch("frappe.get_doc", return_value=Mock(finalize_invoice=finalize)),
			patch("frappe.db.rollback"),
			patch("frappe.log_error"),
		):
			settled = owned_teams.OwnedTeams(self.email).settle_invoices()

		self.assertFalse(settled)
		self.assertEqual(finalize.call_count, 2)

	def test_save_cannot_change_the_status_or_skip_start_deletion(self):
		self.request.status = "Confirmed"
		with self.assertRaisesRegex(frappe.ValidationError, "Only Start Deletion can change Status"):
			self.request.save()

		request = {"doctype": "Account Deletion Request", "email": self.email, "status": "Confirmed"}
		with self.assertRaisesRegex(frappe.ValidationError, "Only Start Deletion"):
			frappe.get_doc({**request, "verification": "Ticket 2"}).insert()

	def test_verification_cannot_change_after_the_deletion_starts(self):
		self.start()
		self.request.reload()
		self.request.verification = "Another ticket"

		with self.assertRaisesRegex(frappe.ValidationError, "cannot change after the deletion starts"):
			self.request.save()

	def test_retry_restarts_only_a_failed_request_after_commit(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Only a failed deletion"):
			self.request.retry_deletion()
		self.request.db_set({"status": "Failed", "failures": 3})

		with patch.object(account_deletion_request, "enqueue_erasure") as enqueue:
			self.request.retry_deletion()

		self.assertEqual(self.status(), "Confirmed")
		self.assertEqual(frappe.db.get_value(self.request.doctype, self.request.name, "failures"), 0)
		enqueue.assert_called_once_with(self.request.name, enqueue_after_commit=True)


class TestFrappeDeletionForm(IntegrationTestCase):
	"""Frappe's form takes a deletion request from anyone. Press takes them through support."""

	def tearDown(self):
		frappe.db.rollback()

	def run_auth_hook_as_guest(self, path: str, **form_dict):
		frappe.set_user("Guest")
		frappe.local.form_dict = frappe._dict(form_dict)
		set_request(method="POST", path=path)
		try:
			press_auth_hook()
		finally:
			frappe.set_user("Administrator")

	def test_guest_cannot_open_the_form_send_it_or_confirm_its_link(self):
		for path, form_dict in (
			(f"/{FRAPPE_WEB_FORM}", {}),
			(f"/{FRAPPE_WEB_FORM}/new", {}),
			(WEB_FORM_ACCEPT, {"web_form": FRAPPE_WEB_FORM}),
			(WEB_FORM_ACCEPT, {"web_form": "Request-To-Delete-Data "}),
			(WEB_FORM_ACCEPT, {"web_form": [FRAPPE_WEB_FORM]}),
			(f"/api/method/{FRAPPE_CONFIRMATION}", {}),
		):
			with self.subTest(path=path), self.assertRaises(frappe.AuthenticationError):
				self.run_auth_hook_as_guest(path, **form_dict)

	def test_guest_can_send_other_web_forms(self):
		self.run_auth_hook_as_guest(WEB_FORM_ACCEPT, web_form="request-data")

	def test_after_migrate_unpublishes_the_form(self):
		frappe.db.set_value("Web Form", FRAPPE_WEB_FORM, "published", 1)

		unpublish_frappe_web_form()

		self.assertEqual(frappe.db.get_value("Web Form", FRAPPE_WEB_FORM, "published"), 0)


class TestAccountDeletionEmail(IntegrationTestCase):
	def test_completion_email_says_that_the_account_is_deleted(self):
		html = frappe.render_template("templates/emails/account_deletion_complete.html", {})

		self.assertIn("we deleted your Frappe Cloud account", html)
