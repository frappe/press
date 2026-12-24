import json
from contextlib import contextmanager
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe
import pyotp
from frappe.core.utils import find
from frappe.tests.ui_test_helpers import create_test_user

from press.api.account import (
	_get_v2_login_url,
	_signs_up_on_v2,
	accept_team_invite,
	disable_2fa,
	leave_team,
	login_with_frappe_io,
	logout_from_all_devices,
	reactivate_account,
	set_2fa_recovery_code_reminders,
	setup_account,
	signup,
	validate_pincode,
)
from press.overrides import login_via_frappe, on_login
from press.press.doctype.account_request.account_request import AccountRequest
from press.press.doctype.team.team import Team
from press.press.doctype.team.team_members import get_invitations
from press.press.doctype.team.test_team import (
	create_test_press_admin_team,
	create_test_team,
)
from press.press.doctype.user_2fa.test_user_2fa import create_test_user_2fa
from press.utils import get_disabled_team_of_user


@contextmanager
def user_context(user: str):
	"""Run the wrapped block as `user`, restoring the session afterwards."""
	session_user = frappe.session.user
	session_sid = frappe.session.sid
	session_data = frappe.session.data.copy()
	try:
		frappe.set_user(user)
		yield
	finally:
		frappe.set_user(session_user)
		frappe.session.sid = session_sid
		frappe.session.data = session_data


@contextmanager
def browser_session(user: str):
	"""Run the block as `user` with a session like the one a logged-in browser has."""
	with user_context(user):
		frappe.session.sid = "browser-session-id"
		frappe.session.data = frappe._dict(user=user)
		yield


def saved_session() -> tuple:
	"""What Frappe saves at the end of the request: the next request reads `data.user`."""
	return frappe.session.user, frappe.session.sid, frappe.session.data.get("user")


