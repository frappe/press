# Copyright (c) 2021, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

from frappe.model.document import Document


class AuditLog(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		audit_type: DF.Literal[
			"Bench Field Check",
			"Backup Record Check",
			"Offsite Backup Check",
			"Restore Offsite Backup of Site",
			"App Server Replica Dirs Check",
			"Unbilled Subscription Check",
			"Billing Audit",
			"Server Plan Sanity Check",
			"Partner Billing Audit",
		]
		log: DF.Code | None
		status: DF.Literal["Success", "Failure"]
	# end: auto-generated types

	pass
