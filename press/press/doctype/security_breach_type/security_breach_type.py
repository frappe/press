# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document

# Breach types seen in the 23-24 December 2026 incident: (name, category, definition).
DECEMBER_2026_BREACH_TYPES = (
	(
		"Logged In as Administrator from Frappe Cloud",
		"Access",
		"The attacker used an abused Frappe Cloud account to log in to your site as Administrator from the dashboard.",
	),
	(
		"Stolen Login or Session Used",
		"Access",
		"The attacker logged in to your site with a login, session or API key taken during the attack.",
	),
	(
		"Password Guessed",
		"Access",
		"The attacker guessed the password of a user of your site and logged in with it.",
	),
	(
		"API Key Created",
		"Access",
		"The attacker generated API keys for a user of your site.",
	),
	(
		"User Records Changed",
		"Access",
		"The attacker changed User records on your site.",
	),
	(
		"Server Script Created or Changed",
		"Code",
		"The attacker created, changed or ran Server Scripts or Reports on your site.",
	),
	(
		"SQL Injection Attempted",
		"Code",
		"The attacker sent requests that tried to inject SQL into your site.",
	),
	(
		"Commands Run in the Bench",
		"Code",
		"The attacker ran commands in the bench that hosts your site.",
	),
	(
		"AI Tools Called",
		"Code",
		"The attacker called the AI tools of your site.",
	),
	(
		"Site Database Scanned",
		"Data",
		"The attacker read your site database directly, including the table of saved passwords.",
	),
	(
		"Site Config Read",
		"Data",
		"The attacker read your site config, which holds the encryption_key and other secrets.",
	),
	(
		"Stored Passwords and Secrets Read",
		"Data",
		"The attacker read passwords and API secrets saved in your site.",
	),
	(
		"AI Settings or Sessions Read",
		"Data",
		"The attacker read the AI provider settings or AI chat sessions of your site.",
	),
	(
		"Emails Read",
		"Data",
		"The attacker read emails in the Email Queue of your site.",
	),
	(
		"Full Database Dump",
		"Data",
		"The attacker made a full copy of your site database.",
	),
	(
		"Offsite Backups Opened",
		"Data",
		"The attacker opened the offsite backup download page of your site.",
	),
)


class SecurityBreachType(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		breach_type: DF.Data
		category: DF.Literal["Access", "Code", "Data"]
		definition: DF.SmallText
		show_in_dashboard: DF.Check
	# end: auto-generated types

	pass


def create_december_2026_breach_types():
	for breach_type, category, definition in DECEMBER_2026_BREACH_TYPES:
		if not frappe.db.exists("Security Breach Type", breach_type):
			frappe.get_doc(
				{
					"doctype": "Security Breach Type",
					"breach_type": breach_type,
					"category": category,
					"definition": definition,
					"show_in_dashboard": 1,
				}
			).insert(ignore_permissions=True)
