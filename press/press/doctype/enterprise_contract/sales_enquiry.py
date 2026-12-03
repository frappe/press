# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Send a "Talk to our team" request from the Enterprise page to frappe.io, where it becomes a Frappe CRM Deal."""

from __future__ import annotations

import json

import frappe
from frappe.utils import EMAIL_MATCH_PATTERN
from phonenumbers import NumberParseException, is_valid_number, parse

from press.press.doctype.enterprise_contract.signature_request import post_to_frappe_io
from press.press.doctype.enterprise_warranty_plan.enterprise_warranty_plan import lines

ENDPOINT = "create-enterprise-lead"
FIELD_LIMIT = 140
MESSAGE_LIMIT = 2000
COULD_NOT_SEND = "We could not send your request. Please try again in a few minutes."
INVALID_EMAIL = "Please enter one valid email address"
INVALID_PHONE = "Please enter a valid phone number with the country code, like +91 98200 12345"
NO_COUNTRY = "Please add your billing address first, so we know which country you are in"

# The choices on frappe.io's Frappe CRM Deal form, which refuses any other value.
DESIGNATIONS = (
	"CEO/Founder/GM",
	"CFO",
	"CTO/CIO",
	"Vice president",
	"Director/Head of Department",
	"IT/System manager",
	"Manager (Sales/Marketing/Customer)",
	"Developer/Analyst",
	"Student/Freelancer/Just looking",
	"Others",
)
EMPLOYEE_COUNTS = ("1-10", "11-50", "51-200", "201-500", "501-1000", "1000+")

# Mandatory on frappe.io's form, so required here too.
REQUIRED = {
	"first_name": "first name",
	"last_name": "last name",
	"phone": "phone number",
	"company": "organization name",
}


def send_enquiry(team, details):
	payload = enquiry_payload(team, details)
	try:
		post_to_frappe_io(ENDPOINT, payload)
	except Exception:
		# Deferred, so the log survives the rollback that the throw below causes.
		frappe.log_error(
			title="Could not send the Enterprise enquiry to frappe.io",
			reference_doctype="Team",
			reference_name=team.name,
			defer_insert=True,
		)
		frappe.throw(COULD_NOT_SEND)


def enquiry_payload(team, details) -> dict:
	if not isinstance(details, dict):
		frappe.throw("Please fill in the form")
	values = {key: field(details, key, FIELD_LIMIT) for key in REQUIRED}
	for key, label in REQUIRED.items():
		if not values[key]:
			frappe.throw(f"Please enter your {label}")
	# Mandatory on frappe.io's form too, but taken from the team instead of asked.
	if not team.country:
		frappe.throw(NO_COUNTRY)
	return {
		**values,
		"phone": valid_phone(values["phone"]),
		"email": valid_email(field(details, "email", FIELD_LIMIT)),
		"designation": choice(details, "designation", DESIGNATIONS),
		"number_of_employees": choice(details, "number_of_employees", EMPLOYEE_COUNTS),
		"message": field(details, "message", MESSAGE_LIMIT),
		"apps": json.dumps(plan_apps(details.get("plan"))),
		"team": team.name,
		# The account that sent it, since the customer may type any email above.
		"account_email": frappe.session.user,
		"country": team.country,
		"currency": team.currency,
	}


def field(details: dict, key: str, limit: int) -> str:
	value = str(details.get(key) or "").strip()
	if len(value) > limit:
		frappe.throw(f"Please keep the {key.replace('_', ' ')} to at most {limit} characters")
	return value


def choice(details: dict, key: str, options: tuple[str, ...]) -> str:
	value = field(details, key, FIELD_LIMIT)
	if value not in options:
		frappe.throw(f"Please choose your {key.replace('_', ' ')}")
	return value


# Frappe's validator matches only the start and skips empty values; frappe.io needs exactly one address.
def valid_email(email: str) -> str:
	if not (email and EMAIL_MATCH_PATTERN.fullmatch(email)):
		frappe.throw(INVALID_EMAIL)
	return email


# frappe.io's Phone field refuses a number that phonenumbers cannot read, and needs the country code.
def valid_phone(phone: str) -> str:
	try:
		valid = is_valid_number(parse(phone))
	except NumberParseException:
		valid = False
	if not valid:
		raise frappe.ValidationError(INVALID_PHONE)
	return phone


# The apps of the plan the customer asked about, so sales sees which products they want.
def plan_apps(plan) -> list[str]:
	if not isinstance(plan, str):
		return []
	apps_covered = frappe.db.get_value(
		"Enterprise Warranty Plan", {"name": plan, "enabled": 1}, "apps_covered"
	)
	return lines(apps_covered)