class TestAccountApi(TestCase):
	"""End-to-End Tests for account/team creation via API"""

	def tearDown(self):
		frappe.db.rollback()

	def _create_invite(self, team, email):
		"""Create a pending team invitation (Account Request) and return its key."""
		key = frappe.generate_hash(length=32)
		frappe.get_doc(
			{
				"doctype": "Account Request",
				"team": team.name,
				"email": email,
				"invited_by": team.user,
				"request_key": key,
				"request_key_expiration_time": frappe.utils.add_days(frappe.utils.now_datetime(), 1),
			}
		).insert(ignore_permissions=True)
		return key

	def _fake_signup(self, email: str | None = None) -> Mock:
		"""Call press.api.account.signup without sending verification mail."""
		email = email or frappe.mock("email")
		with patch.object(AccountRequest, "send_verification_email") as mock_send_email:
			signup(email, agreed_to_terms=True)
		return mock_send_email

	def _create_session(self, user: str, sid: str | None = None) -> str:
		sid = sid or frappe.generate_hash(length=32)
		sessions = frappe.qb.DocType("Sessions")

		(
			frappe.qb.into(sessions)
			.columns(sessions.sessiondata, sessions.user, sessions.lastupdate, sessions.sid, sessions.status)
			.insert((frappe.as_json({"user": user}), user, frappe.utils.now(), sid, "Active"))
		).run()

		return sid

	def _delete_session_without_commit(self, sid=None, **_kwargs):
		frappe.db.delete("Sessions", {"sid": sid})

	def test_account_request_is_created_from_signup(self):
		acc_req_count_before = frappe.db.count("Account Request")
		self._fake_signup()
		acc_req_count_after = frappe.db.count("Account Request")
		self.assertGreater(acc_req_count_after, acc_req_count_before)

	def test_logout_from_all_devices_clears_other_sessions_and_keeps_current(self):
		user = frappe.mock("email")
		create_test_user(user)
		frappe.db.set_value("User", user, "simultaneous_sessions", 3)
		current_sid = self._create_session(user)
		other_sid = self._create_session(user)
		another_sid = self._create_session(user)

		with (
			user_context(user),
			patch("frappe.sessions.delete_session", side_effect=self._delete_session_without_commit),
		):
			frappe.session.sid = current_sid

			logout_from_all_devices()

			self.assertTrue(frappe.db.exists("Sessions", {"sid": current_sid}))
			self.assertFalse(frappe.db.exists("Sessions", {"sid": other_sid}))
			self.assertFalse(frappe.db.exists("Sessions", {"sid": another_sid}))
			self.assertEqual(frappe.session.user, user)

	def test_logout_from_all_devices_with_only_current_session_does_not_error(self):
		user = frappe.mock("email")
		create_test_user(user)
		current_sid = self._create_session(user)

		with (
			user_context(user),
			patch("frappe.sessions.delete_session", side_effect=self._delete_session_without_commit),
		):
			frappe.session.sid = current_sid

			logout_from_all_devices()

			self.assertTrue(frappe.db.exists("Sessions", {"sid": current_sid}))
			self.assertEqual(frappe.db.count("Sessions", {"user": user}), 1)

	def test_logout_from_all_devices_rejects_guest_call(self):
		from frappe.handler import execute_cmd

		request = getattr(frappe.local, "request", None)
		form_dict = frappe.local.form_dict

		try:
			with user_context("Guest"):
				frappe.local.request = frappe._dict(method="POST")
				frappe.local.form_dict = frappe._dict(cmd="press.api.account.logout_from_all_devices")

				with self.assertRaises(frappe.PermissionError):
					execute_cmd(frappe.local.form_dict.cmd)
		finally:
			frappe.local.request = request
			frappe.local.form_dict = form_dict

	def test_signup_saves_only_ad_click_and_utm_params_in_url_args(self):
		email = frappe.mock("email")
		url_args = {"product": "crm", "gclid": "abc123", "utm_source": "google", "other": "x"}
		with patch.object(AccountRequest, "send_verification_email"):
			account_request = signup(email, product=None, url_args=json.dumps(url_args), agreed_to_terms=True)
		saved = frappe.db.get_value("Account Request", account_request, "url_args")
		self.assertEqual(json.loads(saved), {"gclid": "abc123", "utm_source": "google"})

	def test_signup_without_ad_click_params_leaves_url_args_empty(self):
		email = frappe.mock("email")
		with patch.object(AccountRequest, "send_verification_email"):
			account_request = signup(email, url_args=json.dumps({"product": "crm"}), agreed_to_terms=True)
		self.assertIsNone(frappe.db.get_value("Account Request", account_request, "url_args"))

	def test_signup_without_agreeing_to_terms_is_rejected_and_creates_no_account_request(self):
		email = frappe.mock("email")
		with patch.object(AccountRequest, "send_verification_email"):
			self.assertRaisesRegex(
				frappe.ValidationError, "Please agree to the Terms & Policies to sign up", signup, email
			)
		self.assertFalse(frappe.db.exists("Account Request", {"email": email}))

	def test_signup_records_consent_with_email_account_request_and_ip(self):
		email = frappe.mock("email")
		frappe.local.request_ip = "203.0.113.7"
		with patch.object(AccountRequest, "send_verification_email"):
			account_request = signup(email, agreed_to_terms=True)
		consent = frappe.get_all(
			"Signup Consent", {"email": email}, ["account_request", "ip_address"], limit=2
		)
		self.assertEqual(consent, [{"account_request": account_request, "ip_address": "203.0.113.7"}])

	def test_signing_up_again_reuses_account_request_and_records_a_new_consent(self):
		email = frappe.mock("email")
		with patch.object(AccountRequest, "send_verification_email"):
			first = signup(email, agreed_to_terms=True)
			second = signup(email, agreed_to_terms=True)
		self.assertEqual(first, second)
		self.assertEqual(frappe.db.count("Signup Consent", {"account_request": first}), 2)

	def test_invite_team_member_accepts_custom_role_by_press_role_name(self):
		"""The invite dialog sends the Press Role document name (a hash) for
		custom roles, not the title. invite_team_member must accept it and store
		it as press_role."""
		from press.press.doctype.press_role.test_press_role import create_permission_role

		team = create_test_team()
		custom_role = create_permission_role(team.name)
		invited_member = frappe.mock("email")

		with user_context(team.user), patch.object(AccountRequest, "send_verification_email"):
			team.invite_team_member(invited_member, roles=f'["{custom_role.name}"]')

		self.assertEqual(
			frappe.db.get_value(
				"Account Request",
				{"team": team.name, "email": invited_member},
				"press_role",
			),
			custom_role.name,
		)

	def _invite(self, team, email, roles):
		"""Invite a member as the team owner, return the generated request key."""
		with user_context(team.user), patch.object(AccountRequest, "send_verification_email"):
			team.invite_team_member(email, roles=roles)
		return frappe.db.get_value("Account Request", {"team": team.name, "email": email}, "request_key")

	def _accept(self, email, key):
		"""Accept the invite as the invited user (the existing-user flow)."""
		with user_context(email):
			accept_team_invite(key)

	def test_invite_team_member_blocked_while_unexpired_invitation_pending(self):
		team = create_test_team()
		invited = frappe.mock("email")
		self._invite(team, invited, roles=None)

		with (
			user_context(team.user),
			patch.object(AccountRequest, "send_verification_email"),
			self.assertRaises(frappe.ValidationError) as cm,
		):
			team.invite_team_member(invited)
		self.assertIn("already been invited", str(cm.exception))

	def test_invite_team_member_allowed_after_previous_invitation_expired(self):
		"""The expire_request_key scheduler blanks lapsed keys only after the
		fact; an invite whose expiration time has passed but whose key is still
		set must not block re-inviting."""
		team = create_test_team()
		invited = frappe.mock("email")
		self._create_invite(team, invited)
		self._expire_invitations(team, invited)

		self._invite(team, invited, roles=None)

		self.assertEqual(len(get_invitations(team.name)), 1)

	def test_cancel_invitation_removes_pending_invitation_and_allows_reinvite(self):
		team = create_test_team()
		invited = frappe.mock("email")
		self._invite(team, invited, roles=None)

		with user_context(team.user):
			team.cancel_invitation(invited)

		self.assertEqual(len(get_invitations(team.name)), 0)
		self._invite(team, invited, roles=None)
		self.assertEqual(len(get_invitations(team.name)), 1)

	def test_cancel_invitation_without_pending_invitation_throws(self):
		team = create_test_team()
		uninvited = frappe.mock("email")

		with user_context(team.user), self.assertRaises(frappe.ValidationError) as cm:
			team.cancel_invitation(uninvited)
		self.assertIn("No pending invitation found", str(cm.exception))

	def _expire_invitations(self, team, email):
		frappe.db.set_value(
			"Account Request",
			{"team": team.name, "email": email},
			"request_key_expiration_time",
			frappe.utils.add_days(frappe.utils.now_datetime(), -1),
			update_modified=False,
		)

	def test_cancel_invitation_cancels_the_active_invitation_when_an_expired_one_coexists(self):
		"""A re-invite after expiry leaves two Account Requests with request_key
		set until the expiry scheduler runs; cancelling must invalidate the
		active one, not just the lapsed one."""
		team = create_test_team()
		invited = frappe.mock("email")
		self._invite(team, invited, roles=None)
		self._expire_invitations(team, invited)
		self._invite(team, invited, roles=None)

		with user_context(team.user):
			team.cancel_invitation(invited)

		self.assertEqual(len(get_invitations(team.name)), 0)

	def test_cancel_invitation_throws_when_only_an_expired_invitation_exists(self):
		"""An invite past its expiry is no longer pending (it's not listed and
		doesn't block re-inviting), so there is nothing to cancel — even while
		its request_key is still set awaiting the expiry scheduler."""
		team = create_test_team()
		invited = frappe.mock("email")
		self._invite(team, invited, roles=None)
		self._expire_invitations(team, invited)

		with user_context(team.user), self.assertRaises(frappe.ValidationError) as cm:
			team.cancel_invitation(invited)
		self.assertIn("No pending invitation found", str(cm.exception))

	def test_cancel_invitation_rejected_for_user_who_is_neither_owner_nor_admin(self):
		team = create_test_team()
		invited = frappe.mock("email")
		self._invite(team, invited, roles=None)
		# A Press User (not a System Manager) from another team; create_test_user
		# grants all roles, which would sneak past the is_system_manager check.
		outsider = create_test_press_admin_team().user

		with user_context(outsider), self.assertRaises(frappe.PermissionError) as cm:
			team.cancel_invitation(invited)
		self.assertIn("Only team admin", str(cm.exception))
		self.assertEqual(len(get_invitations(team.name)), 1, "invitation should remain pending")

	def test_cancel_invitation_allowed_for_team_member_with_admin_access(self):
		from press.press.doctype.press_role.test_press_role import create_permission_role

		team = create_test_team()
		invited = frappe.mock("email")
		self._invite(team, invited, roles=None)

		admin_member = self._add_plain_member(team)
		admin_role = create_permission_role(team.name)
		admin_role.admin_access = 1
		admin_role.append("users", {"user": admin_member})
		admin_role.save(ignore_permissions=True)

		with user_context(admin_member):
			team.cancel_invitation(invited)
		self.assertEqual(len(get_invitations(team.name)), 0)

	def _add_plain_member(self, team, email=None):
		"""Add a Press User (not a System Manager) as a regular team member."""
		member = create_test_press_admin_team(email).user
		team.append("team_members", {"user": member, "role": ""})
		team.save(ignore_permissions=True)
		# save(ignore_permissions=True) leaves the flag on the doc, which would
		# bypass the only_admin guard and mask a broken admin check.
		team.flags.ignore_permissions = False
		return member

	def test_remove_team_member_rejected_for_member_without_admin_access(self):
		team = create_test_team()
		plain_member = self._add_plain_member(team)
		other_member = self._add_plain_member(team)

		with user_context(plain_member), self.assertRaises(frappe.PermissionError) as cm:
			team.remove_team_member(other_member)
		self.assertIn("Only team admin", str(cm.exception))
		self.assertTrue(
			frappe.db.exists("Team Member", {"parent": team.name, "user": other_member}),
			"membership should remain intact",
		)

	def test_remove_team_member_allowed_for_team_member_with_admin_access(self):
		from press.press.doctype.press_role.test_press_role import create_permission_role

		team = create_test_team()
		admin_member = self._add_plain_member(team)
		other_member = self._add_plain_member(team)
		admin_role = create_permission_role(team.name)
		admin_role.admin_access = 1
		admin_role.append("users", {"user": admin_member})
		admin_role.save(ignore_permissions=True)

		with user_context(admin_member):
			team.remove_team_member(other_member)
		self.assertFalse(frappe.db.exists("Team Member", {"parent": team.name, "user": other_member}))

	def test_member_without_admin_access_can_still_leave_team(self):
		team = create_test_team()
		plain_member = self._add_plain_member(team)

		with user_context(plain_member):
			leave_team(team.name)
		self.assertFalse(frappe.db.exists("Team Member", {"parent": team.name, "user": plain_member}))

	def test_invite_and_accept_custom_role_sets_member_role_to_role_title(self):
		from press.press.doctype.press_role.test_press_role import create_permission_role

		team = create_test_team()
		custom_role = create_permission_role(team.name)
		invited = frappe.mock("email")
		create_test_user(invited)

		key = self._invite(team, invited, roles=f'["{custom_role.name}"]')
		self._accept(invited, key)

		# invite_role_label resolves the Press Role name to its title for the
		# Team Member.role string field.
		self.assertEqual(
			frappe.db.get_value("Team Member", {"parent": team.name, "user": invited}, "role"),
			custom_role.title,
		)

	def test_invite_and_accept_custom_role_adds_member_to_press_role(self):
		"""The invite stores the selected role in Account Request.press_role.
		Accepting must assign that Press Role to the member — otherwise they
		join role-less and lose access to the team's sites."""
		from press.press.doctype.press_role.test_press_role import create_permission_role

		team = create_test_team()
		custom_role = create_permission_role(team.name)
		invited = frappe.mock("email")
		create_test_user(invited)

		key = self._invite(team, invited, roles=f'["{custom_role.name}"]')
		self._accept(invited, key)

		self.assertTrue(
			frappe.db.exists("Press Role User", {"parent": custom_role.name, "user": invited}),
			"accepted member should be added to the invited Press Role",
		)

	def test_accept_legacy_invite_with_press_roles_child_table_adds_member_to_press_role(self):
		"""Pending invites created before the invite rework stored roles in the
		press_roles child table instead of the press_role field. Accepting those
		must still assign the Press Role."""
		from press.press.doctype.press_role.test_press_role import create_permission_role

		team = create_test_team()
		custom_role = create_permission_role(team.name)
		invited = frappe.mock("email")
		create_test_user(invited)

		key = frappe.generate_hash(length=32)
		frappe.get_doc(
			{
				"doctype": "Account Request",
				"team": team.name,
				"email": invited,
				"invited_by": team.user,
				"request_key": key,
				"request_key_expiration_time": frappe.utils.add_days(frappe.utils.now_datetime(), 1),
				"press_roles": [{"press_role": custom_role.name}],
			}
		).insert(ignore_permissions=True)
		self._accept(invited, key)

		self.assertTrue(
			frappe.db.exists("Press Role User", {"parent": custom_role.name, "user": invited}),
			"accepted member should be added to the Press Role from the legacy child table",
		)

	def test_accept_team_invite_is_idempotent_for_existing_member(self):
		"""If the user is already on the team, accepting the invite clears the
		key and is a no-op instead of throwing a duplicate-member error."""
		team = create_test_team()
		invited = frappe.mock("email")
		create_test_user(invited)
		team.append("team_members", {"user": invited, "role": ""})
		team.save(ignore_permissions=True)

		key = frappe.generate_hash(length=32)
		account_request = frappe.get_doc(
			{
				"doctype": "Account Request",
				"team": team.name,
				"email": invited,
				"invited_by": team.user,
				"request_key": key,
				"request_key_expiration_time": frappe.utils.add_days(frappe.utils.now_datetime(), 1),
			}
		).insert(ignore_permissions=True)

		members_before = frappe.db.count("Team Member", {"parent": team.name, "user": invited})
		self._accept(invited, key)
		members_after = frappe.db.count("Team Member", {"parent": team.name, "user": invited})

		self.assertEqual(members_before, members_after, "should not duplicate the membership")
		self.assertFalse(frappe.db.get_value("Account Request", account_request.name, "request_key"))

	def test_accept_team_invite_rejected_when_session_user_is_not_invitee(self):
		team = create_test_team()
		invited = frappe.mock("email")
		create_test_user(invited)
		intruder = frappe.mock("email")
		create_test_user(intruder)

		key = self._invite(team, invited, roles=None)

		with user_context(intruder), self.assertRaises(frappe.ValidationError) as cm:
			accept_team_invite(key)
		self.assertIn("can't be accepted with the current account", str(cm.exception))
		self.assertFalse(frappe.db.exists("Team Member", {"parent": team.name, "user": intruder}))

	def test_accept_team_invite_adds_member_as_administrator(self):
		"""Adding the member triggers side effects a plain Press User invitee can't
		perform (e.g. an Email Group Member subscription), so acceptance must run
		as Administrator and restore the session afterwards. Regression for the
		elevation removed in f1a0e80ba."""
		team = create_test_team()
		invited = frappe.mock("email")
		create_test_user(invited)
		key = self._invite(team, invited, roles=None)

		session_user_while_creating = {}
		create_member = Team.create_user_for_member

		def record_session_user(self, *args, **kwargs):
			session_user_while_creating["user"] = frappe.session.user
			return create_member(self, *args, **kwargs)

		with (
			user_context(invited),
			patch.object(Team, "create_user_for_member", record_session_user),
		):
			accept_team_invite(key)
			self.assertEqual(frappe.session.user, invited)

		self.assertEqual(session_user_while_creating["user"], "Administrator")
		self.assertTrue(frappe.db.exists("Team Member", {"parent": team.name, "user": invited}))

	def test_accept_team_invite_keeps_the_browser_session_of_the_invitee(self):
		team = create_test_team()
		invited = frappe.mock("email")
		create_test_user(invited)
		key = self._invite(team, invited, roles=None)

		with browser_session(invited):
			accept_team_invite(key)
			self.assertEqual(saved_session(), (invited, "browser-session-id", invited))

	def test_accept_team_invite_recovers_from_quoted_printable_break_in_key(self):
		"""The invite URL is long enough that email transport wraps it with a
		quoted-printable soft break ("=" + newline). If that artifact leaks into
		the key (e.g. the recipient copies the link instead of clicking), accept
		must still resolve the right Account Request and add the member."""
		team = create_test_team()
		invited = frappe.mock("email")
		create_test_user(invited)

		key = self._create_invite(team, invited)
		# Soft break landing inside the key, as it appears in an undecoded link.
		corrupted_key = key[:3] + "=\n" + key[3:]

		with user_context(invited):
			accept_team_invite(corrupted_key)

		self.assertTrue(frappe.db.exists("Team Member", {"parent": team.name, "user": invited}))
		self.assertFalse(
			frappe.db.get_value("Account Request", {"team": team.name, "email": invited}, "request_key")
		)

	def test_pincode_is_correctly_set(self):
		"""Test if pincode is correctly set on account creation."""
		test_billing_details = frappe._dict(
			{
				"billing_name": "John Doe",
				"address": "Rose Street",
				"city": "Mumbai",
				"state": "Maharashtra",
				"postal_code": "40004",
				"country": "India",
			}
		)

		self.assertRaises(frappe.ValidationError, validate_pincode, test_billing_details)

		test_billing_details["postal_code"] = "400001"
		test_billing_details["state"] = "Karnataka"
		self.assertRaisesRegex(
			frappe.ValidationError,
			f"Postal Code {test_billing_details.postal_code} is not associated with {test_billing_details.state}",
			validate_pincode,
			test_billing_details,
		)


