# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

INCIDENT_PAGE = "https://docs.frappe.io/cloud/security-incident-2026-12-23"

# Customer-facing explanation of each breach checkbox, in the order the email lists them.
BREACH_EXPLANATIONS = {
	"admin_login_from_press": "The attacker used an abused Frappe Cloud account to log in to your site as Administrator from the dashboard.",
	"stolen_login_used": "The attacker logged in to your site with a login, session or API key taken during the attack.",
	"password_guessed": "The attacker guessed the password of a user of your site and logged in with it.",
	"api_key_created": "The attacker generated API keys for a user of your site.",
	"user_records_changed": "The attacker changed User records on your site.",
	"server_script_created": "The attacker created, changed or ran Server Scripts or Reports on your site.",
	"sql_injection": "The attacker sent requests that tried to inject SQL into your site.",
	"bench_commands_run": "The attacker ran commands in the bench that hosts your site.",
	"ai_tools_called": "The attacker called the AI tools of your site.",
	"site_database_scanned": "The attacker read your site database directly, including the table of saved passwords.",
	"site_config_read": "The attacker read your site config, which holds the encryption_key and other secrets.",
	"stored_passwords_read": "The attacker read passwords and API secrets saved in your site.",
	"ai_settings_read": "The attacker read the AI provider settings or AI chat sessions of your site.",
	"emails_read": "The attacker read emails in the Email Queue of your site.",
	"database_dumped": "The attacker made a full copy of your site database.",
	"backups_opened": "The attacker opened the offsite backup download page of your site.",
}

RESPONSE_ACTIONS = {
	"sessions_revoked": "We logged out all sessions on your site.",
	"scripts_disabled": "We disabled the Server Scripts that the attacker added.",
	"api_keys_revoked": "We revoked the API keys that the attacker created.",
}


class SiteSecurityIncident(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		admin_login_from_press: DF.Check
		ai_settings_read: DF.Check
		ai_tools_called: DF.Check
		api_key_created: DF.Check
		api_keys_revoked: DF.Check
		backups_opened: DF.Check
		bench_commands_run: DF.Check
		confidence: DF.Literal["Confirmed", "Probable", "Inference"]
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
		status: DF.Literal[
			"Uncommunicated", "Awaiting Customer Acknowledgement", "Awaiting Our Acknowledgement", "Closed"
		]
		status_changed_on: DF.Datetime | None
		stolen_login_used: DF.Check
		stored_passwords_read: DF.Check
		team: DF.Link | None
		user_records_changed: DF.Check
	# end: auto-generated types

	def validate(self):
		self.validate_seen_window()
		self.set_notified_on()
		self.set_status_changed_on()

	def set_status_changed_on(self):
		if self.is_new() or self.has_value_changed("status"):
			self.status_changed_on = frappe.utils.now_datetime()

	def set_notified_on(self):
		if self.status != "Uncommunicated" and not self.notified_on:
			self.notified_on = frappe.utils.today()

	def validate_seen_window(self):
		if self.first_seen and self.last_seen and self.last_seen < self.first_seen:
			frappe.throw(_("Last Seen cannot be before First Seen"))

	@frappe.whitelist()
	def get_email_draft(self) -> dict:
		from press.press.doctype.communication_info.communication_info import get_communication_info

		self.check_permission("email")
		breaches = [
			{"label": _(self.meta.get_label(field)), "explanation": _(text)}
			for field, text in BREACH_EXPLANATIONS.items()
			if self.get(field)
		]
		message = frappe.render_template(
			"templates/emails/site_security_incident.html",
			{
				"site": self.site,
				"breaches": breaches,
				"confirmed": self.confidence == "Confirmed",
				"first_seen": self.first_seen and frappe.utils.format_datetime(self.first_seen),
				"last_seen": self.last_seen and frappe.utils.format_datetime(self.last_seen),
				"timezone": frappe.utils.get_system_timezone(),
				"actions": [_(text) for field, text in RESPONSE_ACTIONS.items() if self.get(field)],
				"incident_page": INCIDENT_PAGE,
			},
		)
		return {
			"recipients": get_communication_info("Email", "Incident", "Site", self.site),
			"subject": _("Security incident of 23-24 December 2026: what we found on {0}").format(self.site),
			"message": message,
		}
