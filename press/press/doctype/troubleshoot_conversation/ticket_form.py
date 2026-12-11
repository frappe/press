# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Helpdesk's new ticket form as a member of this team sees it, for Troubleshoot's ticket drafts."""

import json
from urllib.parse import quote

import frappe
from frappe.utils import get_url, get_url_to_form

from press.api import client
from press.press.doctype.troubleshoot_conversation import field_conditions, helpdesk

# Every ticket is a Frappe Cloud one, under the Custom module, which needs no sub module: the customer
# never picks them, and the description names the site, bench or server instead
FIXED = {"custom_app": "Frappe Cloud", "custom_reference_module": "Custom"}
SUBJECT_LENGTH = 140
CACHE_KEY = "troubleshoot_ticket_form"
CACHE_SECONDS = 10 * 60
# An unreadable requirement is left to Helpdesk, which still refuses the ticket with its reason
NEVER = {"all": [], "never": True}
# Consent that only the user may give; the model never answers it
USER_ONLY = {"custom_allow_database_access"}
# Helpdesk's own scripts set these from the chosen site; Troubleshoot doesn't reproduce that yet
LEFT_OUT = {"custom_subsite", "custom_is_managed_press"}
# Helpdesk lists the customer's records through Frappe Cloud; here they come from the current team,
# through the dashboard's own list queries, which already leave out archived ones
TEAM_RECORDS = {
	"custom_site_name": ("Site", "name"),
	"custom_bench_name": ("Release Group", "title"),
	"custom_server_name": ("Server", "title"),
}
# What the description calls a picked resource, and its folder in the dashboard's URLs
RESOURCE_PAGES = {
	"Site": ("Site", "sites"),
	"Release Group": ("Bench", "groups"),
	"Server": ("Server", "servers"),
}


def get_form() -> dict:
	"""The form's fields with their options, and Helpdesk's description template."""
	form = frappe.cache.get_value(CACHE_KEY)
	if not form:
		form = load_form()
		frappe.cache.set_value(CACHE_KEY, form, expires_in_sec=CACHE_SECONDS)
	return {**form, "fields": [with_team_records(field) for field in form["fields"]]}


def load_form() -> dict:
	desk = helpdesk.Helpdesk()
	template = desk.template()
	visible = {row["fieldname"] for row in desk.template_rows() if customer_sees(row)} - LEFT_OUT
	rules = helpdesk.dependencies(template.get("_form_script"))
	fields = [form_field(desk, field, rules) for field in template["fields"] if field["fieldname"] in visible]
	return {"fields": fields, "description_template": template.get("description_template") or ""}


def customer_sees(row: dict) -> bool:
	# Older Helpdesk marks hidden rows with hide_from_customer, newer with visible_to
	return not row.get("hide_from_customer") and row.get("visible_to") != "Agents"


def form_field(desk: helpdesk.Helpdesk, field: dict, rules: dict) -> dict:
	fieldname, fieldtype = field["fieldname"], field["fieldtype"]
	out = {"fieldname": fieldname, "label": field.get("label") or fieldname, "type": fieldtype}
	out |= {"required": bool(field.get("required")), "user_only": fieldname in USER_ONLY}
	if fieldname in rules:
		out["depends_on"], out["options_by_parent"] = rules[fieldname]
	elif fieldtype == "Select":
		out["options"] = [option for option in (field.get("options") or "").split("\n") if option]
	elif fieldtype == "Link" and not field.get("url_method"):
		out["options"] = desk.names(field["options"])
	if fieldname in FIXED:
		out |= {"default": FIXED[fieldname], "fixed": True}
	out["shown_if"] = field_conditions.parse_or(field.get("depends_on"), None)
	# No requirement condition means never required, not always
	out["required_if"] = field_conditions.parse_or(field.get("mandatory_depends_on"), NEVER) or NEVER
	return out


def with_team_records(field: dict) -> dict:
	if field["fieldname"] not in TEAM_RECORDS:
		return field
	doctype, label = TEAM_RECORDS[field["fieldname"]]
	rows = client.get_list(doctype, fields=["name", label], limit=100)
	return {**field, "options": [{"label": row[label] or row["name"], "value": row["name"]} for row in rows]}


def draft(subject: str, description: str, values: dict) -> dict:
	"""The model's draft: values the form doesn't accept are dropped, and named so it can tell the user.

	A picked site fills the site's name; a value the model sends wins, unless the form refuses it.
	"""
	subject, description = check_text(subject, description)
	form = get_form()
	known = resource_values()
	fields, dropped = clean(form, {**known, **values}, by_user=False)
	if refused := {key: value for key, value in known.items() if key in dropped and values.get(key) != value}:
		fields, dropped = clean(form, {**known, **values, **refused}, by_user=False)
	return {
		"subject": subject,
		"description": description,
		"fields": fields,
		"dropped": dropped,
		"missing": [field["label"] for field in missing_fields(form, fields)],
		"choices": choices(form, fields),
	}


