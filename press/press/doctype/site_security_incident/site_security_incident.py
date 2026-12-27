# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

# cspell:ignore Uncommunicated

import re

import frappe
from frappe import _
from frappe.email.email_body import get_formatted_html
from frappe.model.document import Document

INCIDENT_PAGE = "https://docs.frappe.io/cloud/security-incident-2026-12-23"

RESPONSE_ACTIONS = {
	"sessions_revoked": "We logged out all sessions on your site.",
	"scripts_disabled": "We disabled the Server Scripts that the attacker added.",
	"api_keys_revoked": "We revoked the API keys that the attacker created.",  # pragma: allowlist secret
	"admin_password_reset": "We reset the Administrator password. To get in, use Login as Administrator from the dashboard.",  # pragma: allowlist secret
	"admin_api_keys_reset": "We reset the Administrator API keys. Integrations that used them need new keys.",  # pragma: allowlist secret
	"database_users_removed": "We removed all database users. Create a new one in the dashboard if you need database access.",
	"direct_db_access_revoked": "We revoked direct database connections and CDC.",
	"bench_ssh_disabled": "We turned off SSH access to your bench for now.",
}

# Customer steps in the order to do them. Only Pending steps go in the email.
CUSTOMER_STEPS = {
	"user_passwords_changed": "Change the login passwords of all users, starting with Administrator and System Manager users. Use long, unique passwords. Then log out all users from all sessions, so that a stolen session stops working.",  # pragma: allowlist secret
	"third_party_credentials_revoked": "Revoke all saved credentials at each provider, then create new ones. Start with AI providers and payment gateways, then chat, email, cloud storage, GitHub and other integrations. Deleting a key only from your site does not cancel it.",
	"third_party_usage_reviewed": "Check provider usage, billing and payment activity since 23 December for anything you do not recognise.",
	"encryption_key_rotated": "Change your site's encryption key with the Change encryption key action in the Frappe Cloud dashboard, before you enter the new credentials in your site. Select the option to reset API secrets and two-factor login too.",
	"site_credentials_updated": "Enter the new credentials in Site Config, bench environment variables, Email Accounts, payment and integration settings, Flow Providers and other password fields. Do not change db_password, as this can break your site.",
	"site_reviewed": "Review Users, roles, API keys, Connected Apps and Server Scripts, and remove anything you do not recognise. Then turn on two-factor login, at least for System Manager users.",
}

# Breach types that mean the attacker read secrets saved in the site
SECRET_BREACH_TYPES = {
	"Site Database Scanned",
	"Site Config Read",
	"Stored Passwords and Secrets Read",
	"Full Database Dump",
}

EMAIL_TIME_FORMAT = "d MMM, HH:mm"
EMAIL_TEMPLATE = "templates/emails/site_security_incident.md"
EMAIL_LAYOUT = "templates/emails/site_security_incident.html"

# Inline, because classes only work if email.css gets inlined on send. Bold-only paragraphs are headings.
EMAIL_STYLES = (
	(re.compile(r"<p>(<strong>[^<]*</strong>)</p>"), r'<p style="margin: 24px 0 8px 0">\1</p>'),
	(re.compile(r"<(p|ul|ol)>"), r'<\1 style="margin: 0 0 16px 0">'),
	(re.compile(r"<a href="), '<a style="color: #2563eb; text-decoration: underline" href='),
	(re.compile(r"<hr />"), '<hr style="border: 0; border-top: 1px solid #e5e7eb; margin: 24px 0" />'),
)


