# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document

NOT_AGREED = "Agree to how Troubleshoot uses your data before you ask it anything"


class TroubleshootConsent(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		notice: DF.LongText
		team: DF.Link
		user: DF.Link
		version: DF.Int
	# end: auto-generated types

	def validate(self):
		# A record of what someone agreed to stays as it was
		if not self.is_new():
			frappe.throw(
				"A consent can't be changed once it's given. Agree to the current notice to record a new one."
			)


def current_notice() -> tuple[str, int]:
	"""The notice in Troubleshoot Settings and its version."""
	settings = frappe.get_cached_doc("Troubleshoot Settings")
	notice = (settings.consent_notice or "").strip()
	if not notice:
		frappe.throw(
			"Troubleshoot's consent notice isn't set up. Fill in Consent Notice in Troubleshoot Settings."
		)
	return notice, settings.consent_version


def has_agreed(version: int) -> bool:
	"""Whether the user agreed to this version of the notice in the current team."""
	filters = {"user": frappe.session.user, "team": frappe.local.team().name, "version": version}
	return bool(frappe.db.exists("Troubleshoot Consent", filters))


def releases_since_last_agreed(current: int) -> list[str]:
	"""What the notice added since the version the user last agreed to in this team, newest first.

	Empty for a user who never agreed: the whole notice is new to them.
	"""
	filters = {"user": frappe.session.user, "team": frappe.local.team().name}
	agreed = frappe.get_all(
		"Troubleshoot Consent", filters, pluck="version", order_by="version desc", limit=1
	)
	last = agreed[0] if agreed else None
	if not last or last >= current:
		return []
	rows = frappe.get_cached_doc("Troubleshoot Settings").consent_releases
	return [
		row.summary for row in sorted(rows, key=lambda row: -row.version) if last < row.version <= current
	]


def check_consent():
	"""Refuse until the user agreed to the current notice in the current team."""
	_, version = current_notice()
	if not has_agreed(version):
		frappe.throw(NOT_AGREED, frappe.PermissionError)


def agree(version: int):
	"""Record that the user agreed to the notice, if `version` is still the current one."""
	notice, current = current_notice()
	if int(version) != current:
		frappe.throw("The notice changed while you read it. Read it again.")
	if has_agreed(current):
		return
	try:
		frappe.get_doc(
			{
				"doctype": "Troubleshoot Consent",
				"user": frappe.session.user,
				"team": frappe.local.team().name,
				"version": current,
				"notice": notice,
			}
		).insert(ignore_permissions=True)
	except frappe.UniqueValidationError:
		# A second click got here first
		frappe.clear_last_message()


def on_doctype_update():
	frappe.db.add_unique("Troubleshoot Consent", ("user", "team", "version"))
