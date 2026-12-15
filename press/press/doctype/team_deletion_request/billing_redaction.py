# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Redact the billing details of a team that stays, when its owner deletes their account.

A team deletion redacts these with the rest of the team, in TeamRedaction. The invoices keep their
own copy of the billing details for the law.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import frappe

from press.press.doctype.team_deletion_request.team_redaction import (
	address_values,
	delete_or_unlink_addresses,
	delete_versions,
	get_team_addresses,
	is_secret,
	redact_versions,
	with_json_escapes,
)
from press.utils.deleted_user import REDACTED

if TYPE_CHECKING:
	from press.press.doctype.team.team import Team

TEAM_BILLING_FIELDS = ("billing_name", "billing_address", "mpesa_phone_number", "mpesa_tax_id")
# The erased cards and mandates no longer work, so a team that staff enable again must set up payment again
TEAM_PAYMENT_FIELDS = ("default_payment_method", "default_razorpay_mandate", "payment_mode")
CARD_LINKS = ("Stripe Micro Charge Record", "Stripe Webhook Log")

PAYMENT_RECORD_VALUES = {
	"Razorpay Mandate": {"upi_vpa": None, "contact": None},
	"Mpesa Payment Record": {"phone_number": None},
}


class BillingRedaction:
	def __init__(self, team: Team):
		self.team = str(team.name)
		self.values = [team.get(field) for field in TEAM_BILLING_FIELDS]
		self.payment_methods = frappe.get_all("Stripe Payment Method", {"team": self.team}, pluck="name")
		self.addresses = get_team_addresses(team, self.payment_methods)

	def redact(self):
		"""Safe to run again: a second run finds nothing left to redact."""
		self.redact_team_versions()
		delete_versions("Address", self.addresses)
		values = dict.fromkeys([*TEAM_BILLING_FIELDS, *TEAM_PAYMENT_FIELDS])
		frappe.db.set_value("Team", self.team, values, update_modified=False)
		delete_or_unlink_addresses(self.addresses, [self.team, *self.payment_methods])
		self.delete_payment_methods()
		for doctype, fields in PAYMENT_RECORD_VALUES.items():
			self.redact_payment_records(doctype, fields)

	def redact_team_versions(self):
		"""The change history of the team keeps the old billing details. The rest of it stays."""
		values = self.values + [value for address in self.addresses for value in address_values(address)]
		redact_versions("Team", [self.team], get_secret_pairs(values))

	def delete_payment_methods(self):
		"""StripeErasure detached the cards, so the rows only hold personal data.

		A direct delete, as the on_trash of a card detaches it on Stripe again, and fails when it is gone.
		"""
		if not self.payment_methods:
			return
		delete_versions("Stripe Payment Method", self.payment_methods)
		for doctype in CARD_LINKS:
			filters = {"stripe_payment_method": ("in", self.payment_methods)}
			frappe.db.set_value(doctype, filters, "stripe_payment_method", None, update_modified=False)
		frappe.db.delete("Stripe Payment Method", {"name": ("in", self.payment_methods)})

	def redact_payment_records(self, doctype: str, fields: dict):
		"""Their change history keeps the old values too, so read them first."""
		records = frappe.get_all(doctype, {"team": self.team}, ["name", *fields])
		if records:
			values = [record.get(field) for record in records for field in fields]
			redact_versions(doctype, [record.name for record in records], get_secret_pairs(values))
		frappe.db.set_value(doctype, {"team": self.team}, fields, update_modified=False)


def get_secret_pairs(values: list) -> list[tuple[str, str]]:
	texts = sorted({value for value in values if is_secret(value)}, key=len, reverse=True)
	return with_json_escapes([(text, REDACTED) for text in texts])
