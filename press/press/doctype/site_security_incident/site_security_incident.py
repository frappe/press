# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

INCIDENT_PAGE = "https://docs.frappe.io/cloud/security-incident-2026-12-23"

RESPONSE_ACTIONS = {
	"sessions_revoked": "We logged out all sessions on your site.",
	"scripts_disabled": "We disabled the Server Scripts that the attacker added.",
	"api_keys_revoked": "We revoked the API keys that the attacker created.",
	"admin_password_reset": "We reset the Administrator password. Use Login as Administrator from the dashboard to get in.",
	"admin_api_keys_reset": "We reset the Administrator API keys. Integrations that used them need new keys.",
	"database_users_removed": "We removed all database users. Create a new one in the dashboard if you need database access.",
	"direct_db_access_revoked": "We revoked direct database connections and CDC.",
	"bench_ssh_disabled": "We turned off SSH access to your bench for now.",
}

# Customer steps from the incident page, in its order of priority. Ticked steps are left out of the email.
CUSTOMER_STEPS = {
	"third_party_credentials_revoked": "Revoke third-party credentials at the provider, then create new ones. Start with AI providers, then payment gateways, email, cloud storage and GitHub. Removing a key only from your site does not cancel it.",
	"third_party_usage_reviewed": "Check usage and billing on connected services since 23 December, especially AI providers, for activity you do not recognise.",
	"encryption_key_rotated": "Change your site's encryption key with the Change encryption key action in the Frappe Cloud dashboard.",
	"site_credentials_updated": "Enter the new credentials in Site Config, bench environment variables, Email Accounts, payment and integration settings, Flow Providers and other password fields.",
	"user_passwords_changed": "Change the login passwords of all users, starting with Administrator and System Manager accounts, and turn on two-factor authentication.",
	"site_reviewed": "Review your site since 23 December, for example in the Activity Log, for unknown users, new administrator roles, unfamiliar API keys and Server Scripts you did not create.",
}


class SiteSecurityIncident(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from press.press.doctype.site_security_incident_breach.site_security_incident_breach import (
			SiteSecurityIncidentBreach,
		)

		admin_api_keys_reset: DF.Check
		admin_password_reset: DF.Check
		api_keys_revoked: DF.Check
		bench_ssh_disabled: DF.Check
		breaches: DF.Table[SiteSecurityIncidentBreach]
		confidence: DF.Literal["Confirmed", "Probable", "Inference"]
		database_users_removed: DF.Check
		direct_db_access_revoked: DF.Check
		encryption_key_rotated: DF.Check
		evidence: DF.SmallText | None
		first_seen: DF.Datetime | None
		last_seen: DF.Datetime | None
		notes: DF.TextEditor | None
		notified_on: DF.Date | None
		scripts_disabled: DF.Check
		sessions_revoked: DF.Check
		site: DF.Link
		site_credentials_updated: DF.Check
		site_reviewed: DF.Check
		status: DF.Literal[
			"Uncommunicated", "Awaiting Customer Acknowledgement", "Awaiting Our Acknowledgement", "Closed"
		]
		status_changed_on: DF.Datetime | None
		team: DF.Link | None
		third_party_credentials_revoked: DF.Check
		third_party_usage_reviewed: DF.Check
		user_passwords_changed: DF.Check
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
			{
				"label": _(row.breach_type),
				"explanation": _(frappe.db.get_value("Security Breach Type", row.breach_type, "definition")),
				"seen_at": row.seen_at and frappe.utils.format_datetime(row.seen_at),
			}
			for row in self.breaches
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
				"steps": [_(text) for field, text in CUSTOMER_STEPS.items() if not self.get(field)],
				"incident_page": INCIDENT_PAGE,
			},
		)
		return {
			"recipients": get_communication_info("Email", "Incident", "Site", self.site),
			"subject": _("Security incident of 23-24 December 2026: what we found on {0}").format(self.site),
			"message": message,
		}
