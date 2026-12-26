# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

# Breaches of the 23-24 December 2026 incident, ticked together by `all_breaches`.
BREACH_FIELDS = (
	"admin_login_from_press",
	"stolen_login_used",
	"password_guessed",
	"api_key_created",
	"user_records_changed",
	"server_script_created",
	"sql_injection",
	"bench_commands_run",
	"ai_tools_called",
	"site_database_scanned",
	"site_config_read",
	"stored_passwords_read",
	"ai_settings_read",
	"emails_read",
	"database_dumped",
	"backups_opened",
)


class SecurityIncidentCommunication(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		admin_login_from_press: DF.Check
		ai_settings_read: DF.Check
		ai_tools_called: DF.Check
		all_breaches: DF.Check
		api_key_created: DF.Check
		api_keys_revoked: DF.Check
		backups_opened: DF.Check
		bench_commands_run: DF.Check
		confidence: DF.Literal["Confirmed", "Probable", "Inference"]
		customer_notified: DF.Check
		database_dumped: DF.Check
		emails_read: DF.Check
		evidence: DF.SmallText | None
		first_seen: DF.Datetime | None
		last_seen: DF.Datetime | None
		notes: DF.TextEditor | None
		notified_on: DF.Date | None
		password_guessed: DF.Check
		scripts_disabled: DF.Check
		server_script_created: DF.Check
		sessions_revoked: DF.Check
		site: DF.Link
		site_config_read: DF.Check
		site_database_scanned: DF.Check
		sql_injection: DF.Check
		stolen_login_used: DF.Check
		stored_passwords_read: DF.Check
		team: DF.Link | None
		user_records_changed: DF.Check
	# end: auto-generated types

	def validate(self):
		self.sync_all_breaches()
		self.validate_seen_window()

	def sync_all_breaches(self):
		if self.all_breaches:
			for field in BREACH_FIELDS:
				self.set(field, 1)
		else:
			self.all_breaches = int(all(self.get(field) for field in BREACH_FIELDS))

	def validate_seen_window(self):
		if self.first_seen and self.last_seen and self.last_seen < self.first_seen:
			frappe.throw(_("Last Seen cannot be before First Seen"))
