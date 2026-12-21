# Copyright (c) 2020, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.team.test_team import create_test_team

REASON = "Debug a failed site update"


class TestTeamMemberImpersonation(FrappeTestCase):
	def setUp(self):
		self.team = create_test_team()
		self.user = self.team.user
		self.member = self.team.append("team_members", {"user": self.user})
		self.team.save()
		self.login_manager = Mock()
		self.sendmail = Mock()

	def tearDown(self):
		frappe.db.rollback()

	def impersonate(self):
		with (
			patch.object(frappe.local, "login_manager", self.login_manager, create=True),
			patch("frappe.sendmail", self.sendmail),
		):
			self.team.impersonate(self.member.name, REASON)

	def test_impersonation_marks_the_session_as_impersonated(self):
		self.impersonate()
		self.login_manager.impersonate.assert_called_once_with(self.user)
		self.login_manager.login_as.assert_not_called()

	def test_impersonation_logs_the_activity_of_the_impersonated_user(self):
		self.impersonate()
		self.assertTrue(frappe.db.exists("Activity Log", {"user": self.user, "operation": "Impersonate"}))

	def test_impersonation_creates_a_notification_with_the_reason_for_the_impersonated_user(self):
		self.impersonate()
		subject = frappe.db.get_value("Notification Log", {"for_user": self.user, "type": "Alert"}, "subject")
		self.assertIn(REASON, str(subject))

	def test_impersonation_sends_an_email_with_the_reason_to_the_impersonated_user(self):
		self.impersonate()
		email = self.sendmail.call_args.kwargs
		self.assertEqual(email["recipients"], self.user)
		message = frappe.get_template(f"templates/emails/{email['template']}.html").render(email["args"])
		self.assertIn("A member of the Frappe Cloud team signed in to your account", message)
		self.assertIn(REASON, message)
		self.assertNotIn(frappe.session.user, message)