class SiteSecurityIncident(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from press.press.doctype.site_security_incident_breach.site_security_incident_breach import (
			SiteSecurityIncidentBreach,
		)

		admin_api_keys_reset: DF.Literal["Pending", "Completed", "Not Required"]
		admin_password_reset: DF.Literal["Pending", "Completed", "Not Required"]
		api_keys_revoked: DF.Literal["Pending", "Completed", "Not Required"]
		bench_ssh_disabled: DF.Literal["Pending", "Completed", "Not Required"]
		breaches: DF.Table[SiteSecurityIncidentBreach]
		confidence: DF.Literal["Confirmed", "Probable", "Inference"]
		database_users_removed: DF.Literal["Pending", "Completed", "Not Required"]
		direct_db_access_revoked: DF.Literal["Pending", "Completed", "Not Required"]
		encryption_key_rotated: DF.Literal["Pending", "Completed", "Not Required"]
		evidence: DF.SmallText | None
		first_seen: DF.Datetime | None
		high_priority: DF.Check
		is_partner_site: DF.Check
		last_seen: DF.Datetime | None
		monthly_subscription_amount: DF.Currency
		notes: DF.TextEditor | None
		notified_on: DF.Date | None
		scripts_disabled: DF.Literal["Pending", "Completed", "Not Required"]
		sessions_revoked: DF.Literal["Pending", "Completed", "Not Required"]
		site: DF.Link
		site_credentials_updated: DF.Literal["Pending", "Completed", "Not Required"]
		site_reviewed: DF.Literal["Pending", "Completed", "Not Required"]
		status: DF.Literal["Uncommunicated", "Communication Sent", "Awaiting Our Acknowledgement", "Closed"]
		status_changed_on: DF.Datetime | None
		subscription_currency: DF.Link | None
		team: DF.Link | None
		third_party_credentials_revoked: DF.Literal["Pending", "Completed", "Not Required"]
		third_party_usage_reviewed: DF.Literal["Pending", "Completed", "Not Required"]
		user_passwords_changed: DF.Literal["Pending", "Completed", "Not Required"]
	# end: auto-generated types

	def before_insert(self):
		team = self.team or frappe.db.get_value("Site", self.site, "team")
		self.is_partner_site = is_partner_team(team)
		self.subscription_currency, self.monthly_subscription_amount = get_monthly_subscription(team)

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
	def get_text_draft(self) -> dict:
		"""Recipients, subject and the message as Markdown, to edit before render_email_html."""
		from press.press.doctype.communication_info.communication_info import get_communication_info

		self.check_permission("email")
		recipients = get_communication_info("Email", "Incident", "Site", self.site)
		message = frappe.render_template(EMAIL_TEMPLATE, self.get_email_context(recipients))
		return {
			"recipients": recipients,
			"subject": _("Security incident of 23-24 December 2026: what we found on {0}").format(self.site),
			"message": tidy_markdown(message),
		}

	@frappe.whitelist()
	def render_email_html(self, message: str) -> str:
		"""The email HTML for a Markdown message, such as an edited get_text_draft message."""
		self.check_permission("email")
		return markdown_to_email_html(message)

	@frappe.whitelist()
	def preview_email(self, message: str) -> str:
		"""The email as the customer gets it. Frappe adds the styles from email.css only on send."""
		return get_formatted_html(self.name, self.render_email_html(message))

	@frappe.whitelist()
	def get_email_draft(self) -> dict:
		draft = self.get_text_draft()
		return {**draft, "message": markdown_to_email_html(draft["message"])}

	def get_email_context(self, recipients: list[str]) -> dict:
		timezone = frappe.utils.get_system_timezone()
		return {
			"site": self.get_site_label(),
			"incident_date": frappe.utils.format_date(self.first_seen, "d MMMM yyyy")
			if self.first_seen
			else "23 December 2026",
			"breaches": self.get_email_breaches(),
			"secrets_read": any(row.breach_type in SECRET_BREACH_TYPES for row in self.breaches),
			"confirmed": self.confidence == "Confirmed",
			"last_seen": self.last_seen and frappe.utils.format_datetime(self.last_seen, EMAIL_TIME_FORMAT),
			"timezone": "IST" if timezone == "Asia/Kolkata" else timezone,
			"actions": [
				_(text) for field, text in RESPONSE_ACTIONS.items() if self.get(field) == "Completed"
			],
			"steps": [
				_(text)
				for field, text in CUSTOMER_STEPS.items()
				if self.get(field) not in ("Completed", "Not Required")
			],
			"incident_page": INCIDENT_PAGE,
			"customer_name": self.get_customer_name(recipients),
			"sender_name": frappe.utils.get_fullname(),
			"sender_email": frappe.db.get_value("User", frappe.session.user, "email"),
		}

	def get_email_breaches(self) -> list[dict]:
		"""One line per breach type, at its first row's place, with all its times."""
		times_by_type: dict[str, list] = {}
		for row in self.breaches:
			times = times_by_type.setdefault(row.breach_type, [])
			if row.seen_at:
				times.append(frappe.utils.get_datetime(row.seen_at))
		return [
			{
				"explanation": _(frappe.db.get_value("Security Breach Type", breach_type, "definition")),
				"seen_at": format_seen_times(times),
			}
			for breach_type, times in times_by_type.items()
		]

	def get_customer_name(self, recipients: list[str]) -> str:
		"""Name of the team's owner, or empty if the email doesn't go to them."""
		owner = frappe.db.get_value("Team", self.team, "user")
		if not owner or owner not in recipients:
			return ""
		names = frappe.db.get_value("User", owner, ["first_name", "last_name"]) or ()
		return " ".join(name.strip() for name in names if name)

	def get_site_label(self) -> str:
		host_name = frappe.db.get_value("Site", self.site, "host_name")
		return f"{host_name} ({self.site})" if host_name and host_name != self.site else self.site


def get_monthly_subscription(team: str | None) -> tuple[str | None, float]:
	"""The team's currency and the monthly price of its paid plans, as Troubleshoot's usage limit counts them."""
	from press.press.doctype.troubleshoot_conversation.usage_limit import paid_plans_price

	if not team:
		return None, 0
	currency = frappe.db.get_value("Team", team, "currency")
	return currency, paid_plans_price(team, currency)


def is_partner_team(team: str | None) -> bool:
	"""A partner's own team, or a customer team linked to a partner."""
	if not team:
		return False
	erpnext_partner, partner_email = frappe.db.get_value(
		"Team", team, ["erpnext_partner", "partner_email"]
	) or (0, None)
	return bool(erpnext_partner or partner_email)


def format_seen_times(times: list) -> str | None:
	"""For example "23 Dec, 10:10 and 10:20; 24 Dec, 00:05"."""
	days: dict = {}
	for time in sorted(set(times)):
		days.setdefault(time.date(), []).append(time)
	return (
		"; ".join(
			frappe.utils.format_datetime(day_times[0], "d MMM")
			+ ", "
			+ join_with_and([frappe.utils.format_datetime(time, "HH:mm") for time in day_times])
			for day_times in days.values()
		)
		or None
	)


def join_with_and(items: list[str]) -> str:
	return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def tidy_markdown(text: str) -> str:
	"""Drop the blank lines template tags leave behind, keeping one between blocks."""
	text = "\n".join(line.rstrip() for line in text.splitlines())
	return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


def markdown_to_email_html(message: str) -> str:
	import markdown2  # type: ignore[import-not-found]

	# A single newline is a line break; underscores in words are not italics.
	# break-on-newline, not breaks: the markdown2 on prod (2.4.10) ignores the breaks extra.
	content = markdown2.markdown(message, extras={"break-on-newline": True, "code-friendly": None})
	for pattern, replacement in EMAIL_STYLES:
		content = pattern.sub(replacement, content)
	return frappe.render_template(EMAIL_LAYOUT, {"content": content})
