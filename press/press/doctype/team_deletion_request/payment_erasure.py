# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Remove the personal data of a team from the payment providers."""

from __future__ import annotations

from functools import cached_property
from typing import TYPE_CHECKING

import frappe

from press.utils.billing import get_razorpay_client, get_stripe
from press.utils.deleted_user import DELETED_USER, REDACTED

if TYPE_CHECKING:
	from press.press.doctype.team.team import Team

# No country: Stripe refuses to unset it, and alone it does not identify the card holder
BLANK_BILLING_DETAILS = {
	"name": "",
	"email": "",
	"phone": "",
	"address": {"city": "", "line1": "", "line2": "", "postal_code": "", "state": ""},
}


class StripeErasure:
	"""Stripe keeps charges and invoices for its own legal reasons. A privacy request to Stripe covers those."""

	def __init__(self, team: Team):
		self.team = team.name
		self.customer = team.stripe_customer_id

	@cached_property
	def stripe(self):
		"""Only teams with Stripe records need it, so a site without Stripe can still delete the rest."""
		return get_stripe()

	def erase(self):
		for payment_method in self.payment_methods():
			self.clear_payment_method(payment_method)
		for customer in self.customers():
			self.delete_customer(customer)
		frappe.db.set_value("Team", self.team, "stripe_customer_id", None)

	def payment_methods(self) -> list[str]:
		return frappe.get_all(
			"Stripe Payment Method",
			{"team": self.team, "stripe_payment_method_id": ("is", "set")},
			pluck="stripe_payment_method_id",
		)

	def customers(self) -> set[str]:
		"""Only customers that Press recorded. Other products share the Stripe account, so not by email."""
		customers = {self.customer}
		customers |= set(
			frappe.get_all("Stripe Payment Method", {"team": self.team}, pluck="stripe_customer_id")
		)
		return {customer for customer in customers if customer and not self.used_by_another_team(customer)}

	def used_by_another_team(self, customer: str) -> bool:
		return bool(frappe.db.exists("Team", {"stripe_customer_id": customer, "name": ("!=", self.team)}))

	def clear_payment_method(self, payment_method: str):
		"""A detached card keeps its billing details, so clear them first. Stripe allows this only while attached."""
		try:
			method = self.stripe.PaymentMethod.retrieve(payment_method)
		except self.stripe.error.InvalidRequestError as e:
			if e.code != "resource_missing":
				raise
			return
		if method.customer:
			self.blank_billing_details(payment_method)
			self.stripe.PaymentMethod.detach(payment_method)

	def blank_billing_details(self, payment_method: str):
		"""Stripe checks the card again on an update, and refuses one that the bank declines.

		Detach a declined card anyway, so that nobody can charge it. Stripe keeps its details, and a
		privacy request to Stripe covers them.
		"""
		try:
			self.stripe.PaymentMethod.modify(payment_method, billing_details=BLANK_BILLING_DETAILS)
		except self.stripe.error.CardError:
			frappe.log_error(title="Stripe erasure: declined card not blanked", reference_name=self.team)

	def delete_customer(self, customer: str):
		try:
			self.stripe.Customer.delete(customer)
		except self.stripe.error.InvalidRequestError as e:
			if e.code != "resource_missing":
				raise


def erase_razorpay_data(team: Team):
	"""Razorpay cannot delete a customer, so overwrite its details and delete its saved tokens."""
	customer = team.razorpay_customer_id
	if customer:
		client = get_razorpay_client()
		for token in client.token.all(customer).get("items", []):
			client.token.delete(customer, token["id"])
		client.customer.edit(customer, {"name": REDACTED, "email": DELETED_USER})
	frappe.db.set_value("Team", team.name, "razorpay_customer_id", None)
