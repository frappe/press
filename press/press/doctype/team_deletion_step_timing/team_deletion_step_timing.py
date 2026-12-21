# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class TeamDeletionStepTiming(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		duration: DF.Float
		parent: DF.Data
		parentfield: DF.Data
		parenttype: DF.Data
		rows: DF.Int
		step: DF.Data | None
	# end: auto-generated types

	pass
