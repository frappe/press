# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Redact the personal data that a team leaves in Press. Amounts and tax data stay for the law."""

from __future__ import annotations

from typing import TYPE_CHECKING

import frappe
from frappe.utils import create_batch, get_fullname

from press.account_deletion.user_erasure import BATCH_SIZE, delete_permanently
from press.account_deletion.versions import (
	delete_versions,
	redact_versions,
	redaction_pairs,
	with_json_escapes,
)
from press.utils.deleted_user import DELETED_USER, REDACTED

if TYPE_CHECKING:
	from press.press.doctype.team.team import Team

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

# The erased cards and mandates no longer work, so a team that staff enable again must set up payment again
TEAM_PAYMENT_FIELDS = ("default_payment_method", "default_razorpay_mandate", "payment_mode")
CARD_LINKS = ("Stripe Micro Charge Record", "Stripe Webhook Log")
PAYMENT_RECORD_FIELDS = {
	"Razorpay Mandate": ("upi_vpa", "contact"),
	"Mpesa Payment Record": ("phone_number",),
}

# Read before the addresses are deleted, to redact them in the change history of other documents
ADDRESS_FIELDS = (
	"address_title",
	"address_line1",
	"address_line2",
	"city",
	"county",
	"state",
	"pincode",
	"phone",
	"fax",
	"email_id",
	"gstin",
)

ACCOUNT_REQUEST_VALUES = {
	"email": DELETED_USER,
	"invited_by": None,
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
	"Stripe Payment Event": {"stripe_invoice_object": None},
	# The full Stripe event, with the customer's email, name and address. Readers parse it as JSON.
	"Stripe Webhook Log": {"payload": "{}"},
}


class TeamRedaction:
	def __init__(self, team: Team, users: list[str]):
		self.team = team
		self.users = users
		self.payment_methods = frappe.get_all("Stripe Payment Method", {"team": team.name}, pluck="name")
		self.addresses = get_team_addresses(team, self.payment_methods)
		self.account_requests = get_account_requests(team, users)

	def redact(self):
		self.redact_versions()
		self.delete_team_files()
		self.redact_team()
		self.remove_members()
		self.delete_addresses()
		self.delete_payment_methods()
		self.redact_payment_records()
		self.redact_account_requests()
		self.redact_team_records()
		self.delete_team_mails()

	def redact_versions(self):
		"""Change history keeps old values. Records that are only personal data lose all of it."""
		delete_versions("Team", [str(self.team.name)])
		delete_versions("Address", self.addresses)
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
		values = [value for value in values if value not in self.users]
		return with_json_escapes(emails) + redaction_pairs(values)

	def delete_team_files(self):
		"""Such as the public company logo, which stays at its URL until the file goes."""
		filters = {"attached_to_doctype": "Team", "attached_to_name": self.team.name}
		for file in frappe.get_all("File", filters, pluck="name"):
			delete_permanently("File", file)
		# Frappe logs each upload and removal as a comment with the file name and URL
		comments = {"reference_doctype": "Team", "reference_name": self.team.name}
		frappe.db.delete(
			"Comment", {**comments, "comment_type": ("in", ["Attachment", "Attachment Removed"])}
		)

	def redact_team(self):
		# The comment cache holds the email and the text of each comment
		values = dict.fromkeys([*TEAM_FIELDS, *TEAM_PAYMENT_FIELDS, "billing_address", "_comments"])
		frappe.db.set_value("Team", self.team.name, values, update_modified=False)
		# The Team title is the owner's email, and links copy it
		frappe.db.set_value(
			"Dynamic Link", {"link_doctype": "Team", "link_name": self.team.name}, "link_title", None
		)
		frappe.db.delete("Communication Info", {"parenttype": "Team", "parent": self.team.name})

	def remove_members(self):
		"""Also members who keep their account, so the deleted team leaves their team list and roles."""
		frappe.db.delete("Team Member", {"parenttype": "Team", "parent": self.team.name})
		roles = frappe.get_all("Press Role", {"team": self.team.name}, pluck="name")
		if roles:
			frappe.db.delete("Press Role User", {"parenttype": "Press Role", "parent": ("in", roles)})
		# Members and staff who last switched to the team would open it again
		switched = {"last_used_team": self.team.name}
		for user in frappe.get_all("Team", switched, pluck="user"):
			frappe.cache.delete_value("cached-account.get", user=user)
		frappe.db.set_value("Team", switched, "last_used_team", None, update_modified=False)

	def delete_addresses(self):
		delete_or_unlink_addresses(self.addresses, [str(self.team.name), *self.payment_methods])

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

	def redact_payment_records(self):
		"""Their change history keeps the old values too, so read them first."""
		for doctype, fields in PAYMENT_RECORD_FIELDS.items():
			records = frappe.get_all(doctype, {"team": self.team.name}, ["name", *fields])
			if records:
				values = [record.get(field) for record in records for field in fields]
				redact_versions(doctype, [record.name for record in records], redaction_pairs(values))
			frappe.db.set_value(
				doctype, {"team": self.team.name}, dict.fromkeys(fields), update_modified=False
			)

	def redact_account_requests(self):
		redact_account_requests(self.account_requests)

	def redact_team_records(self):
		for doctype, values in TEAM_RECORD_VALUES.items():
			frappe.db.set_value(doctype, {"team": self.team.name}, values, update_modified=False)
		if self.users:
			filters = {"email": ("in", self.users)}
			frappe.db.set_value("Payment Dispute", filters, "email", DELETED_USER, update_modified=False)

	def delete_team_mails(self):
		"""Mails about the team's documents, such as invoices and site alerts, hold the email and the name."""
		filters = {"reference_doctype": "Team", "reference_name": self.team.name}
		mails = frappe.get_all("Communication", filters, pluck="name")
		for doctype in get_mailed_team_doctypes():
			mails += get_mails(doctype, str(self.team.name))
		for names in create_batch(mails, BATCH_SIZE):
			frappe.db.delete("Communication Link", {"parent": ("in", names)})
			frappe.db.delete("Communication", {"name": ("in", names)})
			frappe.db.commit()  # nosemgrep


