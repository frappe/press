# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.mcp.past_tickets import list_my_support_tickets, read_my_support_ticket
from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.troubleshoot_conversation.helpdesk import Helpdesk

HELPDESK = "press.mcp.past_tickets.Helpdesk"
REQUEST = "press.press.doctype.troubleshoot_conversation.helpdesk.requests.request"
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
THREAD = [
	{"sent_or_received": "Received", "content": "<p>Still down</p>", "creation": "2026-11-02 10:00:00.1"},
	{
		"sent_or_received": "Sent",
		"content": "<p>We restarted the bench.</p>",
		"creation": "2026-11-02 11:30:00",
	},
]


def fake_helpdesk(tickets: list[dict] | None = None, own: dict | None = None) -> MagicMock:
	helpdesk = MagicMock(url="https://support.example.com")
	helpdesk.tickets_raised_by.return_value = tickets or []
	helpdesk.own_ticket.return_value = own
	helpdesk.thread.return_value = THREAD
	return helpdesk


def bare_helpdesk() -> Helpdesk:
	helpdesk = Helpdesk.__new__(Helpdesk)
	helpdesk.url, helpdesk.headers = "https://support.example.com", {}
	return helpdesk


def ok(data) -> MagicMock:
	response = MagicMock(ok=True)
	response.json.return_value = {"data": data}
	return response


class TestPastTickets(FrappeTestCase):
	def setUp(self):
		self.team = create_test_team()
		frappe.set_user(self.team.user)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_list_reads_only_the_signed_in_users_tickets(self):
		helpdesk = fake_helpdesk([TICKET])
		with patch(HELPDESK, return_value=helpdesk):
			result = list_my_support_tickets()

		helpdesk.tickets_raised_by.assert_called_once_with(self.team.user, 10)
		ticket = result["tickets"][0]
		self.assertEqual(ticket["url"], "https://support.example.com/helpdesk/my-tickets/41")
		self.assertEqual(ticket["excerpt"], "My site returns 502")

	def test_read_gives_the_thread_oldest_first_with_who_wrote_each_email(self):
		helpdesk = fake_helpdesk(own=TICKET)
		with patch(HELPDESK, return_value=helpdesk):
			result = read_my_support_ticket(41)

		helpdesk.own_ticket.assert_called_once_with(self.team.user, 41)
		self.assertEqual(
			result["thread"],
			[
				{"from": "user", "at": "2026-11-02 10:00", "text": "Still down"},
				{"from": "support", "at": "2026-11-02 11:30", "text": "We restarted the bench."},
			],
		)

	def test_read_refuses_a_ticket_the_user_didnt_raise_without_reading_its_thread(self):
		helpdesk = fake_helpdesk(own=None)
		with (
			patch(HELPDESK, return_value=helpdesk),
			self.assertRaisesRegex(frappe.ValidationError, "You have no support ticket 99"),
		):
			read_my_support_ticket(99)
		helpdesk.thread.assert_not_called()

	def test_administrator_is_refused_rather_than_reading_tickets(self):
		frappe.set_user("Administrator")
		with (
			patch(HELPDESK) as helpdesk,
			self.assertRaisesRegex(frappe.ValidationError, "Only a signed-in dashboard user"),
		):
			list_my_support_tickets()
		helpdesk.assert_not_called()

	def test_helpdesk_finds_a_ticket_only_by_its_number_and_the_users_email(self):
		with patch(REQUEST, return_value=ok([])) as request:
			self.assertIsNone(bare_helpdesk().own_ticket("user@example.com", 41))

		filters = json.loads(request.call_args.kwargs["params"]["filters"])
		self.assertEqual(filters, [["name", "=", 41], ["raised_by", "=", "user@example.com"]])

	def test_helpdesk_thread_reads_emails_oldest_first_and_never_agent_comments(self):
		with patch(REQUEST, return_value=ok(THREAD)) as request:
			bare_helpdesk().thread(41)

		path, params = request.call_args.args[1], request.call_args.kwargs["params"]
		self.assertEqual(path, "https://support.example.com/api/resource/Communication")
		self.assertEqual(params["order_by"], "creation asc")
		self.assertIn(["communication_type", "=", "Communication"], json.loads(params["filters"]))
