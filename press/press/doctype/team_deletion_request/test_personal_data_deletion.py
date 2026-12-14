# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import set_request
from frappe.utils.verified_command import get_signed_params

from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.team_deletion_request import personal_data_erasure
from press.press.doctype.team_deletion_request.personal_data_deletion import (
	WEB_FORM,
	WEB_FORM_COPY,
	PersonalDataDeletionMails,
	set_web_form_copy,
)
from press.press.doctype.team_deletion_request.personal_data_erasure import (
	DELETE_ACCOUNT,
	FAILURE_COMMENT,
	SingleUserErasure,
	confirm_deletion,
	delete_account,
	erase,
)
from press.press.doctype.team_deletion_request.user_erasure import Column
from press.utils.deleted_user import DELETED_USER

FRAPPE_CONFIRMATION = (
	"frappe.website.doctype.personal_data_deletion_request.personal_data_deletion_request.confirm_deletion"
)


@patch("frappe.db.commit", new=Mock())
class TestPersonalDataDeletion(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.email = f"{frappe.generate_hash(length=10)}@example.com"
		user = {"doctype": "User", "email": self.email, "first_name": "Someone", "send_welcome_email": 0}
		frappe.get_doc({**user, "user_type": "Website User"}).insert(ignore_permissions=True)
		with patch("frappe.sendmail") as sendmail:
			request = {"doctype": "Personal Data Deletion Request", "email": self.email}
			self.request = frappe.get_doc(request).insert(ignore_permissions=True)
		self.verification_mail = sendmail.call_args.kwargs

	def tearDown(self):
		frappe.db.rollback()

	def call(self, method: str, signature: str | None = None) -> tuple[Mock, Mock]:
		params = {"email": self.email, "name": str(self.request.name), "host_name": frappe.local.site}
		query = get_signed_params(params)
		if signature:
			query = query.split("&_signature=")[0] + f"&_signature={signature}"
		endpoint, path = {
			"GET": (confirm_deletion, f"/api/method/{FRAPPE_CONFIRMATION}"),
			"POST": (delete_account, DELETE_ACCOUNT),
		}[method]
		set_request(method=method, path=f"{path}?{query}")
		with (
			patch("frappe.sendmail") as sendmail,
			patch("frappe.respond_as_web_page") as respond,
			patch.object(personal_data_erasure, "enqueue_erasure") as enqueue,
		):
			endpoint(**params)
		sendmail.assert_not_called()
		return respond, enqueue

	def open_link(self, signature: str | None = None) -> tuple[Mock, Mock]:
		return self.call("GET", signature)

	def confirm(self, signature: str | None = None) -> tuple[Mock, Mock]:
		"""The button on the page of the link."""
		return self.call("POST", signature)

	def erase(self) -> Mock:
		with patch("frappe.sendmail") as sendmail:
			erase(str(self.request.name))
		return sendmail

	def status(self) -> str:
		return frappe.db.get_value(self.request.doctype, self.request.name, "status")

	def last_comment(self) -> str:
		filters = {"reference_doctype": self.request.doctype, "reference_name": self.request.name}
		return frappe.get_last_doc("Comment", filters=filters).content

	def test_request_mails_the_press_confirmation_link_to_the_address(self):
		self.assertIsInstance(self.request, PersonalDataDeletionMails)
		self.assertEqual(self.verification_mail["recipients"], self.email)
		self.assertEqual(self.verification_mail["template"], "account_deletion_request")
		self.assertIn(FRAPPE_CONFIRMATION, self.verification_mail["args"]["link"])

	def test_frappe_confirmation_link_runs_the_press_confirmation(self):
		methods = frappe.get_hooks("override_whitelisted_methods")[FRAPPE_CONFIRMATION]
		self.assertEqual(frappe.get_attr(methods[-1]), confirm_deletion)

	def test_link_shows_a_button_that_posts_and_changes_nothing(self):
		respond, enqueue = self.open_link()

		self.assertEqual(self.status(), "Pending Verification")
		enqueue.assert_not_called()
		page = respond.call_args.args[1]
		self.assertIn('method="post"', page)
		self.assertIn(f'action="{DELETE_ACCOUNT}?', page)

	def test_forged_link_shows_no_button(self):
		respond, _ = self.open_link(signature="forged")

		self.assertNotIn(DELETE_ACCOUNT, str(respond.call_args))

	def test_link_of_a_confirmed_request_shows_no_button(self):
		self.confirm()

		respond, _ = self.open_link()

		self.assertEqual(respond.call_args.args[0], "Request already confirmed")

	def test_confirmation_starts_the_deletion_without_mailing_staff(self):
		respond, enqueue = self.confirm()

		self.assertEqual(self.status(), "Pending Approval")
		self.assertEqual(respond.call_args.args[0], "Request confirmed")
		enqueue.assert_called_once_with(self.request.name)

	def test_deletion_removes_the_user_from_teams_and_mails_them(self):
		team = create_test_team()
		team.append("team_members", {"user": self.email})
		team.save(ignore_permissions=True)
		self.confirm()

		sendmail = self.erase()

		self.assertEqual(self.status(), "Deleted")
		self.assertFalse(frappe.db.exists("User", self.email))
		self.assertFalse(frappe.db.exists("Team Member", {"user": self.email}))
		self.assertEqual(frappe.db.get_value("Team", team.name, "user"), team.user)
		self.assertEqual(sendmail.call_args.kwargs["recipients"], self.email)
		self.assertEqual(sendmail.call_args.kwargs["template"], "account_deletion_complete")
		self.assertEqual(sendmail.call_args.kwargs["args"], {"account": True})
		self.assertEqual(
			frappe.db.get_value(self.request.doctype, self.request.name, "email"), self.request.name
		)

	def test_large_tables_are_erased_in_each_team_of_the_user(self):
		scoped = {team: Column("tabLarge", "owner", team=team) for team in ("t1", "t2")}
		with (
			patch.object(personal_data_erasure, "get_columns", return_value=[Column("tabSmall", "owner")]),
			patch.object(
				personal_data_erasure,
				"get_audit_columns",
				side_effect=lambda team: [Column("tabSmall", "owner"), scoped[team]],
			),
		):
			columns = SingleUserErasure(self.email, ["t1", "t2"]).get_columns()

		self.assertEqual(columns, [Column("tabSmall", "owner"), scoped["t1"], scoped["t2"]])

	def test_request_without_an_account_is_done_and_says_so(self):
		frappe.db.delete("User", {"name": self.email})
		self.confirm()

		sendmail = self.erase()

		self.assertEqual(self.status(), "Deleted")
		self.assertEqual(sendmail.call_args.kwargs["args"], {"account": False})

	def test_team_owner_is_deleted_and_the_team_stays(self):
		team = create_test_team(email=self.email)
		self.confirm()

		self.erase()

		self.assertEqual(self.status(), "Deleted")
		self.assertFalse(frappe.db.exists("User", self.email))
		self.assertEqual(frappe.db.get_value("Team", team.name, "user"), DELETED_USER)

	def test_staff_account_is_deleted(self):
		frappe.db.set_value("User", self.email, "user_type", "System User")
		self.confirm()

		self.erase()

		self.assertEqual(self.status(), "Deleted")
		self.assertFalse(frappe.db.exists("User", self.email))

	def test_retry_erases_in_the_teams_that_a_failed_run_left(self):
		team = create_test_team()
		team.append("team_members", {"user": self.email})
		team.save(ignore_permissions=True)
		self.assertEqual(personal_data_erasure.get_teams(self.request), [team.name])

		frappe.db.delete("Team Member", {"user": self.email})

		self.assertEqual(personal_data_erasure.get_teams(self.request), [team.name])

	def test_failed_deletion_waits_for_staff(self):
		self.confirm()

		with (
			patch.object(personal_data_erasure, "erase_user", side_effect=Exception("boom")),
			patch("frappe.db.rollback"),
			patch("frappe.log_error") as log_error,
		):
			sendmail = self.erase()

		self.assertEqual(self.status(), "Pending Approval")
		self.assertEqual(self.last_comment(), FAILURE_COMMENT)
		log_error.assert_called_once()
		sendmail.assert_not_called()

	def test_used_link_changes_nothing(self):
		self.confirm()
		self.request.db_set("status", "On Hold")

		respond, enqueue = self.confirm()

		self.assertEqual(self.status(), "On Hold")
		self.assertEqual(respond.call_args.args[0], "Request already confirmed")
		enqueue.assert_not_called()

	def test_forged_link_changes_nothing(self):
		_, enqueue = self.confirm(signature="forged")

		self.assertEqual(self.status(), "Pending Verification")
		enqueue.assert_not_called()

	def test_link_of_a_removed_unverified_request_says_it_expired(self):
		frappe.db.delete(self.request.doctype, {"name": self.request.name})

		respond, _ = self.confirm()

		self.assertEqual(respond.call_args.args[0], "Link expired")

	def test_trigger_in_desk_retries_a_confirmed_request_after_commit(self):
		self.request.db_set("status", "Pending Approval")

		with patch.object(personal_data_erasure, "enqueue_erasure") as enqueue:
			self.request.trigger_data_deletion()

		enqueue.assert_called_once_with(self.request.name, enqueue_after_commit=True)

	def test_trigger_in_desk_refuses_unconfirmed_and_paused_requests(self):
		for status in ("Pending Verification", "On Hold"):
			self.request.db_set("status", status)
			with self.assertRaises(frappe.ValidationError):
				self.request.trigger_data_deletion()

	def test_system_managers_get_no_email(self):
		with patch("frappe.sendmail") as sendmail:
			self.request.notify_system_managers()

		sendmail.assert_not_called()

	def test_after_migrate_sets_the_copy_of_the_web_form(self):
		set_web_form_copy()

		copy = frappe.db.get_value("Web Form", WEB_FORM, list(WEB_FORM_COPY), as_dict=True)
		self.assertEqual(copy, WEB_FORM_COPY)


class TestAccountDeletionEmails(IntegrationTestCase):
	def test_request_email_links_the_confirmation_and_says_when_it_expires(self):
		link = "https://example.com/api/method/confirm?name=n1"
		html = frappe.render_template(
			"templates/emails/account_deletion_request.html", {"link": link, "days": 7}
		)

		self.assertIn(f'href="{link}"', html)
		self.assertIn("within 7 days", html)
		self.assertIn("we delete your account and all your personal data", html)
		self.assertNotIn("own a team", html)
		self.assertNotIn("staff", html)

	def test_completion_email_says_whether_an_account_was_deleted(self):
		template = "templates/emails/account_deletion_complete.html"

		self.assertIn(
			"we deleted your Frappe Cloud account", frappe.render_template(template, {"account": 1})
		)
		self.assertIn("We found\n\t\t\tnone", frappe.render_template(template, {"account": 0}))
