# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Frappe's Helpdesk at support.frappe.io: its new ticket form, filing a ticket the user wrote, and adding to one."""

import json
import re
from urllib.parse import quote

import frappe
import requests
from frappe.utils import escape_html, get_url, md_to_html

DEFAULT_URL = "https://support.frappe.io"
TEMPLATE = "Default"
GET_TEMPLATE = "helpdesk.helpdesk.doctype.hd_ticket_template.api.get_one"
TIMEOUT_SECONDS = 30
# Added after what the user wrote, never in the draft they edit; the link lets support open the chat
FOOTER = '<p><em>Written with <a href="{link}">Troubleshoot</a> on Frappe Cloud.</em></p>'
REPLY_FOOTER = (
	'<p><em>Added context from <a href="{link}">Troubleshoot</a> on Frappe Cloud, sent by {user}.</em></p>'
)
# Helpdesk's customer reply: it reopens the ticket and tells the assigned agents
CUSTOMER_REPLY = "create_communication_via_contact"
# Helpdesk's Field Dependency feature writes these into each generated form script
CHANGE_HANDLER = re.compile(r"(\w+)\s*:\s*\(newVal\)\s*=>\s*update_(\w+)\(newVal\)")
OPTIONS_JSON = re.compile(r"^//JSON: (\".*\")\s*$", re.MULTILINE)
# A thread longer than this is cut, keeping its start
MAX_THREAD = 60
TICKET_FIELDS = [
	"name",
	"subject",
	"status",
	"ticket_type",
	"opening_date",
	"resolution_date",
	"description",
	"resolution_details",
]


def is_set_up() -> bool:
	settings = frappe.get_cached_doc("Press Settings")
	return bool(
		settings.helpdesk_api_key and settings.get_password("helpdesk_api_secret", raise_exception=False)
	)


class Helpdesk:
	"""Calls Helpdesk as the service account in Press Settings, which must be a Helpdesk agent."""

	def __init__(self):
		if not is_set_up():
			frappe.throw("Helpdesk isn't set up. Fill in the Helpdesk section of Press Settings.")
		settings = frappe.get_cached_doc("Press Settings")
		self.url = (settings.helpdesk_url or DEFAULT_URL).rstrip("/")
		secret = settings.get_password("helpdesk_api_secret")
		self.headers = {"Authorization": f"token {settings.helpdesk_api_key}:{secret}"}

	def template(self) -> dict:
		"""The new ticket form's fields with their meta, and its form scripts."""
		return self.call("GET", f"/api/method/{GET_TEMPLATE}", params={"name": TEMPLATE})["message"]

	def template_rows(self) -> list[dict]:
		"""The template's own rows, which say which fields a customer sees."""
		return self.call("GET", f"/api/resource/HD Ticket Template/{TEMPLATE}")["data"]["fields"]

	def names(self, doctype: str) -> list[str]:
		"""The records a Link field can point at, such as the ticket types."""
		params = {"fields": json.dumps(["name"]), "limit_page_length": 100}
		return [row["name"] for row in self.call("GET", f"/api/resource/{doctype}", params=params)["data"]]

	def file_ticket(self, ticket: dict, conversation: str) -> str:
		"""File a ticket raised by the signed-in user, and return its page on the customer portal."""
		footer = FOOTER.format(link=chat_link(conversation))
		doc = {**ticket, "description": md_to_html(ticket["description"]) + footer}
		# Helpdesk's api.new raises every ticket as its caller; an agent may insert one for a customer
		doc |= {"raised_by": frappe.session.user, "source": "Portal"}
		name = self.call("POST", "/api/resource/HD Ticket", json=doc)["data"]["name"]
		return self.page(name)

	def add_reply(self, ticket: int, message: str, conversation: str) -> str:
		"""Add a message to the ticket's thread as the service account, and return the ticket's page."""
		footer = REPLY_FOOTER.format(link=chat_link(conversation), user=escape_html(frappe.session.user))
		body = {"run_method": CUSTOMER_REPLY, "message": md_to_html(message) + footer}
		self.call("POST", f"/api/resource/HD Ticket/{ticket}/", json=body)
		return self.page(ticket)

	def page(self, ticket: int | str) -> str:
		"""The ticket's page on the customer portal."""
		return f"{self.url}/helpdesk/my-tickets/{ticket}"

	def tickets_raised_by(self, email: str, limit: int) -> list[dict]:
		"""The newest tickets that `email` raised."""
		return self.list("HD Ticket", [["raised_by", "=", email]], TICKET_FIELDS, limit)

	def own_ticket(self, email: str, ticket: int) -> dict | None:
		"""The ticket, only if `email` raised it: someone else's reads as missing."""
		rows = self.list("HD Ticket", [["name", "=", ticket], ["raised_by", "=", email]], TICKET_FIELDS, 1)
		return rows[0] if rows else None

	def thread(self, ticket: int) -> list[dict]:
		"""A ticket's emails, from the customer and from support, oldest first.

		Agents' internal notes are HD Ticket Comments, which this never reads.
		"""
		filters = [
			["reference_doctype", "=", "HD Ticket"],
			["reference_name", "=", ticket],
			["communication_type", "=", "Communication"],
		]
		fields = ["sent_or_received", "content", "creation"]
		return self.list("Communication", filters, fields, MAX_THREAD, order_by="creation asc")

	def list(
		self, doctype: str, filters: list, fields: list[str], limit: int, order_by: str = "creation desc"
	) -> list[dict]:
		params = {
			"filters": json.dumps(filters),
			"fields": json.dumps(fields),
			"order_by": order_by,
			"limit_page_length": limit,
		}
		return self.call("GET", f"/api/resource/{doctype}", params=params)["data"]

	def call(self, method: str, path: str, **kwargs) -> dict:
		response = requests.request(
			method, f"{self.url}{path}", headers=self.headers, timeout=TIMEOUT_SECONDS, **kwargs
		)
		if not response.ok:
			reason = error_message(response)
			frappe.throw(f"Helpdesk returned {response.status_code} for {path.split('?')[0]}: {reason}")
		return response.json()


def chat_link(conversation: str) -> str:
	"""The Troubleshoot chat on the dashboard, which support staff can open read-only."""
	return f"{get_url()}/dashboard/troubleshoot/{quote(conversation, safe='')}"


def error_message(response: requests.Response) -> str:
	"""The message Helpdesk gave with an error, so the user and support can see why it refused."""
	try:
		body = response.json()
	except ValueError:
		return response.text[:200]
	messages = json.loads(body.get("_server_messages") or "[]")
	if messages:
		return json.loads(messages[0]).get("message", "")[:300]
	return str(body.get("exception") or body.get("exc_type") or "")[:300]


def dependencies(scripts: list[str] | None) -> dict[str, tuple[str, dict[str, list[str]]]]:
	"""Each dependent field's parent, and its options for each parent value, from generated form scripts."""
	found = {}
	for script in scripts or []:
		handler, options = CHANGE_HANDLER.search(script), OPTIONS_JSON.search(script)
		if handler and options:
			parent, child = handler.groups()
			# The JSON sits in the script as a string literal, so it decodes twice
			found[child] = (parent, json.loads(json.loads(options.group(1))))
	return found