class TestSignsUpOnV2(TestCase):
	def test_india_erpnext_hrms_and_lending_signups_go_to_v2(self):
		self.assertTrue(_signs_up_on_v2("erpnext", "India", is_invitation=False))
		self.assertTrue(_signs_up_on_v2("hrms", "India", is_invitation=False))
		self.assertTrue(_signs_up_on_v2("lending", "India", is_invitation=False))

	def test_other_products_countries_and_invitations_stay_on_v1(self):
		self.assertFalse(_signs_up_on_v2("crm", "India", is_invitation=False))
		self.assertFalse(_signs_up_on_v2("hrms", "Germany", is_invitation=False))
		self.assertFalse(_signs_up_on_v2("hrms", "India", is_invitation=True))
		self.assertFalse(_signs_up_on_v2(None, "India", is_invitation=False))

	@patch("press.api.account.Central")
	def test_the_partner_consent_goes_to_v2(self, central):
		for consent in (1, 0):
			with self.subTest(consent=consent):
				account_request = Mock(agreed_to_partner_consent=consent)

				_get_v2_login_url(account_request, "Asha", "Rao", None)

				kwargs = central.return_value.create_signup.call_args.kwargs
				self.assertIs(kwargs["agreed_to_partner_consent"], bool(consent))


class TestSet2FARecoveryCodeReminders(TestCase):
	def setUp(self):
		self.team = create_test_team()
		create_test_user_2fa(self.team.user)

	def tearDown(self):
		frappe.db.rollback()

	def is_unsubscribed(self) -> int:
		return frappe.db.get_value("User 2FA", self.team.user, "unsubscribed_from_recovery_code_reminders")

	def test_the_string_sent_by_the_dashboard_switch_turns_reminders_off(self):
		with user_context(self.team.user):
			set_2fa_recovery_code_reminders("false")
		self.assertEqual(self.is_unsubscribed(), 1)

	def test_turning_reminders_back_on_resubscribes_the_user(self):
		frappe.db.set_value("User 2FA", self.team.user, "unsubscribed_from_recovery_code_reminders", 1)
		with user_context(self.team.user):
			set_2fa_recovery_code_reminders("true")
		self.assertEqual(self.is_unsubscribed(), 0)

	def test_setting_reminders_without_2fa_throws(self):
		other_team = create_test_team()
		with user_context(other_team.user):
			self.assertRaisesRegex(
				frappe.ValidationError,
				f"2FA is not enabled for {other_team.user}",
				set_2fa_recovery_code_reminders,
				True,
			)


