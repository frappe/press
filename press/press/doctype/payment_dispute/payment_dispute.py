# Copyright (c) 2023, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

# import frappe
from frappe.model.document import Document


class PaymentDispute(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		dispute_id: DF.Data | None
		email: DF.Data | None
		event_type: DF.Data | None
		payment_intent: DF.Data | None
		reason: DF.Data | None
		status: DF.Data | None
	# end: auto-generated types

	pass