@frappe.read_only()
def get_mails(doctype: str, team: str) -> list[str]:
	"""Start from the reference index of Communication, as many team doctypes have no index on team."""
	communication, document = frappe.qb.DocType("Communication"), frappe.qb.DocType(doctype)
	return (
		frappe.qb.from_(communication)
		.join(document)
		.on(document.name == communication.reference_name)
		.select(communication.name)
		.where(communication.reference_doctype == doctype)
		.where(document.team == team)
		.run(pluck=True)
	)


@frappe.read_only()
def get_mailed_team_doctypes() -> list[str]:
	"""Doctypes with a team that Communication refers to. The reference index makes this cheap."""
	communication = frappe.qb.DocType("Communication")
	mailed = frappe.qb.from_(communication).select(communication.reference_doctype).distinct().run(pluck=True)
	return [doctype for doctype in get_team_doctypes() if doctype in mailed]


@frappe.read_only()
def get_account_requests(team: Team, users: list[str]) -> list[str]:
	"""The signups of the members, and the team's invitations, which also hold the owner's email."""
	return frappe.get_all(
		"Account Request",
		or_filters={
			"name": team.account_request or "",
			"email": ("in", users or [""]),
			"team": team.name,
		},
		pluck="name",
	)


def redact_account_requests(names: list[str]):
	"""Signups and invitations are only personal data, so their change history goes too."""
	if not names:
		return
	delete_versions("Account Request", names)
	frappe.db.set_value(
		"Account Request", {"name": ("in", names)}, ACCOUNT_REQUEST_VALUES, update_modified=False
	)
	# A signup, and an invitation to a legacy team, carry the owner's email as the team
	filters = {"name": ("in", names), "team": ("like", "%@%")}
	frappe.db.set_value("Account Request", filters, "team", None, update_modified=False)


def delete_or_unlink_addresses(addresses: list[str], own_links: list[str]):
	"""The name holds the address title, so delete instead of redact. Keep addresses others link to."""
	for address in addresses:
		links = {"parenttype": "Address", "parent": address}
		if frappe.db.exists("Dynamic Link", {**links, "link_name": ("not in", own_links)}):
			frappe.db.delete("Dynamic Link", {**links, "link_name": ("in", own_links)})
		else:
			delete_permanently("Address", address)


def get_team_addresses(team: Team, payment_methods: list[str]) -> list[str]:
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
	fields = [field for field in ADDRESS_FIELDS if frappe.get_meta("Address").has_field(field)]
	return list(frappe.db.get_value("Address", address, fields) or [])


def get_tracked_team_doctypes() -> list[str]:
	return get_team_doctypes(track_changes=1)


def get_team_doctypes(**filters) -> list[str]:
	with_team = frappe.get_all(
		"DocField",
		{"fieldname": "team", "fieldtype": "Link", "options": "Team", "parenttype": "DocType"},
		pluck="parent",
	)
	filters |= {"name": ("in", with_team), "istable": 0, "issingle": 0, "is_virtual": 0}
	return frappe.get_all("DocType", filters, pluck="name")


@frappe.read_only()
def get_team_documents(doctype: str, team: str) -> list[str]:
	return frappe.get_all(doctype, {"team": team}, pluck="name")