class TestDisable2FA(TestCase):
	def setUp(self):
		self.team = create_test_team()
		self.totp_secret = pyotp.random_base32()
		create_test_user_2fa(self.team.user, totp_secret=self.totp_secret)

	def tearDown(self):
		frappe.db.rollback()

	def test_disabling_2fa_is_recorded_in_the_version_log(self):
		# Frappe skips versions in tests
		with user_context(self.team.user), patch.object(frappe, "in_test", False):
			disable_2fa(pyotp.TOTP(self.totp_secret).now())

		self.assertEqual(frappe.db.get_value("User 2FA", self.team.user, "enabled"), 0)
		version = frappe.get_last_doc("Version", {"ref_doctype": "User 2FA", "docname": self.team.user})
		changed = [field for field, _old, _new in json.loads(version.data)["changed"]]
		self.assertIn("enabled", changed)

	def test_disabling_2fa_with_a_wrong_code_keeps_it_enabled(self):
		with user_context(self.team.user):
			self.assertRaisesRegex(frappe.ValidationError, "code is incorrect", disable_2fa, "000000")
		self.assertEqual(frappe.db.get_value("User 2FA", self.team.user, "enabled"), 1)


class TestLoginViaFrappe(TestCase):
	def setUp(self):
		self.team = create_test_team()
		create_test_user_2fa(self.team.user)
		self.login_hook = Mock(side_effect=lambda code, state: on_login(Mock(user=self.team.user)))

	def tearDown(self):
		frappe.db.rollback()

	def login_via_frappe(self):
		"""Frappe's OAuth callback, with the provider round trip replaced by the login hook."""
		with user_context("Guest"), patch("press.overrides.oauth2_logins.login_via_frappe", self.login_hook):
			login_via_frappe("code", "state")

	def test_login_via_frappe_logs_in_a_user_with_2fa_without_the_press_2fa_code(self):
		self.login_via_frappe()
		self.login_hook.assert_called_once_with("code", "state")

	def test_other_logins_still_need_the_press_2fa_code_after_a_login_via_frappe(self):
		self.login_via_frappe()
		with user_context("Guest"):
			self.assertRaisesRegex(
				frappe.ValidationError,
				"Please re-login to verify your identity.",
				on_login,
				Mock(user=self.team.user),
			)


