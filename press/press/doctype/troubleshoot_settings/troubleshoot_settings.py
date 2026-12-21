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
USAGE_FIELDS = (
	"monthly_limit_percent",
	"input_token_price",
	"cached_input_token_price",
	"output_token_price",
)


class TroubleshootSettings(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from press.press.doctype.troubleshoot_consent_release.troubleshoot_consent_release import (
			TroubleshootConsentRelease,
		)

		cached_input_token_price: DF.Float
		consent_notice: DF.LongText
		consent_releases: DF.Table[TroubleshootConsentRelease]
		consent_updated: DF.Datetime | None
		consent_version: DF.Int
		final_round_prompt: DF.LongText
		input_token_price: DF.Float
		min_monthly_allowance: DF.Float
		monthly_limit_percent: DF.Percent
		output_token_price: DF.Float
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
			self.consent_updated = frappe.utils.now_datetime()


def check_settings():
	"""Refuse when a prompt or price is empty, so a request fails at once and not in the background job."""
	settings = frappe.get_cached_doc("Troubleshoot Settings")
	missing = [
		settings.meta.get_label(field)
		for field in PROMPT_FIELDS + USAGE_FIELDS
		if not str(settings.get(field) or "").strip()
	]
	if missing:
		frappe.throw(f"Troubleshoot isn't set up: fill in {', '.join(missing)} in Troubleshoot Settings")


def get_prompt(fieldname: str, **values: str) -> str:
	"""The saved prompt with its placeholders filled.

	Only the named placeholders are replaced, so other braces in a prompt stay as they are.
	"""
	prompt = (frappe.get_cached_doc("Troubleshoot Settings").get(fieldname) or "").strip()
	if not prompt:
		check_settings()
	for key, value in values.items():
		prompt = prompt.replace(f"{{{key}}}", value)
	return prompt


def token_cost(uncached_input: int | None, cached_input: int | None, output: int | None) -> float:
	"""What a model reply cost in USD, at the prices in Troubleshoot Settings."""
	settings = frappe.get_cached_doc("Troubleshoot Settings")
	tokens_and_prices = (
		(uncached_input, settings.input_token_price),
		(cached_input, settings.cached_input_token_price),
		(output, settings.output_token_price),
	)
	return sum((tokens or 0) * (price or 0) for tokens, price in tokens_and_prices) / 1_000_000
