# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json
from unittest.mock import MagicMock, patch

import frappe
from frappe.model.document import clear_document_cache
from frappe.tests.utils import FrappeTestCase
from frappe.utils.password import set_encrypted_password

from press.api.tests.test_troubleshoot import sign_in
from press.mcp.support_ticket import draft_ticket_reply
from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.troubleshoot_conversation import helpdesk
from press.press.doctype.troubleshoot_conversation.test_ticket_form import TicketFormTestCase
from press.press.doctype.troubleshoot_conversation.test_troubleshoot_conversation import (
	QUESTION,
	openai_response,
)
from press.press.doctype.troubleshoot_conversation.troubleshoot_conversation import TroubleshootConversation

REPLY_HELPDESK = "press.press.doctype.troubleshoot_conversation.ticket_reply.Helpdesk"
PAGE = "https://support.example.com/helpdesk/my-tickets/{}"


def fake_desk(status: str = "Open") -> MagicMock:
	"""A Helpdesk where the signed-in user raised ticket 81234 only."""
	desk = MagicMock()
	desk.own_ticket.side_effect = lambda email, ticket: (
		{"name": 81234, "subject": "Site is slow", "status": status} if ticket == 81234 else None
	)
	desk.page.side_effect = PAGE.format
	desk.add_reply.side_effect = lambda ticket, message, conversation: PAGE.format(ticket)
	return desk


class TestTicketReply(TicketFormTestCase):
	def setUp(self):
		super().setUp()
		self.desk = fake_desk()
		patcher = patch(REPLY_HELPDESK, side_effect=lambda: self.desk)
		patcher.start()
		self.addCleanup(patcher.stop)
		self.conversation = TroubleshootConversation(
			{
				"doctype": "Troubleshoot Conversation",
				"team": self.team.name,
				"user": self.team.user,
				"provider": "OpenAI",
				"resource_type": "Site",
				"resource": self.site,
			}
		).insert(ignore_permissions=True)
		self.conversation.add_message(QUESTION)

	def add_reply_draft(self, call_id: str, ticket: int = 81234) -> None:
		"""The model calls draft_ticket_reply, the tool answers, and the model replies."""
		call = {
			"id": call_id,
			"type": "function",
			"function": {"name": "draft_ticket_reply", "arguments": json.dumps({"ticket": ticket})},
		}
		self.conversation.add_response(
			openai_response({"role": "assistant", "tool_calls": [call]}, "tool_calls")
		)
		result = draft_ticket_reply(ticket, "The site's CPU hit its limit at 11:02.")
		self.conversation.add_message(
			{"role": "tool", "tool_call_id": call_id, "content": json.dumps(result)}
		)
		self.conversation.add_response(
			openai_response({"role": "assistant", "content": "I drafted a reply."}, "stop")
		)

	def test_draft_names_the_ticket_and_sends_nothing(self):
		draft = draft_ticket_reply(81234, "  The site's CPU hit its limit.  ")

		self.assertEqual(
			draft,
			{
				"ticket": 81234,
				"subject": "Site is slow",
				"url": PAGE.format(81234),
				"message": "The site's CPU hit its limit.",
			},
		)
		self.desk.own_ticket.assert_called_once_with(self.team.user, 81234)
		self.desk.add_reply.assert_not_called()

	def test_draft_refuses_a_ticket_the_user_did_not_raise(self):
		with self.assertRaisesRegex(frappe.ValidationError, "You have no support ticket 7"):
			draft_ticket_reply(7, "More context")

	def test_draft_refuses_a_closed_ticket(self):
		self.desk = fake_desk(status="Closed")
		with self.assertRaisesRegex(frappe.ValidationError, "Ticket 81234 is closed"):
			draft_ticket_reply(81234, "More context")

	def test_draft_refuses_an_empty_message(self):
		with self.assertRaisesRegex(frappe.ValidationError, "A reply needs a message"):
			draft_ticket_reply(81234, "   ")

	def test_chat_view_shows_the_reply_draft_under_the_answer_that_made_it(self):
		self.add_reply_draft("call-1")

		answer = self.conversation.chat_view()[-1]
		self.assertEqual(answer["ticket_reply"]["draft"], "call-1")
		self.assertEqual(answer["ticket_reply"]["ticket"], 81234)
		self.assertIsNone(answer["ticket_reply"]["sent"])
		self.assertIsNone(answer["ticket"])

	def test_sending_adds_the_users_version_and_marks_the_draft_sent(self):
		self.add_reply_draft("call-1")

		url = self.conversation.send_ticket_reply("call-1", "Edited by the user.")

		self.desk.add_reply.assert_called_once_with(81234, "Edited by the user.", self.conversation.name)
		self.assertEqual(self.conversation.chat_view()[-1]["ticket_reply"]["sent"], url)

	def test_a_second_click_adds_the_reply_only_once(self):
		self.add_reply_draft("call-1")

		first = self.conversation.send_ticket_reply("call-1", "Edited by the user.")
		second = self.conversation.send_ticket_reply("call-1", "Edited by the user.")

		self.assertEqual(first, second)
		self.desk.add_reply.assert_called_once()

	def test_sending_refuses_a_reply_this_conversation_did_not_draft(self):
		with self.assertRaisesRegex(frappe.ValidationError, "didn't draft that reply in this conversation"):
			self.conversation.send_ticket_reply("call-unknown", "More context")

	def test_sending_checks_the_ticket_again_and_refuses_one_closed_since_the_draft(self):
		self.add_reply_draft("call-1")
		self.desk = fake_desk(status="Closed")

		with self.assertRaisesRegex(frappe.ValidationError, "Ticket 81234 is closed"):
			self.conversation.send_ticket_reply("call-1", "Edited by the user.")
		self.desk.add_reply.assert_not_called()


class TestHelpdeskReply(FrappeTestCase):
	"""The real Helpdesk client, with only its HTTP call faked."""

	def setUp(self):
		super().setUp()
		self.team = create_test_team()
		sign_in(self.team.user, self.team.name)
		frappe.db.set_single_value("Press Settings", "helpdesk_api_key", "key")
		set_encrypted_password("Press Settings", "Press Settings", "secret", "helpdesk_api_secret")
		clear_document_cache("Press Settings", "Press Settings")

	def tearDown(self):
		frappe.flags.in_team_context = False
		if hasattr(frappe.local, "request"):
			del frappe.local.request
		frappe.set_user("Administrator")
		frappe.db.rollback()
		clear_document_cache("Press Settings", "Press Settings")

	def test_reply_goes_on_the_thread_as_a_customer_reply_naming_the_user(self):
		response = MagicMock(ok=True, json=MagicMock(return_value={"message": None}))
		with patch(f"{helpdesk.__name__}.requests.request", return_value=response) as request:
			url = helpdesk.Helpdesk().add_reply(81234, "**Checked** the logs", "abc123")

		method, endpoint = request.call_args.args
		body = request.call_args.kwargs["json"]
		self.assertEqual(
			(method, endpoint), ("POST", "https://support.frappe.io/api/resource/HD Ticket/81234/")
		)
		self.assertEqual(body["run_method"], "create_communication_via_contact")
		self.assertIn("<strong>Checked</strong>", body["message"])
		self.assertIn(f"sent by {self.team.user}", body["message"])
		# Support opens the chat from the line added after what the user wrote
		self.assertIn(f'<a href="{helpdesk.chat_link("abc123")}">Troubleshoot</a>', body["message"])
		self.assertTrue(helpdesk.chat_link("abc123").endswith("/dashboard/troubleshoot/abc123"))
		self.assertEqual(url, "https://support.frappe.io/helpdesk/my-tickets/81234")