class TestFrappeEmployeeLogin(TestCase):
	def setUp(self):
		self.employee = create_test_team(email=f"{frappe.generate_hash(length=8)}@frappe.io").user
		frappe.db.set_single_value("Press Settings", "enforce_frappe_io_login_for_employees", 1)

	def tearDown(self):
		frappe.db.rollback()

	def log_in(self, user: str):
		with user_context("Guest"):
			on_login(Mock(user=user))

	def test_employee_password_login_is_blocked_when_frappe_io_login_is_required(self):
		self.assertRaisesRegex(
			frappe.AuthenticationError,
			"Frappe employees must log in with frappe.io. Double-click the .+ icon above.",
			self.log_in,
			self.employee,
		)

	def test_employee_can_log_in_with_frappe_io_when_frappe_io_login_is_required(self):
		login_hook = Mock(side_effect=lambda code, state: self.log_in(self.employee))
		with user_context("Guest"), patch("press.overrides.oauth2_logins.login_via_frappe", login_hook):
			login_via_frappe("code", "state")
		login_hook.assert_called_once_with("code", "state")

	def test_erpnext_com_employee_password_login_is_blocked_when_frappe_io_login_is_required(self):
		employee = create_test_team(email=f"{frappe.generate_hash(length=8)}@erpnext.com").user
		self.assertRaisesRegex(
			frappe.AuthenticationError,
			"Frappe employees must log in with frappe.io. Double-click the .+ icon above.",
			self.log_in,
			employee,
		)

	def test_non_employee_password_login_is_allowed_when_frappe_io_login_is_required(self):
		self.log_in(create_test_team().user)

	def test_employee_password_login_is_allowed_when_frappe_io_login_is_not_required(self):
		frappe.db.set_single_value("Press Settings", "enforce_frappe_io_login_for_employees", 0)
		self.log_in(self.employee)


