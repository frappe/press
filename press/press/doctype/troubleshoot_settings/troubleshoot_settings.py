# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document

PROMPT_FIELDS = (
	"system_prompt",
	"time_prompt",
	"press_map_prompt",
	"ticket_prompt",
	"wrap_up_prompt",
	"final_round_prompt",
)


class TroubleshootSettings(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		consent_notice: DF.LongText
		consent_version: DF.Int
		final_round_prompt: DF.LongText
		press_map_prompt: DF.LongText
		system_prompt: DF.LongText
		ticket_prompt: DF.LongText
		time_prompt: DF.SmallText
		wrap_up_prompt: DF.LongText
	# end: auto-generated types

	def validate(self):
		# Consent is to a version of the notice; a changed notice asks everyone again
		if self.has_value_changed("consent_notice"):
			self.consent_version = (self.consent_version or 0) + 1


def check_prompts():
	"""Refuse when a prompt is empty, so a request fails at once and not in the background job."""
	settings = frappe.get_cached_doc("Troubleshoot Settings")
	missing = [
		settings.meta.get_label(field) for field in PROMPT_FIELDS if not (settings.get(field) or "").strip()
	]
	if missing:
		frappe.throw(
			f"Troubleshoot's prompts aren't set up: fill in {', '.join(missing)} in Troubleshoot Settings"
		)


def get_prompt(fieldname: str, **values: str) -> str:
	"""The saved prompt with its placeholders filled.

	Only the named placeholders are replaced, so other braces in a prompt stay as they are.
	"""
	prompt = (frappe.get_cached_doc("Troubleshoot Settings").get(fieldname) or "").strip()
	if not prompt:
		check_prompts()
	for key, value in values.items():
		prompt = prompt.replace(f"{{{key}}}", value)
	return prompt
