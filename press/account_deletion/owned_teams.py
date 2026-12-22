# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""The teams that a user owns, when the user deletes their account.

Press never drops the sites or servers of a team for its owner. The owner drops or moves them and
pays the invoices first. The deletion then disables each team, so it is no longer billed, and
erases its personal data. Members leave the team, and `members` deletes the accounts of those in no
other team. The invoices stay for the law, and the placeholder user owns the team.
"""

from __future__ import annotations

import frappe
from frappe import _

from press.account_deletion.payment_erasure import StripeErasure, erase_razorpay_data
from press.account_deletion.team_redaction import TeamRedaction
from press.press.doctype.team.team import Team, has_unsettled_invoices
from press.utils.user import as_administrator

# Archived is the only status in which a site or server holds nothing of the team
ACTIVE_RESOURCES = (("Site", "site", "sites"), ("Server", "server", "servers"))


class OwnedTeams:
	def __init__(self, email: str):
		self.email = email
		self.teams: list[str] = frappe.get_all("Team", {"user": email}, pluck="name")

	def has_active_resources(self) -> bool:
		return any(describe_active_resources(team) for team in self.teams)

	def settle_invoices(self) -> bool:
		"""Finalize the Draft invoices now. True when all are paid.

		A disabled team's Draft invoice is never finalized, so it must be finalized before.
		"""
		with as_administrator():
			# A list, so that one failure does not stop the others
			finalized = [finalize(invoice) for invoice in self.get_draft_invoices()]
		return all(finalized) and not any(map(has_unpaid_invoices, self.teams))

	def get_draft_invoices(self) -> list[str]:
		# An empty "in" filter matches the invoices that have no team
		if not self.teams:
			return []
		return frappe.get_all("Invoice", {"team": ("in", self.teams), "docstatus": 0}, pluck="name")

	def disable(self):
		"""Billing stops for a disabled team. Team.validate refuses a team with unsettled invoices."""
		self.validate_no_active_resources()
		for team in self.teams:
			doc = Team("Team", team)
			if doc.enabled:
				# The erasure blanks and detaches the cards, and needs their Stripe customers
				doc.disable_account(keep_cards=True)
		frappe.db.commit()  # nosemgrep
		# The dashboard refuses new sites in a disabled team. Catch one created before the commit.
		self.validate_no_active_resources()

	def erase(self):
		"""Run after disable, so nothing bills the team again.

		The payment providers go first, as the redaction removes their customer ids. A failure fails
		the job, and the account stays until a retry. The retry skips what is already erased.
		"""
		for team in self.teams:
			doc = Team("Team", team)
			StripeErasure(doc).erase()
			erase_razorpay_data(doc)
			TeamRedaction(doc, [self.email]).redact()
			frappe.db.commit()  # nosemgrep

	def validate_no_active_resources(self):
		for team in self.teams:
			if active := describe_active_resources(team):
				message = _("A team of the user has {0}. The owner must drop or move them first.")
				frappe.throw(message.format(active))


def describe_active_resources(team: str) -> str:
	"""For example "2 active sites and 1 active server", or "" when there are none.

	A dedicated server comes with a database server, so servers count only the app servers.
	"""
	parts = []
	for doctype, singular, plural in ACTIVE_RESOURCES:
		if count := count_active(doctype, team):
			parts.append(f"{count} active {singular if count == 1 else plural}")
	return " and ".join(parts)


def count_active(doctype: str, team: str) -> int:
	return frappe.db.count(doctype, {"team": team, "status": ("!=", "Archived")})


def finalize(invoice: str) -> bool:
	"""finalize_invoice commits and charges the card, so each invoice stands alone."""
	try:
		frappe.get_doc("Invoice", invoice).finalize_invoice()
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="Account deletion: finalize invoice", reference_name=invoice)
		return False
	return True


def has_unpaid_invoices(team: str) -> bool:
	"""A card payment in progress leaves the invoice in Invoice Created until the webhook."""
	in_progress = frappe.db.exists("Invoice", {"team": team, "status": "Invoice Created"})
	return bool(in_progress) or has_unsettled_invoices(team)