class TestFrappeEmployeeSignup(TestCase):
	def setUp(self):
		frappe.db.set_single_value("Press Settings", "enforce_frappe_io_login_for_employees", 1)
		self.login_manager = Mock()

	def tearDown(self):
		frappe.db.rollback()

	def sign_up(self, email: str):
		key = frappe.generate_hash(length=32)
		frappe.get_doc(
			{
				"doctype": "Account Request",
				"email": email,
				"request_key": key,
				"request_key_expiration_time": frappe.utils.add_days(frappe.utils.now_datetime(), 1),
			}
		).insert(ignore_permissions=True)
		with (
			user_context("Guest"),
			patch.object(Team, "create_stripe_customer"),
			patch.object(frappe.local, "login_manager", self.login_manager, create=True),
		):
			return setup_account(key, first_name="Jane", country="India")

	def test_employee_signup_creates_the_team_and_sends_the_browser_to_frappe_io_login(self):
		employee = f"{frappe.generate_hash(length=8)}@frappe.io"
		self.assertEqual(self.sign_up(employee), {"redirect_url": "/f-login"})
		self.assertTrue(frappe.db.exists("Team", {"user": employee}))
		self.login_manager.login_as.assert_not_called()

	def test_non_employee_signup_logs_in_when_frappe_io_login_is_required(self):
		customer = frappe.mock("email")
		self.sign_up(customer)
		self.login_manager.login_as.assert_called_once_with(customer)

	def test_employee_signup_logs_in_when_frappe_io_login_is_not_required(self):
		frappe.db.set_single_value("Press Settings", "enforce_frappe_io_login_for_employees", 0)
		employee = f"{frappe.generate_hash(length=8)}@frappe.io"
		self.sign_up(employee)
		self.login_manager.login_as.assert_called_once_with(employee)


