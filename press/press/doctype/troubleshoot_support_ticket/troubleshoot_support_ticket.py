# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class TroubleshootSupportTicket(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		conversation: DF.Link
		draft: DF.Data
		subject: DF.Data | None
		ticket: DF.Data | None
	# end: auto-generated types


def on_doctype_update():
	# A draft is filed once; a conversation can file as many drafts as it makes
	frappe.db.add_unique("Troubleshoot Support Ticket", ("conversation", "draft"))
