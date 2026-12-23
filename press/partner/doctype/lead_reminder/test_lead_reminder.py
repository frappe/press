# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from contextlib import contextmanager
from email import message_from_string
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, getdate, today

from press.api.partner import (
	delete_lead_reminder,
	get_lead_reminders,
	save_lead_reminder,
	update_followup_details,
)
from press.partner.doctype.lead_reminder.lead_reminder import send_due_reminders
from press.press.doctype.team.test_team import create_test_press_admin_team

SENDMAIL = "press.partner.doctype.lead_reminder.lead_reminder.frappe.sendmail"


class TestLeadReminder(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		self.other_team = create_test_press_admin_team()
		self.lead = frappe.get_doc(
			{
				"doctype": "Partner Lead",
				"lead_name": "Test Lead",
				"organization_name": "Reminder Org",
				"partner_team": self.team.name,
				"status": "Open",
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	@contextmanager
	def as_partner(self, team=None):
		team = team or self.team
		frappe.set_user(team.user)
		frappe.local.request = frappe._dict(method="POST", headers={"X-Press-Team": team.name})
		try:
			yield
		finally:
			del frappe.local.request
			frappe.set_user("Administrator")

	def save_reminder(self, date, contact="Dan", id=None, team=None, user=None):
		details = {"date": date, "contact": contact, "user": user, "note": "Ask about <b>pricing</b>"}
		with self.as_partner(team):
			save_lead_reminder(self.lead.name, details, id)

	def log_followup(self, **details):
		details = {"followup_date": today(), "followup_by": self.team.user, "spoke_to": "Dan", **details}
		with self.as_partner():
			update_followup_details("", self.lead.name, details)

	def reminders(self) -> list[dict]:
		with self.as_partner():
			return get_lead_reminders(self.lead.name)

	def contacts(self) -> list[str]:
		return [reminder["contact"] for reminder in self.reminders()]

	def followups(self) -> list:
		return frappe.get_doc("Partner Lead", self.lead.name).followup

	def sent_recipients(self) -> list[str]:
		"""Run the job and return who it mailed about this test's lead."""
		with patch(SENDMAIL) as sendmail:
			send_due_reminders()
		calls = [call.kwargs for call in sendmail.call_args_list]
		return [call["recipients"][0] for call in calls if self.lead.name in call["args"]["link"]]

	def test_adding_a_reminder_does_not_log_a_followup(self):
		self.save_reminder(add_days(today(), 3))
		self.assertEqual(self.contacts(), ["Dan"])
		self.assertEqual(self.followups(), [])

	def test_reminders_are_listed_soonest_first(self):
		self.save_reminder(add_days(today(), 5), "Late")
		self.save_reminder(today(), "Soon")
		self.assertEqual(self.contacts(), ["Soon", "Late"])
		self.assertEqual([reminder["is_due"] for reminder in self.reminders()], [True, False])

	def test_due_reminder_is_mailed_once_to_whoever_set_it(self):
		self.save_reminder(today())
		self.assertEqual(self.sent_recipients(), [self.team.user])
		self.assertEqual(self.sent_recipients(), [])

	def test_reminder_missed_on_an_earlier_day_is_still_sent(self):
		self.save_reminder(today())
		frappe.db.set_value("Lead Reminder", self.reminders()[0]["name"], "date", add_days(today(), -3))
		self.assertEqual(self.sent_recipients(), [self.team.user])

	def test_future_reminder_is_not_sent(self):
		self.save_reminder(add_days(today(), 1))
		self.assertEqual(self.sent_recipients(), [])

	def test_closed_lead_shows_and_sends_no_reminders(self):
		self.save_reminder(today())
		for status in ("Won", "Lost", "Junk", "Closed"):
			frappe.db.set_value("Partner Lead", self.lead.name, "status", status)
			self.assertIsNone(self.reminders(), status)
			self.assertEqual(self.sent_recipients(), [], status)

	def test_reminder_goes_to_the_team_owner_when_the_user_left_the_team(self):
		frappe.db.set_value("User", self.other_team.user, "user_type", "Website User")
		self.save_reminder(today())
		frappe.db.set_value("Lead Reminder", self.reminders()[0]["name"], "user", self.other_team.user)
		self.assertEqual(self.sent_recipients(), [self.team.user])

	def test_reminder_with_no_one_left_to_mail_is_closed_without_retrying(self):
		self.save_reminder(today())
		frappe.db.set_value("User", self.team.user, "enabled", 0)
		self.assertEqual(self.sent_recipients(), [])
		self.assertEqual(frappe.db.get_value("Lead Reminder", self.reminders()[0]["name"], "sent"), 1)

	def test_reminder_email_cannot_go_to_someone_outside_the_lead_team(self):
		error = "Reminder emails can only go to members of the lead's team"
		with self.assertRaisesRegex(frappe.ValidationError, error):
			self.save_reminder(today(), user="Administrator")
		with self.assertRaisesRegex(frappe.ValidationError, error):
			self.log_followup(followup_by=self.other_team.user, reminder_date=today())
		self.assertEqual(self.reminders(), [])
		self.assertEqual(self.followups(), [])

	def test_reminder_set_for_today_is_checked_every_hour(self):
		job = "press.partner.doctype.lead_reminder.lead_reminder.send_due_reminders"
		self.assertIn(job, frappe.get_hooks("scheduler_events")["hourly"])

	def test_failed_reminder_stays_unsent_for_the_next_run(self):
		self.save_reminder(today())
		with patch(SENDMAIL, side_effect=ValueError):
			send_due_reminders()
		self.assertEqual(self.sent_recipients(), [self.team.user])

	def test_only_a_changed_date_sends_a_reminder_again(self):
		self.save_reminder(today())
		self.sent_recipients()
		name = self.reminders()[0]["name"]
		self.save_reminder(today(), "Jane", id=name)
		self.assertEqual(self.contacts(), ["Jane"])
		self.assertEqual(self.sent_recipients(), [])
		self.save_reminder(add_days(today(), 2), id=name)
		self.save_reminder(today(), id=name)
		self.assertEqual(self.sent_recipients(), [self.team.user])

	def test_reminder_needs_a_date_that_is_not_in_the_past(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Reminder date cannot be in the past"):
			self.save_reminder(add_days(today(), -1))
		with self.assertRaisesRegex(frappe.ValidationError, "Choose a date for the reminder"):
			self.save_reminder("")

	def test_logging_a_reminder_closes_only_that_reminder(self):
		self.save_reminder(today(), "Dan")
		self.save_reminder(today(), "Jane")
		dan = next(reminder for reminder in self.reminders() if reminder["contact"] == "Dan")
		self.log_followup(reminder=dan["name"])
		self.assertEqual(self.contacts(), ["Jane"])
		self.assertEqual(len(self.followups()), 1)

	def test_logging_a_followup_on_its_own_closes_no_reminder(self):
		self.save_reminder(today())
		self.log_followup()
		self.assertEqual(self.contacts(), ["Dan"])

	def test_followup_can_set_the_next_reminder(self):
		self.log_followup(reminder_date=add_days(today(), 4))
		reminder = self.reminders()[0]
		self.assertEqual(reminder["date"], getdate(add_days(today(), 4)))
		self.assertEqual((reminder["contact"], reminder["user"]), ("Dan", self.team.user))

	def test_followup_is_still_saved_when_its_reminder_was_closed_in_another_tab(self):
		self.save_reminder(today())
		name = self.reminders()[0]["name"]
		with self.as_partner():
			delete_lead_reminder(self.lead.name, name)
		self.log_followup(reminder=name, discussion="Typed in the other tab")
		self.assertEqual(self.reminders(), [])
		self.assertEqual([followup.discussion for followup in self.followups()], ["Typed in the other tab"])

	def test_removed_reminder_cannot_be_removed_again(self):
		self.save_reminder(today())
		name = self.reminders()[0]["name"]
		with self.as_partner():
			delete_lead_reminder(self.lead.name, name)
			with self.assertRaisesRegex(frappe.ValidationError, "This reminder no longer exists"):
				delete_lead_reminder(self.lead.name, name)

	def test_another_team_cannot_see_or_change_reminders(self):
		self.save_reminder(today())
		name = self.reminders()[0]["name"]
		with self.as_partner(self.other_team):
			self.assertIsNone(get_lead_reminders(self.lead.name))
			with self.assertRaisesRegex(frappe.ValidationError, "permission to change this reminder"):
				delete_lead_reminder(self.lead.name, name)
		with self.assertRaisesRegex(frappe.ValidationError, "permission to change this reminder"):
			self.save_reminder(today(), team=self.other_team)
		self.assertEqual(self.contacts(), ["Dan"])

	def test_mail_escapes_the_note_and_links_to_the_reminder(self):
		self.save_reminder(today())
		name = self.reminders()[0]["name"]
		send_due_reminders()
		message = message_from_string(frappe.get_last_doc("Email Queue").message)
		html_part = next(part for part in message.walk() if part.get_content_type() == "text/html")
		html = html_part.get_payload(decode=True).decode()
		self.assertIn(f"/dashboard/partner-lead/{self.lead.name}/deal-info?reminder={name}", html)
		self.assertIn("Ask about &lt;b&gt;pricing&lt;/b&gt;", html)
