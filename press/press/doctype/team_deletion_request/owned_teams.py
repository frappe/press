# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""The teams that a user owns, when the user deletes their account.

Press never drops the sites or servers of a team for its owner, and never deletes the team. The
owner drops or moves them and pays the invoices first. The deletion then disables each team, so
it is no longer billed, and erases its billing data. The placeholder user owns it.
"""

from __future__ import annotations

import frappe
from frappe import _

from press.press.doctype.team.team import has_unsettled_invoices
from press.press.doctype.team_deletion_request.billing_redaction import BillingRedaction
from press.press.doctype.team_deletion_request.payment_erasure import StripeErasure, erase_razorpay_data
from press.press.doctype.team_deletion_request.team_deletion_request import describe_active_resources
from press.utils.user import as_administrator


class OwnedTeams:
	def __init__(self, email: str):
		self.teams: list[str] = frappe.get_all("Team", {"user": email}, pluck="name")

	def has_active_resources(self) -> bool:
		return any(describe_active_resources(team) for team in self.teams)

	def settle_invoices(self) -> bool:
		"""Finalize the Draft invoices now, as a team deletion does. True when all are paid.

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
			doc = frappe.get_doc("Team", team)
			if doc.enabled:
				# The erasure blanks and detaches the cards, and needs their Stripe customers
				doc.disable_account(keep_cards=True)
		frappe.db.commit()  # nosemgrep
		# The dashboard refuses new sites in a disabled team. Catch one created before the commit.
		self.validate_no_active_resources()

	def erase_billing_data(self):
		"""The cards, the payment provider customers and the billing details. Invoices and charges stay.

		Run after disable, so nothing bills the team again. A failure fails the job, and the account
		stays until a retry. The retry skips what is already erased.
		"""
		for team in self.teams:
			doc = frappe.get_doc("Team", team)
			StripeErasure(doc).erase()
			erase_razorpay_data(doc)
			BillingRedaction(doc).redact()
			frappe.db.commit()  # nosemgrep

	def validate_no_active_resources(self):
		for team in self.teams:
			if active := describe_active_resources(team):
				message = _("A team of the user has {0}. The owner must drop or move them first.")
				frappe.throw(message.format(active))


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
