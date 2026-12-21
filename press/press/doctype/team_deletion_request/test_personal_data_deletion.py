# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json
from unittest.mock import Mock, patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import set_request, today
from frappe.utils.verified_command import get_signed_params

from press.auth import hook as press_auth_hook
from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.team_deletion_request import owned_teams, personal_data_erasure
from press.press.doctype.team_deletion_request.personal_data_deletion import (
	WEB_FORM,
	WEB_FORM_COPY,
	PressPersonalDataDeletionRequest,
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
from press.utils.deleted_user import DELETED_USER, REDACTED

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

	def active_resources(self):
		"""Every team has an active site. Sites and servers need a whole bench to create."""
		return patch.object(owned_teams, "describe_active_resources", return_value="1 active site")

	def last_comment(self) -> str:
		filters = {"reference_doctype": self.request.doctype, "reference_name": self.request.name}
		return frappe.get_last_doc("Comment", filters=filters).content

	def test_request_mails_the_press_confirmation_link_to_the_address(self):
		# extend_doctype_class would build another class, and the Frappe of Frappe Cloud ignores it
		self.assertIs(type(self.request), PressPersonalDataDeletionRequest)
		self.assertEqual(self.verification_mail["recipients"], self.email)
		self.assertEqual(self.verification_mail["template"], "account_deletion_request")
		self.assertIn(FRAPPE_CONFIRMATION, self.verification_mail["args"]["link"])

	def run_auth_hook_as_guest(self, method: str, path: str, cmd: str | None = None):
		frappe.set_user("Guest")
		frappe.local.form_dict = frappe._dict(cmd=cmd) if cmd else frappe._dict()
		set_request(method=method, path=path)
		try:
			press_auth_hook()
		finally:
			frappe.set_user("Administrator")

	def test_guest_can_open_the_link_and_click_the_button(self):
		self.run_auth_hook_as_guest("GET", f"/api/method/{FRAPPE_CONFIRMATION}")
		self.run_auth_hook_as_guest("POST", DELETE_ACCOUNT)

	def test_guest_cannot_call_other_methods_through_the_allowed_path(self):
		# A real function of the same module that is not for guests
		other = FRAPPE_CONFIRMATION.replace("confirm_deletion", "remove_unverified_record")

		with self.assertRaises(frappe.AuthenticationError):
			self.run_auth_hook_as_guest("POST", f"/api/method/{FRAPPE_CONFIRMATION}", cmd=other)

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

	def test_team_owner_is_deleted_and_the_team_is_disabled(self):
		team = create_test_team(email=self.email)
		self.confirm()

		self.erase()

		self.assertEqual(self.status(), "Deleted")
		self.assertFalse(frappe.db.exists("User", self.email))
		self.assertEqual(frappe.db.get_value("Team", team.name, ["user", "enabled"]), (DELETED_USER, 0))

	def create_version(self, doctype: str, name: str, data: dict) -> str:
		version = {"doctype": "Version", "ref_doctype": doctype, "docname": name, "data": json.dumps(data)}
		return str(frappe.get_doc(version).insert().name)

	def create_account_request(self, **values) -> str:
		request = frappe.get_doc({"doctype": "Account Request", **values})
		request.db_insert()
		return str(request.name)

	def test_deletion_redacts_the_signup_of_the_owner_and_its_change_history(self):
		create_test_team(email=self.email)
		signup = frappe.get_last_doc("Account Request", {"email": self.email})
		# A legacy team carries the owner's email as its name
		signup.db_set("team", self.email)
		version = self.create_version("Account Request", str(signup.name), {"team": self.email})
		other = self.create_account_request(email=f"{frappe.generate_hash(length=10)}@example.com")
		self.confirm()

		self.erase()

		self.assertEqual(
			frappe.db.get_value("Account Request", signup.name, ["email", "team"]), (DELETED_USER, None)
		)
		self.assertFalse(frappe.db.exists("Version", version))
		self.assertNotEqual(frappe.db.get_value("Account Request", other, "email"), DELETED_USER)

	def test_deletion_keeps_the_invitee_of_an_invitation_and_revokes_its_key(self):
		invitee = f"{frappe.generate_hash(length=10)}@example.com"
		invitation = self.create_account_request(email=invitee, invited_by=self.email, request_key="key")
		self.confirm()

		self.erase()

		values = frappe.db.get_value("Account Request", invitation, ["email", "invited_by", "request_key"])
		self.assertEqual(values, (invitee, None, None))

	def test_deletion_redacts_the_email_in_payment_disputes(self):
		dispute = frappe.get_doc({"doctype": "Payment Dispute", "email": self.email})
		dispute.db_insert()
		self.confirm()

		self.erase()

		self.assertEqual(frappe.db.get_value("Payment Dispute", dispute.name, "email"), DELETED_USER)

	def test_deletion_redacts_the_email_in_the_history_of_owned_and_member_teams_only(self):
		owned, member, other = create_test_team(email=self.email), create_test_team(), create_test_team()
		member.append("team_members", {"user": self.email})
		member.save(ignore_permissions=True)
		added = {"added": [["team_members", {"user": self.email}]]}
		versions = {
			team.name: self.create_version("Team", str(team.name), added) for team in (owned, member, other)
		}
		self.confirm()

		self.erase()

		data = {
			team: str(frappe.db.get_value("Version", version, "data")) for team, version in versions.items()
		}
		self.assertNotIn(self.email, data[owned.name])
		self.assertNotIn(self.email, data[member.name])
		self.assertIn(self.email, data[other.name])

	def test_link_of_an_owner_with_active_resources_asks_to_drop_them(self):
		create_test_team(email=self.email)

		with self.active_resources():
			respond, enqueue = self.open_link()

		self.assertEqual(respond.call_args.args[0], "Active sites or servers")
		self.assertNotIn(DELETE_ACCOUNT, str(respond.call_args))
		self.assertEqual(self.status(), "Pending Verification")
		enqueue.assert_not_called()

	def test_owner_with_active_resources_cannot_confirm_until_they_drop_them(self):
		create_test_team(email=self.email)

		with self.active_resources():
			respond, enqueue = self.confirm()

		self.assertEqual(respond.call_args.args[0], "Active sites or servers")
		self.assertEqual(self.status(), "Pending Verification")
		enqueue.assert_not_called()

		respond, enqueue = self.confirm()

		self.assertEqual(respond.call_args.args[0], "Request confirmed")
		enqueue.assert_called_once()

	def test_confirmation_finalizes_the_draft_invoices_of_owned_teams(self):
		team = create_test_team(email=self.email)
		invoice = frappe.get_doc(doctype="Invoice", team=team.name, period_start=today(), period_end=today())
		invoice.insert(ignore_permissions=True)

		with patch("press.press.doctype.invoice.invoice.Invoice.finalize_invoice", autospec=True) as finalize:
			respond, _ = self.confirm()

		self.assertIn(invoice.name, [call.args[0].name for call in finalize.call_args_list])
		self.assertEqual(respond.call_args.args[0], "Request confirmed")

	def test_user_without_a_team_ignores_draft_invoices_without_a_team(self):
		invoice = {"doctype": "Invoice", "name": frappe.generate_hash(), "status": "Unpaid", "docstatus": 0}
		frappe.get_doc({**invoice, "type": "Subscription", "total": 25}).db_insert()

		with patch("press.press.doctype.invoice.invoice.Invoice.finalize_invoice", autospec=True) as finalize:
			respond, enqueue = self.confirm()

		finalize.assert_not_called()
		self.assertEqual(respond.call_args.args[0], "Request confirmed")
		enqueue.assert_called_once()

	def test_owner_with_unpaid_invoices_cannot_confirm_until_they_pay(self):
		create_test_team(email=self.email)

		with patch.object(owned_teams, "has_unsettled_invoices", return_value=True):
			respond, enqueue = self.confirm()

		self.assertEqual(respond.call_args.args[0], "Unpaid invoices")
		self.assertEqual(self.status(), "Pending Verification")
		enqueue.assert_not_called()

	def test_owner_with_a_payment_in_progress_cannot_confirm(self):
		team = create_test_team(email=self.email)
		invoice = frappe.get_doc(doctype="Invoice", team=team.name, period_start=today(), period_end=today())
		invoice.insert(ignore_permissions=True)
		invoice.db_set({"docstatus": 1, "status": "Invoice Created"})

		respond, enqueue = self.confirm()

		self.assertEqual(respond.call_args.args[0], "Unpaid invoices")
		enqueue.assert_not_called()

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

	def test_link_does_not_settle_invoices(self):
		create_test_team(email=self.email)

		with patch.object(owned_teams.OwnedTeams, "settle_invoices") as settle:
			self.open_link()

		settle.assert_not_called()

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

	def test_member_of_a_team_with_active_resources_can_confirm(self):
		team = create_test_team()
		team.append("team_members", {"user": self.email})
		team.save(ignore_permissions=True)

		with self.active_resources():
			respond, _ = self.confirm()

		self.assertEqual(respond.call_args.args[0], "Request confirmed")

	def test_job_catches_a_site_created_while_the_team_was_disabled(self):
		team = create_test_team(email=self.email)
		self.confirm()
		checks = Mock(side_effect=["", "1 active site"])

		with (
			patch.object(owned_teams, "describe_active_resources", checks),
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

	def steps(self) -> dict[str, str]:
		rows = frappe.get_all(
			"Personal Data Deletion Step",
			{"parent": self.request.name},
			["document_type", "status"],
			order_by="idx",
		)
		return {row.document_type: row.status for row in rows}

	def fail_the_user_erasure(self):
		with (
			patch.object(SingleUserErasure, "erase", side_effect=Exception("boom")),
			patch("frappe.db.rollback"),
			patch("frappe.log_error"),
		):
			self.erase()

	def test_deletion_records_each_step_and_only_the_replacement_values(self):
		create_test_team(email=self.email)
		self.confirm()

		self.erase()

		self.assertEqual(len(self.steps()), 6)
		self.assertEqual(set(self.steps().values()), {"Deleted"})
		matrix = str(frappe.db.get_value(self.request.doctype, self.request.name, "anonymization_matrix"))
		self.assertEqual(json.loads(matrix), {"Email": DELETED_USER, "Name": REDACTED})

	def test_failed_deletion_shows_the_step_where_it_stopped(self):
		create_test_team(email=self.email)
		self.confirm()

		self.fail_the_user_erasure()

		steps = self.steps()
		self.assertEqual(self.status(), "Pending Approval")
		self.assertEqual(steps.pop("User Erased"), "Pending")
		self.assertEqual(set(steps.values()), {"Deleted"})

	def test_retry_completes_the_steps_of_the_failed_run_without_new_rows(self):
		create_test_team(email=self.email)
		self.confirm()
		self.fail_the_user_erasure()

		self.erase()

		self.assertEqual(self.status(), "Deleted")
		self.assertEqual(len(self.steps()), 6)
		self.assertEqual(set(self.steps().values()), {"Deleted"})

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
		self.assertIn("If you own a team with active sites or servers, drop them", html)
		self.assertIn("we bill the open invoices of the teams that you own", html)
		self.assertIn("If an invoice is unpaid, pay it in the Frappe Cloud dashboard", html)
		self.assertNotIn("staff", html)

	def test_completion_email_says_whether_an_account_was_deleted(self):
		template = "templates/emails/account_deletion_complete.html"

		self.assertIn(
			"we deleted your Frappe Cloud account", frappe.render_template(template, {"account": 1})
		)
		self.assertIn("We found\n\t\t\tnone", frappe.render_template(template, {"account": 0}))
