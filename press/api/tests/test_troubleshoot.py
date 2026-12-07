# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.model.document import clear_document_cache
from frappe.tests.utils import FrappeTestCase
from frappe.utils.password import set_encrypted_password

from press.api.troubleshoot import JOB_TIMEOUT_SECONDS, get_conversation, reply
from press.overrides import before_request
from press.press.doctype.press_role.test_press_role import create_test_site_record, create_user
from press.press.doctype.site_plan.test_site_plan import create_test_plan
from press.press.doctype.subscription.test_subscription import create_test_subscription
from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.troubleshoot_conversation.troubleshoot_conversation import (
	TroubleshootConversation,
)
from press.press.doctype.troubleshoot_settings.test_troubleshoot_settings import configure_prompts

QUESTION = "My site is slow since 11am"


def configure_model(**settings):
	"""Point Troubleshoot at a fake OpenAI-compatible endpoint, with test prompts."""
	values = {
		"troubleshoot_provider": "OpenAI",
		"troubleshoot_base_url": "https://inference.example.com/openai/v1",
		"troubleshoot_model": "test-model",
		**settings,
	}
	frappe.db.set_single_value("Press Settings", values)
	set_encrypted_password("Press Settings", "Press Settings", "test-key", "troubleshoot_api_key")
	clear_document_cache("Press Settings", "Press Settings")
	configure_prompts()


def enable_troubleshoot(team: str, plan: str | None = None):
	"""Turn Troubleshoot on for a team, and give it the paid site it needs to use it."""
	frappe.db.set_value("Team", team, "troubleshoot_enabled", 1)
	site = f"paid-{frappe.generate_hash(length=6)}.example.com"
	create_test_site_record(site, site.split(".")[0], team)
	create_test_subscription(site, plan or create_test_plan("Site").name, team)


def sign_in(user: str, team: str):
	"""Sign in with the team picked in the dashboard, the way a request does."""
	frappe.set_user(user)
	frappe.local.request = frappe._dict(method="POST", headers={"X-Press-Team": team})
	before_request()


@patch("press.api.troubleshoot.frappe.enqueue_doc")
class TestTroubleshootReply(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_team()
		enable_troubleshoot(self.team.name)
		configure_model()
		sign_in(self.team.user, self.team.name)

	def tearDown(self):
		frappe.flags.in_team_context = False
		if hasattr(frappe.local, "request"):
			del frappe.local.request
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_reply_stores_the_question_and_queues_the_answer(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]

		conversation = TroubleshootConversation("Troubleshoot Conversation", name)
		self.assertEqual(
			(conversation.status, conversation.user, conversation.team, conversation.provider),
			("Running", self.team.user, self.team.name, "OpenAI"),
		)
		self.assertEqual(conversation.transcript(), [{"role": "user", "content": QUESTION}])
		enqueue_doc.assert_called_once_with(
			"Troubleshoot Conversation", name, "run", timeout=JOB_TIMEOUT_SECONDS, enqueue_after_commit=True
		)

	def test_reply_is_refused_while_the_team_flag_is_off(self, enqueue_doc):
		frappe.db.set_value("Team", self.team.name, "troubleshoot_enabled", 0)
		sign_in(self.team.user, self.team.name)

		with self.assertRaisesRegex(frappe.PermissionError, "Troubleshoot is not enabled for this team"):
			reply(message=QUESTION)
		enqueue_doc.assert_not_called()

	def test_reply_is_refused_when_the_model_is_not_set_up(self, enqueue_doc):
		configure_model(troubleshoot_model=None)

		with self.assertRaisesRegex(frappe.ValidationError, "Troubleshoot's model isn't set up"):
			reply(message=QUESTION)

	def test_reply_is_refused_when_a_prompt_is_not_set_up(self, enqueue_doc):
		configure_prompts(system_prompt="")

		with self.assertRaisesRegex(frappe.ValidationError, "Troubleshoot's prompts aren't set up"):
			reply(message=QUESTION)
		enqueue_doc.assert_not_called()

	def test_reply_is_refused_while_the_last_answer_is_still_running(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]

		with self.assertRaisesRegex(frappe.ValidationError, "still answering the last question"):
			reply(message="And the database?", conversation=name)

	def test_retry_needs_a_failed_answer(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		frappe.db.set_value("Troubleshoot Conversation", name, "status", "Idle")

		with self.assertRaisesRegex(frappe.ValidationError, "no failed answer to retry"):
			reply(conversation=name)

	def test_reply_refuses_a_site_of_another_team(self, enqueue_doc):
		elsewhere = f"elsewhere-{frappe.generate_hash(length=6)}.example.com"
		create_test_site_record(elsewhere, elsewhere.split(".")[0], create_test_team().name)

		with self.assertRaisesRegex(frappe.PermissionError, f"You don't have access to Site {elsewhere}"):
			reply(message=QUESTION, site=elsewhere)

	def test_a_team_member_cannot_read_another_members_conversation(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		member = create_user(f"{frappe.generate_hash(length=8)}@example.com").name
		# Reload: self.team predates the flag, and saving it would turn the flag off
		team = frappe.get_doc("Team", self.team.name)
		team.append("team_members", {"user": member})
		team.save()
		sign_in(member, self.team.name)

		with self.assertRaisesRegex(frappe.PermissionError, "Not permitted"):
			get_conversation(name)
