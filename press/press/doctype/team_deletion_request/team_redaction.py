# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Redact the personal data that a team leaves in Press. Amounts and tax data stay for the law."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

import frappe
from frappe.query_builder import CustomFunction
from frappe.utils import create_batch, get_fullname

from press.press.doctype.team_deletion_request.user_erasure import BATCH_SIZE
from press.utils.deleted_user import DELETED_USER, REDACTED

if TYPE_CHECKING:
	from press.press.doctype.team.team import Team

Replace = CustomFunction("REPLACE", ["text", "old", "new"])

# Shorter values match inside unrelated text
MINIMUM_SECRET_LENGTH = 4
IDENTIFIER = re.compile(r"[a-z_]+")

TEAM_FIELDS = (
	"billing_name",
	"company_logo",
	"company_name",
	"customers",
	"github_access_token",
	"introduction",
	"mpesa_phone_number",
	"mpesa_tax_id",
	"partner_email",
	"phone_number",
	"referrer_id",
	"team_title",
	"website_link",
)

ADDRESS_VALUES = {
	"address_title": REDACTED,
	"address_line1": REDACTED,
	"address_line2": None,
	"city": REDACTED,
	"county": None,
	"state": None,
	"pincode": None,
	"phone": None,
	"fax": None,
	"email_id": None,
	"gstin": None,
}

ACCOUNT_REQUEST_VALUES = {
	"email": DELETED_USER,
	"first_name": REDACTED,
	"last_name": REDACTED,
	"phone_number": None,
	"ip_address": None,
	"company": None,
	"designation": None,
	"geo_location": None,
	"url_args": None,
	"state": None,
	"pulse_anonymous_id": None,
	"request_key": None,
}

TEAM_RECORD_VALUES = {
	"Invoice": {
		"customer_name": REDACTED,
		"customer_email": DELETED_USER,
		"billing_email": DELETED_USER,
		"partner_email": None,
	},
	"Stripe Payment Method": {"name_on_card": None},
	"Stripe Payment Event": {"stripe_invoice_object": None},
	"Razorpay Mandate": {"upi_vpa": None, "contact": None},
	"Mpesa Payment Record": {"phone_number": None},
}


class TeamRedaction:
	def __init__(self, team: Team, users: list[str]):
		self.team = team
		self.users = users
		self.addresses = get_team_addresses(team)
		self.account_requests = get_account_requests(team, users)

	def redact(self):
		self.redact_versions()
		self.redact_team()
		self.redact_addresses()
		self.redact_account_requests()
		self.redact_team_records()

	def redact_versions(self):
		"""Change history keeps old values. Records that are only personal data lose all of it."""
		delete_versions("Team", [str(self.team.name)])
		delete_versions("Address", self.addresses)
		delete_versions("Account Request", self.account_requests)
		secrets = self.secrets()
		for doctype in get_tracked_team_doctypes():
			for names in create_batch(get_team_documents(doctype, self.team.name), BATCH_SIZE):
				redact_versions(doctype, list(names), secrets)
				frappe.db.commit()  # nosemgrep

	def secrets(self) -> list[tuple[str, str]]:
		"""Each value with its replacement. Emails go first, as names can be part of them."""
		# REPLACE is case-sensitive
		emails = [
			(email, DELETED_USER) for user in self.users for email in dict.fromkeys([user, user.lower()])
		]
		values = [get_fullname(user) for user in self.users]
		values += [self.team.get(field) for field in TEAM_FIELDS]
		values += [value for address in self.addresses for value in address_values(address)]
		texts = {value for value in values if is_secret(value)} - set(self.users)
		pairs = emails + [(text, REDACTED) for text in sorted(texts, key=len, reverse=True)]
		# Version data is JSON, where quotes and line breaks are escaped
		escaped = [(json.dumps(secret)[1:-1], value) for secret, value in pairs]
		return pairs + [pair for pair in escaped if pair not in pairs]

	def redact_team(self):
		values = dict.fromkeys(TEAM_FIELDS)
		frappe.db.set_value("Team", self.team.name, values, update_modified=False)
		frappe.db.delete("Communication Info", {"parenttype": "Team", "parent": self.team.name})

	def redact_addresses(self):
		values = {
			field: value
			for field, value in ADDRESS_VALUES.items()
			if frappe.get_meta("Address").has_field(field)
		}
		for address in self.addresses:
			frappe.db.set_value("Address", address, values, update_modified=False)

	def redact_account_requests(self):
		for request in self.account_requests:
			frappe.db.set_value("Account Request", request, ACCOUNT_REQUEST_VALUES, update_modified=False)

	def redact_team_records(self):
		for doctype, values in TEAM_RECORD_VALUES.items():
			frappe.db.set_value(doctype, {"team": self.team.name}, values, update_modified=False)
		if self.users:
			filters = {"email": ("in", self.users)}
			frappe.db.set_value("Payment Dispute", filters, "email", DELETED_USER, update_modified=False)


def get_account_requests(team: Team, users: list[str]) -> list[str]:
	return frappe.get_all(
		"Account Request",
		or_filters={"name": team.account_request or "", "email": ("in", users or [""])},
		pluck="name",
	)


def is_secret(value) -> bool:
	"""Short values and identifier-like words would also match JSON keys and field names."""
	if not isinstance(value, str) or len(value) < MINIMUM_SECRET_LENGTH:
		return False
	return not IDENTIFIER.fullmatch(value)


def delete_versions(doctype: str, names: list[str]):
	if names:
		frappe.db.delete("Version", {"ref_doctype": doctype, "docname": ("in", names)})


def redact_versions(doctype: str, names: list[str], secrets: list[tuple[str, str]]):
	version = frappe.qb.DocType("Version")
	data = version.data
	for secret, replacement in secrets:
		data = Replace(data, secret, replacement)
	query = frappe.qb.update(version).set(version.data, data)
	query.where(version.ref_doctype == doctype).where(version.docname.isin(names)).run()


def get_team_addresses(team: Team) -> list[str]:
	payment_methods = frappe.get_all("Stripe Payment Method", {"team": team.name}, pluck="name")
	linked = frappe.get_all(
		"Dynamic Link",
		filters={
			"parenttype": "Address",
			"link_doctype": ("in", ["Team", "Stripe Payment Method"]),
			"link_name": ("in", [team.name, *payment_methods]),
		},
		pluck="parent",
	)
	return sorted(set(linked) | ({team.billing_address} if team.billing_address else set()))


def address_values(address: str) -> list:
	fields = [field for field in ADDRESS_VALUES if frappe.get_meta("Address").has_field(field)]
	return list(frappe.db.get_value("Address", address, fields) or [])


def get_tracked_team_doctypes() -> list[str]:
	with_team = frappe.get_all(
		"DocField",
		{"fieldname": "team", "fieldtype": "Link", "options": "Team", "parenttype": "DocType"},
		pluck="parent",
	)
	filters = {"name": ("in", with_team), "track_changes": 1, "istable": 0, "issingle": 0, "is_virtual": 0}
	return frappe.get_all("DocType", filters, pluck="name")


@frappe.read_only()
def get_team_documents(doctype: str, team: str) -> list[str]:
	return frappe.get_all(doctype, {"team": team}, pluck="name")