def resource_values() -> dict:
	"""The ticket values that the conversation's picked site gives. Helpdesk hides bench and server names
	under the Custom module, so the description names those."""
	conversation = frappe.flags.get("troubleshoot_conversation")
	if not conversation:
		return {}
	resource_type, resource = frappe.db.get_value(
		"Troubleshoot Conversation", conversation, ["resource_type", "resource"]
	)
	if resource_type != "Site" or not resource:
		return {}
	return {"custom_site_name": resource}


def resource_line(resource_type: str | None, resource: str | None) -> str:
	"""The description's closing line: the picked site, bench or server, with its dashboard and desk pages."""
	if not resource or resource_type not in RESOURCE_PAGES:
		return ""
	noun, folder = RESOURCE_PAGES[resource_type]
	title = resource if resource_type == "Site" else frappe.db.get_value(resource_type, resource, "title")
	dashboard = f"{get_url()}/dashboard/{folder}/{quote(resource, safe='')}"
	desk = get_url_to_form(resource_type, resource)
	return f"\n\n{noun}: {title or resource} ([dashboard]({dashboard})) ([desk]({desk}))"


def choices(form: dict, fields: dict) -> dict:
	"""The values each empty required field takes, by fieldname, for the fields the model may fill."""
	return {
		field["fieldname"]: allowed
		for field in missing_fields(form, fields)
		if not field["user_only"] and (allowed := allowed_options(field, fields)) is not None
	}


def draft_hint() -> str | None:
	"""For the draft round: what the picked resource fills, and the choices still needed."""
	form = get_form()
	fields, _ = clean(form, resource_values(), by_user=False)
	needed = choices(form, fields)
	if not needed:
		return None
	labels = {field["fieldname"]: field["label"] for field in form["fields"]}
	filled = ", ".join(f"{name} = {json.dumps(value)}" for name, value in fields.items())
	lines = [f"- {name} ({labels[name]}): one of {json.dumps(options)}" for name, options in needed.items()]
	return "\n".join(
		[
			f"The ticket form, filled from the picked resource: {filled}.",
			"Send these too in draft_support_ticket's fields, picking the value that fits best:",
			*lines,
		]
	)


def ticket(subject: str, description: str, values: dict) -> dict:
	"""The ticket the user submits, checked against the form as strictly as Helpdesk would."""
	subject, description = check_text(subject, description)
	form = get_form()
	fields, dropped = clean(form, values, by_user=True)
	if dropped:
		frappe.throw(f"These fields have values the form doesn't accept: {', '.join(dropped)}")
	if empty := missing_fields(form, fields):
		frappe.throw(f"Fill in {', '.join(field['label'] for field in empty)}")
	return {"subject": subject, "description": description, **fields}


def missing_fields(form: dict, fields: dict) -> list[dict]:
	"""The fields the form requires, given the values chosen, that are still empty."""
	return [
		field
		for field in form["fields"]
		if field_conditions.holds(field.get("shown_if"), fields)
		and (field["required"] or field_conditions.holds(field.get("required_if", NEVER), fields))
		and not fields.get(field["fieldname"])
	]


def check_text(subject: str, description: str) -> tuple[str, str]:
	subject, description = (subject or "").strip(), (description or "").strip()
	if not (subject and description):
		frappe.throw("A support ticket needs a subject and a description. Fill in both before you file it.")
	return subject[:SUBJECT_LENGTH], description


def clean(form: dict, values: dict, by_user: bool) -> tuple[dict, list[str]]:
	"""The values the form accepts, in field order, and the fieldnames it didn't."""
	fields: dict = {}
	dropped = [name for name in values if name not in {field["fieldname"] for field in form["fields"]}]
	for field in form["fields"]:
		value = FIXED.get(field["fieldname"]) or values.get(field["fieldname"], field.get("default"))
		if value in (None, ""):
			continue
		# Helpdesk hides this field for the values chosen so far, so its value isn't sent
		if not field_conditions.holds(field.get("shown_if"), fields):
			if not by_user:
				dropped.append(field["fieldname"])
			continue
		allowed = allowed_options(field, fields)
		if (field["user_only"] and not by_user) or (allowed is not None and value not in allowed):
			dropped.append(field["fieldname"])
			continue
		fields[field["fieldname"]] = value
	return fields, dropped


def allowed_options(field: dict, chosen: dict) -> list | None:
	"""The values a field takes, given what's chosen so far; None when any text goes."""
	if "options_by_parent" in field:
		return field["options_by_parent"].get(chosen.get(field["depends_on"]), [])
	if field["type"] == "Check":
		return [0, 1, True, False]
	options = field.get("options")
	if options is None:
		return None
	return [option["value"] if isinstance(option, dict) else option for option in options]
