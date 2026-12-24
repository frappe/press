# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import re

import frappe
from frappe.model.document import Document
from frappe.utils import flt


class EnterpriseWarrantyPlan(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		apps_covered: DF.SmallText | None
		coverage: DF.SmallText | None
		description: DF.LongText | None
		enabled: DF.Check
		max_price_lock_years: DF.Int
		price_inr: DF.Currency
		price_usd: DF.Currency
		servers_covered: DF.Data | None
		sites_covered: DF.Data | None
		title: DF.Data
	# end: auto-generated types

	def validate(self):
		if self.max_price_lock_years < 1:
			frappe.throw("Max price lock period must be at least 1 year. Please enter 1 or more.")
		self.validate_covered_counts()

	# Stored as a whole number above 0, as "Unlimited", or empty.
	def validate_covered_counts(self):
		for field in ("servers_covered", "sites_covered"):
			value = (self.get(field) or "").strip()
			if value.casefold() == "unlimited":
				value = "Unlimited"
			elif value:
				if not (re.fullmatch(r"[0-9]+", value) and int(value) > 0):
					label = self.meta.get_label(field)
					frappe.throw(
						f"{label} must be a number above 0, or Unlimited. Please correct it or leave it empty."
					)
				value = str(int(value))
			self.set(field, value or None)

	def get_price(self, currency: str) -> float:
		return self.price_inr if currency == "INR" else self.price_usd

	@property
	def price_lock_years(self) -> list[int]:
		return list(range(1, self.max_price_lock_years + 1))

	def as_dashboard(self, currency: str) -> dict:
		price = self.get_price(currency)
		return {
			"name": self.name,
			"title": self.title,
			"description": self.description,
			"currency": currency,
			"yearly_price": price,
			"amount_due": amount_due(price, currency),
			"amount_due_with_credits": amount_due(price, currency, with_gst=False),
			"price_lock_years": self.price_lock_years,
			**self.coverage_view(),
		}

	# Apps, what Frappe gives, and how many servers and sites, as the dashboard shows them.
	def coverage_view(self) -> dict:
		return {
			**covered_view(self.apps_covered, self.servers_covered, self.sites_covered),
			"coverage": lines(self.coverage),
		}


# Shown when staff leave Apps Covered empty.
ALL_APPS = "All core apps built by Frappe"


# A contract copies these from its plan at order time, so both show them the same way.
def covered_view(apps_covered: str | None, servers_covered: str | None, sites_covered: str | None) -> dict:
	limits = [covered_line(servers_covered, "server"), covered_line(sites_covered, "site")]
	return {"apps": lines(apps_covered) or [ALL_APPS], "limits": [line for line in limits if line]}


def lines(text: str | None) -> list[str]:
	return [line.strip() for line in (text or "").splitlines() if line.strip()]


# "2" shows as "Up to 2 servers", "Unlimited" as "Unlimited servers".
# Values saved before validation cleaned them are read the same way, and anything else is left out.
def covered_line(value: str | None, noun: str) -> str | None:
	value = (value or "").strip()
	if value.casefold() == "unlimited":
		return f"Unlimited {noun}s"
	if not re.fullmatch(r"[0-9]+", value) or not int(value):
		return None
	count = int(value)
	return f"Up to {count} {noun}{'' if count == 1 else 's'}"


def enabled_plans(currency: str) -> list[dict]:
	names = frappe.get_all("Enterprise Warranty Plan", {"enabled": 1}, pluck="name", order_by="price_usd asc")
	return [frappe.get_cached_doc("Enterprise Warranty Plan", name).as_dashboard(currency) for name in names]


def gst_rate() -> float:
	return flt(frappe.db.get_single_value("Press Settings", "gst_percentage"))


# Only how the GST is shown changes; the amount is the same for both.
def gst_split(billing_address: str | None) -> str | None:
	home_state = frappe.db.get_single_value("Press Settings", "gst_home_state")
	state = frappe.db.get_value("Address", billing_address, "state") if billing_address else None
	if not home_state or not state:
		return None
	return "intra_state" if state.strip().casefold() == home_state.strip().casefold() else "inter_state"


# Credits were taxed when they were bought, so paying with them adds no GST.
def amount_due(price: float, currency: str, with_gst: bool = True) -> dict:
	gst = flt(price * gst_rate(), 2) if with_gst and currency == "INR" else 0
	return {"amount": price, "gst": gst, "total": price + gst}
