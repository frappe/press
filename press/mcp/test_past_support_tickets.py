# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.mcp.support_ticket import get_my_past_support_tickets
from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.troubleshoot_conversation.helpdesk import Helpdesk

HELPDESK = "press.mcp.support_ticket.Helpdesk"
TICKET = {
	"name": 41,
	"subject": "Site down",
	"status": "Closed",
	"ticket_type": "Incident",
	"opening_date": "2026-11-02",
	"resolution_date": "2026-11-03 10:00:00",
	"description": "<p>My site returns <b>502</b></p>",
	"resolution_details": None,
}


def fake_helpdesk(tickets: list[dict], replies: list[dict]) -> MagicMock:
	helpdesk = MagicMock(url="https://support.example.com")
	helpdesk.tickets_raised_by.return_value = tickets
	helpdesk.staff_replies.return_value = replies
	return helpdesk


class TestPastSupportTickets(FrappeTestCase):
	def setUp(self):
		self.team = create_test_team()
		frappe.set_user(self.team.user)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_reads_only_the_signed_in_users_tickets_with_supports_newest_reply(self):
		replies = [
			{"reference_name": 41, "content": "<p>We restarted the bench.</p>"},
			{"reference_name": 41, "content": "<p>Looking into it.</p>"},
		]
		helpdesk = fake_helpdesk([TICKET], replies)
		with patch(HELPDESK, return_value=helpdesk):
			result = get_my_past_support_tickets()

		helpdesk.tickets_raised_by.assert_called_once_with(self.team.user, 10)
		helpdesk.staff_replies.assert_called_once_with([41])
		ticket = result["tickets"][0]
		self.assertEqual(ticket["url"], "https://support.example.com/helpdesk/my-tickets/41")
		self.assertEqual(ticket["description"], "My site returns 502")
		self.assertEqual(ticket["last_support_reply"], "We restarted the bench.")
		self.assertEqual(ticket["resolution"], "")

	def test_a_user_without_tickets_gets_none_and_no_reply_lookup(self):
		helpdesk = fake_helpdesk([], [])
		with patch(HELPDESK, return_value=helpdesk):
			self.assertEqual(get_my_past_support_tickets(), {"tickets": []})
		helpdesk.staff_replies.assert_not_called()

	def test_administrator_is_refused_rather_than_reading_tickets(self):
		frappe.set_user("Administrator")
		with (
			patch(HELPDESK) as helpdesk,
			self.assertRaisesRegex(frappe.ValidationError, "Only a signed-in dashboard user"),
		):
			get_my_past_support_tickets()
		helpdesk.assert_not_called()

	def test_helpdesk_filters_tickets_by_the_exact_email(self):
		helpdesk = Helpdesk.__new__(Helpdesk)
		helpdesk.url, helpdesk.headers = "https://support.example.com", {}
		response = MagicMock(ok=True)
		response.json.return_value = {"data": []}
		with patch("press.press.doctype.troubleshoot_conversation.helpdesk.requests.request") as request:
			request.return_value = response
			helpdesk.tickets_raised_by("user@example.com", 10)

		params = request.call_args.kwargs["params"]
		self.assertEqual(request.call_args.args[1], "https://support.example.com/api/resource/HD Ticket")
		self.assertEqual(json.loads(params["filters"]), [["raised_by", "=", "user@example.com"]])
		self.assertEqual(params["limit_page_length"], 10)
