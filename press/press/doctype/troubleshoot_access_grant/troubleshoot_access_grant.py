# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class TroubleshootAccessGrant(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		bench: DF.Check
		database: DF.Check
		parent: DF.Data
		parentfield: DF.Data
		parenttype: DF.Data
		resource: DF.DynamicLink
		resource_type: DF.Literal["Site", "Release Group", "Server"]
	# end: auto-generated types

	pass
