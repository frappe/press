# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class TroubleshootMessage(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		cache_creation_input_tokens: DF.Int
		cache_read_input_tokens: DF.Int
		conversation: DF.Link
		cost: DF.Float
		discarded: DF.Check
		input_tokens: DF.Int
		message: DF.JSON
		message_id: DF.Data | None
		model: DF.Data | None
		output_tokens: DF.Int
		raw_response: DF.JSON | None
		role: DF.Literal["user", "assistant", "system", "tool"]
		stop_reason: DF.Data | None
	# end: auto-generated types

	def validate(self):
		# Replayed thinking blocks are only valid in an unedited transcript
		if not self.is_new():
			frappe.throw("A message can't be changed once it's in the transcript. Add a new message instead.")


def on_doctype_update():
	# Covers the transcript fetch: one conversation's messages, oldest first
	frappe.db.add_index("Troubleshoot Message", ["conversation", "creation"])