class TestReactivateAccount(TestCase):
	def setUp(self):
		self.team = create_test_team()
		self.team.db_set("enabled", 0)

	def tearDown(self):
		frappe.db.rollback()

	def is_enabled(self) -> int:
		return frappe.db.get_value("Team", self.team.name, "enabled")

	def test_logging_in_does_not_enable_a_disabled_account(self):
		with user_context(self.team.user):
			on_login(Mock(user=self.team.user))
		self.assertEqual(self.is_enabled(), 0)

	def test_reactivating_enables_the_account_the_user_disabled(self):
		with user_context(self.team.user):
			reactivate_account()
		self.assertEqual(self.is_enabled(), 1)

	def test_reactivating_keeps_the_browser_session_of_the_user(self):
		with browser_session(self.team.user):
			reactivate_account()
			self.assertEqual(saved_session(), (self.team.user, "browser-session-id", self.team.user))

	def test_belonging_to_another_team_does_not_hide_the_disabled_account(self):
		other_team = create_test_team()
		other_team.append("team_members", {"user": self.team.user})
		other_team.save()
		self.assertEqual(get_disabled_team_of_user(self.team.user), self.team.name)

	def test_a_child_team_is_never_mistaken_for_the_account(self):
		frappe.get_doc(
			{
				"doctype": "Team",
				"user": self.team.user,
				"parent_team": self.team.name,
				"country": self.team.country,
				"enabled": 1,
			}
		).insert(ignore_permissions=True)
		self.assertEqual(get_disabled_team_of_user(self.team.user), self.team.name)

	def test_reactivating_an_enabled_account_throws(self):
		self.team.db_set("enabled", 1)
		with user_context(self.team.user):
			self.assertRaisesRegex(
				frappe.ValidationError,
				"You don't have a disabled account to reactivate.",
				reactivate_account,
			)


