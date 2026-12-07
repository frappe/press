# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.troubleshoot_settings.troubleshoot_settings import check_prompts, get_prompt

# Stand-ins: the real prompts live only in Troubleshoot Settings
TEST_PROMPTS = {
	"system_prompt": "Help the team {team}. {resource}",
	"time_prompt": "The time is {now}.",
	"press_map_prompt": "A site runs on a bench.",
	"ticket_prompt": "Always set the module.",
	"wrap_up_prompt": "Draft a ticket now, or call no tool.",
	"final_round_prompt": "Answer now with what you found.",
}


def configure_prompts(**prompts: str):
	"""Save the test prompts in Troubleshoot Settings, with `prompts` in place of some."""
	frappe.db.set_single_value("Troubleshoot Settings", {**TEST_PROMPTS, **prompts})
	frappe.clear_document_cache("Troubleshoot Settings", "Troubleshoot Settings")


class TestTroubleshootSettings(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()
		frappe.clear_document_cache("Troubleshoot Settings", "Troubleshoot Settings")

	def test_an_empty_prompt_is_refused_by_name(self):
		configure_prompts(press_map_prompt="  ")

		with self.assertRaisesRegex(
			frappe.ValidationError, "fill in Press Map Prompt in Troubleshoot Settings"
		):
			check_prompts()
		with self.assertRaisesRegex(frappe.ValidationError, "prompts aren't set up"):
			get_prompt("press_map_prompt")

	def test_a_saved_prompt_is_used(self):
		configure_prompts(final_round_prompt="Answer now.")

		self.assertEqual(get_prompt("final_round_prompt"), "Answer now.")

	def test_only_the_named_placeholders_are_filled(self):
		configure_prompts(system_prompt='Team {team}, {resource}, JSON like {"a": 1}')

		self.assertEqual(
			get_prompt("system_prompt", team="Acme", resource="no site"),
			'Team Acme, no site, JSON like {"a": 1}',
		)
