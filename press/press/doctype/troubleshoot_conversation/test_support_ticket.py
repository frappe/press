# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json
import unittest
from unittest.mock import MagicMock, patch

import frappe
from frappe.model.document import clear_document_cache
from frappe.tests.utils import FrappeTestCase
from frappe.utils.password import set_encrypted_password

from press.api.tests.test_troubleshoot import sign_in
from press.mcp import frappe_mcp
from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.troubleshoot_conversation import helpdesk, ticket_form
from press.press.doctype.troubleshoot_conversation.test_ticket_form import TicketFormTestCase
from press.press.doctype.troubleshoot_conversation.test_troubleshoot_conversation import (
	QUESTION,
	openai_response,
)
from press.press.doctype.troubleshoot_conversation.troubleshoot_conversation import TroubleshootConversation

CONVERSATION_HELPDESK = "press.press.doctype.troubleshoot_conversation.troubleshoot_conversation.Helpdesk"


class TestSupportTicket(TicketFormTestCase):
	def setUp(self):
		super().setUp()
		patcher = patch(CONVERSATION_HELPDESK, return_value=self.helpdesk)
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

	def add_draft(self, call_id: str, subject: str) -> None:
		"""The model calls draft_support_ticket, the tool answers, and the model replies."""
		call = {
			"id": call_id,
			"type": "function",
			"function": {"name": "draft_support_ticket", "arguments": "{}"},
		}
		self.conversation.add_response(
			openai_response({"role": "assistant", "tool_calls": [call]}, "tool_calls")
		)
		result = {
			"subject": subject,
			"description": "Checked the logs.",
			"fields": {"custom_app": "Frappe Cloud"},
		}
		self.conversation.add_message(
			{"role": "tool", "tool_call_id": call_id, "content": json.dumps(result)}
		)
		self.conversation.add_response(
			openai_response({"role": "assistant", "content": "I drafted a ticket."}, "stop")
		)

	def file(self, draft: str, subject: str = "Site is slow") -> str:
		return self.conversation.file_support_ticket(
			draft, subject, "Edited by the user.", {"ticket_type": "Bug"}
		)

	def test_chat_view_shows_the_draft_under_the_answer_that_made_it(self):
		self.add_draft("call-1", "Site is slow")

		self.assertEqual(
			self.conversation.chat_view()[-1]["ticket"],
			{
				"draft": "call-1",
				"subject": "Site is slow",
				"description": "Checked the logs.",
				"fields": {"custom_app": "Frappe Cloud"},
				"filed": None,
			},
		)

	def test_filing_sends_what_the_user_submitted_and_marks_the_draft_filed(self):
		self.add_draft("call-1", "Site is slow")

		url = self.file("call-1", subject="Site is slow since 11am")

		self.helpdesk.file_ticket.assert_called_once_with(
			{
				"subject": "Site is slow since 11am",
				"description": ticket_form.resource_line("Site", self.site) + "Edited by the user.",
				"custom_app": "Frappe Cloud",
				"custom_reference_module": "Custom",
				"ticket_type": "Bug",
			},
			self.conversation.name,
		)
		self.assertEqual(self.conversation.chat_view()[-1]["ticket"]["filed"], url)

	def test_a_second_click_returns_the_same_ticket_without_filing_again(self):
		self.add_draft("call-1", "Site is slow")

		first, second = self.file("call-1"), self.file("call-1")

		self.assertEqual(first, second)
		self.helpdesk.file_ticket.assert_called_once()

	def test_each_draft_in_a_conversation_files_its_own_ticket(self):
		self.add_draft("call-1", "Site is slow")
		self.add_draft("call-2", "Backups fail")

		self.assertNotEqual(self.file("call-1"), self.file("call-2", subject="Backups fail"))

	def test_filing_refuses_a_draft_this_conversation_did_not_make(self):
		with self.assertRaisesRegex(frappe.ValidationError, "didn't draft that ticket in this conversation"):
			self.file("call-unknown")


class TestHelpdeskFiling(FrappeTestCase):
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

	def test_ticket_is_raised_by_the_user_not_the_service_account_from_the_portal(self):
		response = MagicMock(ok=True, json=MagicMock(return_value={"data": {"name": "81234"}}))
		ticket = {"subject": "Slow", "description": "**Checked**", "custom_app": "Frappe Cloud"}
		with patch(f"{helpdesk.__name__}.requests.request", return_value=response) as request:
			url = helpdesk.Helpdesk().file_ticket(ticket, "abc123")

		method, endpoint = request.call_args.args
		doc = request.call_args.kwargs["json"]
		self.assertEqual((method, endpoint), ("POST", "https://support.frappe.io/api/resource/HD Ticket"))
		self.assertEqual(
			(doc["raised_by"], doc["source"], doc["custom_app"]), (self.team.user, "Portal", "Frappe Cloud")
		)
		self.assertIn("<strong>Checked</strong>", doc["description"])
		self.assertIn(f'<a href="{helpdesk.chat_link("abc123")}">Troubleshoot</a>', doc["description"])
		self.assertEqual(url, "https://support.frappe.io/helpdesk/my-tickets/81234")

	def test_a_refusal_names_helpdesks_reason(self):
		reason = "User <strong>bot</strong> does not have doctype access via role permission for document HD Ticket"
		body = {"_server_messages": json.dumps([json.dumps({"message": reason})])}
		response = MagicMock(ok=False, status_code=403, json=MagicMock(return_value=body))
		ticket = {"subject": "Slow", "description": "Checked", "custom_app": "Frappe Cloud"}
		with (
			patch(f"{helpdesk.__name__}.requests.request", return_value=response),
			self.assertRaisesRegex(frappe.ValidationError, "returned 403 for /api/resource/HD Ticket: User"),
		):
			helpdesk.Helpdesk().file_ticket(ticket, "abc123")


@unittest.skipUnless(frappe_mcp, "the tool registry needs frappe-mcp")
class TestToolAnnotations(unittest.TestCase):
	def test_the_draft_tools_are_the_only_ones_not_marked_read_only(self):
		from press.mcp import runner

		writers = [
			name
			for name, tool in runner.registry().items()
			if not (tool.get("annotations") or {}).get("readOnlyHint")
		]

		self.assertCountEqual(writers, ["draft_support_ticket", "draft_ticket_reply"])
