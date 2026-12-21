# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.troubleshoot_settings.troubleshoot_settings import (
	check_settings,
	get_prompt,
	token_cost,
)

# Stand-ins: the real prompts live only in Troubleshoot Settings
TEST_PROMPTS = {
	"system_prompt": "Help the team {team}. {resource}",
	"time_prompt": "The time is {now}.",
	"press_map_prompt": "A site runs on a bench.",
	"ticket_prompt": "Always set the module.",
	"wrap_up_prompt": "Draft a ticket now, or call no tool.",
	"final_round_prompt": "Answer now with what you found.",
}
# USD per million tokens, and a team may spend 10% of its paid plans' monthly price, or at least $1
TEST_USAGE = {
	"monthly_limit_percent": 10,
	"min_monthly_allowance": 1,
	"input_token_price": 2.0,
	"cached_input_token_price": 0.5,
	"output_token_price": 8.0,
}


def configure_settings(**values):
	"""Save the test prompts and prices in Troubleshoot Settings, with `values` in place of some."""
	frappe.db.set_single_value("Troubleshoot Settings", {**TEST_PROMPTS, **TEST_USAGE, **values})
	frappe.clear_document_cache("Troubleshoot Settings", "Troubleshoot Settings")


class TestTroubleshootSettings(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()
		frappe.clear_document_cache("Troubleshoot Settings", "Troubleshoot Settings")

	def test_an_empty_prompt_is_refused_by_name(self):
		configure_settings(press_map_prompt="  ")

		with self.assertRaisesRegex(
			frappe.ValidationError, "fill in Press Map Prompt in Troubleshoot Settings"
		):
			check_settings()
		with self.assertRaisesRegex(frappe.ValidationError, "Troubleshoot isn't set up"):
			get_prompt("press_map_prompt")

	def test_an_empty_price_is_refused_by_name(self):
		configure_settings(output_token_price=0)

		with self.assertRaisesRegex(
			frappe.ValidationError, "fill in Output Token Price in Troubleshoot Settings"
		):
			check_settings()

	def test_a_reply_costs_each_kind_of_token_at_its_own_price(self):
		configure_settings()

		# 1M uncached at $2, 2M cached at $0.50 and 0.5M output at $8
		self.assertAlmostEqual(token_cost(1_000_000, 2_000_000, 500_000), 7.0)
		self.assertEqual(token_cost(None, None, None), 0)

	def test_a_saved_prompt_is_used(self):
		configure_settings(final_round_prompt="Answer now.")

		self.assertEqual(get_prompt("final_round_prompt"), "Answer now.")

	def test_only_the_named_placeholders_are_filled(self):
		configure_settings(system_prompt='Team {team}, {resource}, JSON like {"a": 1}')

		self.assertEqual(
			get_prompt("system_prompt", team="Acme", resource="no site"),
			'Team Acme, no site, JSON like {"a": 1}',
		)

	def test_a_saved_prompt_change_is_kept_as_a_version_with_the_old_and_new_text(self):
		configure_settings(consent_notice="Data goes to the model.")
		settings = frappe.get_doc("Troubleshoot Settings")
		settings.system_prompt = "Help {team} with {resource}, briefly."
		with patch.object(frappe, "in_test", False):
			settings.save()

		version = frappe.get_last_doc(
			"Version", filters={"ref_doctype": "Troubleshoot Settings", "docname": "Troubleshoot Settings"}
		)
		self.assertIn(
			["system_prompt", TEST_PROMPTS["system_prompt"], "Help {team} with {resource}, briefly."],
			frappe.parse_json(version.data)["changed"],
		)