class TestLoginWithFrappeIo(TestCase):
	def setUp(self):
		self.response = frappe.local.response
		frappe.local.response = frappe._dict({"docs": []})

	def tearDown(self):
		# Later tests append to response.docs, so give back the original response
		frappe.local.response = self.response
		frappe.db.rollback()

	@patch("press.api.account.get_frappe_io_auth_url", return_value="https://frappe.io/oauth")
	def test_login_with_frappe_io_redirects_to_frappe_io(self, _):
		login_with_frappe_io()

		self.assertEqual(frappe.local.response.type, "redirect")
		self.assertEqual(frappe.local.response.location, "https://frappe.io/oauth")

	@patch("press.api.account.get_frappe_io_auth_url", return_value=None)
	def test_login_with_frappe_io_redirects_home_without_social_login(self, _):
		login_with_frappe_io()

		self.assertEqual(frappe.local.response.location, "/")

	def test_tear_down_gives_back_the_original_response(self):
		self.tearDown()

		self.assertIs(frappe.local.response, self.response)

	def test_dashboard_login_route_redirects_to_login_endpoint(self):
		hooks = frappe.get_module("press.hooks")

		redirect = find(hooks.website_redirects, lambda r: r["source"] == "/dashboard/f-login")
		self.assertEqual(redirect["target"], "/api/method/press.api.account.login_with_frappe_io")
