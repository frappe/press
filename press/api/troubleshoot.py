# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""The Troubleshoot chat: ask a question, then poll the conversation until the answer is in."""

import json

import frappe

from press.access import ownership
from press.api import client
from press.guards import role_guard
from press.mcp import check_troubleshoot_enabled
from press.press.doctype.troubleshoot_consent import troubleshoot_consent as consent
from press.press.doctype.troubleshoot_conversation import access, staff_view, ticket_form, usage_limit
from press.press.doctype.troubleshoot_conversation.chat_model import ChatModel, tool_result
from press.press.doctype.troubleshoot_conversation.troubleshoot_conversation import (
	ACCESS_SKIPPED_FOR_QUESTION,
	RESOURCE_TYPES,
	TroubleshootConversation,
	known_time_zone,
)
from press.press.doctype.troubleshoot_settings.troubleshoot_settings import check_settings

# The picker searches what it loaded, so a team with more of a kind sees the first ones only
RESOURCE_LIMIT = 500
SITE_PLACES = ["group", "server"]
# The sidebar lists the most recent ones
PAST_CONVERSATION_LIMIT = 50
MAX_FEEDBACK_CHARS = 2000


@frappe.whitelist(methods=["POST"])
def reply(
	message: str | None = None,
	conversation: str | None = None,
	resource_type: str | None = None,
	resource: str | None = None,
	allow_database_queries: bool = False,
	allow_bench_access: bool = True,
	time_zone: str | None = None,
	grants: list | str | None = None,
) -> dict:
	"""Ask a question, in a new conversation or an existing one, or retry an answer that failed.

	`time_zone` is the browser's, such as "Asia/Kolkata", so the model reads the user's times in it.
	`grants` are the sites and bench groups besides the picked one that a new chat may read.
	"""
	start_team_context()
	model = ChatModel()  # Refuses now, not in the job, when the model isn't set up
	check_settings()
	consent.check_consent()
	usage_limit.check_limit(frappe.local.team().name)
	doc = (
		# Locked, so a second request waits for this one and then sees it Running
		own_conversation(conversation, for_update=True)
		if conversation
		else start_conversation(
			message, resource_type, resource, allow_database_queries, allow_bench_access, grants
		)
	)
	status, _ = doc.current_status()
	if status == "Waiting" and message and doc.access_request:
		# Asking something else is a no to the access request, and the chat goes on with the question
		doc.skip_access_request(ACCESS_SKIPPED_FOR_QUESTION)
		status = "Idle"
	if status == "Running" or (status == "Waiting" and message):
		frappe.throw(
			"Troubleshoot is still answering the last question. Wait for its answer, then send yours."
		)
	if status == "Waiting":
		# A retry: the browser fetches what the answer waits on while it polls, and the answer goes on
		return {"conversation": doc.name}
	if message:
		doc.check_room(model, message)
		doc.close_paused_calls()
		doc.add_message({"role": "user", "content": message})
	elif status != "Failed":
		frappe.throw("Send a question: there is no failed answer to retry")

	if (zone := known_time_zone(time_zone)) and zone != doc.time_zone:
		doc.db_set("time_zone", zone)
	# A retry after a lost wait goes on with the round that paused, which asks the page again
	doc.start_run(first_round=bool(message) or doc.status != "Waiting")
	return {"conversation": doc.name}


@frappe.whitelist()
def get_conversation(name: str) -> dict:
	"""The conversation's status, and its questions and answers for the chat page.

	Frappe Cloud staff who read chats in Desk get any conversation, read-only, at the customer's link.
	"""
	doc, read_only = readable_conversation(name)
	status, error = doc.current_status()
	transcript = doc.transcript()
	return {
		"name": doc.name,
		"read_only": read_only,
		# Whose chat staff are reading; the page names them in its banner
		"owner": doc.user if read_only else None,
		"status": status,
		"error": error,
		"resource_type": doc.resource_type,
		"resource": doc.resource,
		"allow_database_queries": doc.allow_database_queries,
		"allow_bench_access": doc.allow_bench_access,
		"messages": doc.chat_view(transcript),
		"feedback": doc.feedback_view(transcript),
		# The steps of the answer in the works, which the page shows until the answer is in
		"progress": doc.progress_view(transcript) if status in ("Running", "Waiting") else None,
		"context": doc.context_usage(),
		# What the browser must fetch from GitHub before the answer goes on
		"browser_fetches": json.loads(doc.browser_fetches or "[]") if status == "Waiting" else [],
		# The other sites and bench groups the chat may read, and what Troubleshoot asks for
		"grants": grant_rows(doc),
		"access_request": json.loads(doc.access_request or "null") if status == "Waiting" else None,
	}


@frappe.whitelist(methods=["POST"])
def rate_conversation(name: str, rating: int) -> dict:
	"""Save the user's stars for a chat, from 1 to 5. A later rating replaces it."""
	start_team_context()
	stars = int(rating)
	if not 1 <= stars <= 5:
		frappe.throw("Pick from 1 to 5 stars")
	doc = own_conversation(name)
	# Not modified: the chat list and the lost-wait check read it as the chat's last activity
	doc.db_set({"rating": stars / 5, "feedback_dismissed": 0}, update_modified=False)
	return doc.feedback_view()


@frappe.whitelist(methods=["POST"])
def save_feedback(name: str, feedback: str) -> dict:
	"""Save what the user wrote with their rating."""
	start_team_context()
	doc = own_conversation(name)
	doc.db_set("feedback", (feedback or "").strip()[:MAX_FEEDBACK_CHARS], update_modified=False)
	return doc.feedback_view()


@frappe.whitelist(methods=["POST"])
def dismiss_feedback(name: str) -> dict:
	"""Close the rating card for a chat, so it doesn't come back."""
	start_team_context()
	doc = own_conversation(name)
	doc.db_set("feedback_dismissed", 1, update_modified=False)
	return doc.feedback_view()


@frappe.whitelist(methods=["POST"])
def submit_browser_fetches(conversation: str, results: list | str) -> dict:
	"""What the browser got for the fetches an answer waits on, as {url, status, body, reset} each."""
	start_team_context()
	results = frappe.parse_json(results) if isinstance(results, str) else results
	doc = own_conversation(conversation, for_update=True)
	doc.resume_with(results if isinstance(results, list) else [])
	return {"conversation": doc.name}


@frappe.whitelist()
def get_conversations() -> list[dict]:
	"""The user's past conversations in this team, newest first, for the chat page's sidebar."""
	start_team_context()
	rows = frappe.get_all(
		"Troubleshoot Conversation",
		filters={"user": frappe.session.user, "team": frappe.local.team().name},
		fields=["name", "title", "resource_type", "resource", "creation", "modified"],
		order_by="modified desc",
		limit=PAST_CONVERSATION_LIMIT,
	)
	for row in rows:
		row.resource_title = resource_title(row.resource_type, row.resource)
	return rows


def resource_title(resource_type: str | None, resource: str | None) -> str | None:
	"""What the dashboard calls the picked resource: a bench's or server's title, a site's name."""
	if not resource or resource_type not in RESOURCE_TYPES:
		return None
	title_field = RESOURCE_TYPES[resource_type][1]
	return (title_field and frappe.db.get_value(resource_type, resource, title_field)) or resource


@frappe.whitelist()
def get_consent() -> dict:
	"""The notice about how Troubleshoot uses data, and whether the user agreed to it in this team."""
	start_team_context()
	notice, version = consent.current_notice()
	updated = frappe.db.get_single_value("Troubleshoot Settings", "consent_updated")
	return {
		"notice": notice,
		"version": version,
		"updated": str(updated) if updated else None,
		"agreed": consent.has_agreed(version),
		# What changed since the user's last agreement, shown above the notice
		"releases": consent.releases_since_last_agreed(version),
	}


@frappe.whitelist(methods=["POST"])
def agree_to_consent(version: int) -> dict:
	"""Agree to the notice the user read, for the current team."""
	start_team_context()
	consent.agree(version)
	return get_consent()


@frappe.whitelist()
def get_usage() -> dict:
	"""How much of this month's Troubleshoot limit the team has used, and when it starts again."""
	start_team_context()
	team = frappe.local.team().name
	return {"percent_used": usage_limit.percent_used(team), "resets_on": usage_limit.resets_on()}


@frappe.whitelist(methods=["POST"])
def stop_answer(conversation: str) -> dict:
	"""Stop the answer Troubleshoot is working on, and keep what it did so far."""
	start_team_context()
	doc = own_conversation(conversation, for_update=True)
	if doc.status in ("Running", "Waiting"):
		doc.stop()
	return {"status": doc.status}


@frappe.whitelist(methods=["POST"])
def set_database_queries(conversation: str, allow: bool) -> dict:
	"""Let Troubleshoot run read-only queries on the picked site's databases, or those it holds, or stop it."""
	start_team_context()
	doc = own_conversation(conversation)
	if doc.resource_type not in access.GRANTABLE:
		frappe.throw(
			"Site Database Access is for a picked site, bench group or server. Allow other ones from the chat's Access list."
		)
	doc.db_set("allow_database_queries", int(bool(allow)))
	return {"allow_database_queries": doc.allow_database_queries}


@frappe.whitelist(methods=["POST"])
def set_bench_access(conversation: str, allow: bool) -> dict:
	"""Let Troubleshoot read the picked resource's benches and logs, or those it holds, or stop it."""
	start_team_context()
	doc = own_conversation(conversation)
	if doc.resource_type not in access.GRANTABLE:
		frappe.throw(
			"Bench Access is for a picked site, bench group or server. Allow other ones from the chat's Access list."
		)
	doc.db_set("allow_bench_access", int(bool(allow)))
	return {"allow_bench_access": doc.allow_bench_access}


@frappe.whitelist(methods=["POST"])
def set_access(conversation: str, grants: list | str) -> dict:
	"""Replace the sites, bench groups and servers besides the picked one that the chat may read."""
	start_team_context()
	doc = own_conversation(conversation, for_update=True)
	rows = access.clean_rows(frappe.parse_json(grants) if isinstance(grants, str) else grants)
	doc.set("access_grants", [without_reason(row) for row in rows])
	doc.save(ignore_permissions=True)
	return {"grants": grant_rows(doc)}


@frappe.whitelist(methods=["POST"])
def answer_access_request(conversation: str, grants: list | str) -> dict:
	"""Allow what the user ticked of Troubleshoot's request, an empty list for none, and go on with the answer."""
	start_team_context()
	doc = own_conversation(conversation, for_update=True)
	if doc.status != "Waiting" or not doc.access_request:
		frappe.throw(
			"Troubleshoot isn't waiting for access in this chat. Refresh the page to see its answer."
		)
	result = access.answer(doc, frappe.parse_json(grants) if isinstance(grants, str) else grants)
	doc.save(ignore_permissions=True)
	for call in doc.unanswered_calls():
		if call["function"]["name"] == access.REQUEST_TOOL:
			doc.add_message(tool_result(call, result))
	doc.start_run(first_round=False)
	return {"conversation": doc.name, "grants": grant_rows(doc)}


def grant_rows(doc: TroubleshootConversation) -> list[dict]:
	return [
		{
			"resource_type": row.resource_type,
			"resource": row.resource,
			"database": row.database,
			"bench": row.bench,
		}
		for row in doc.access_grants
	]


def without_reason(row: dict) -> dict:
	return {key: row[key] for key in ("resource_type", "resource", "database", "bench")}


@frappe.whitelist()
def get_resources() -> list[dict]:
	"""The team's sites, benches and servers that a conversation can be about, as the dashboard lists them."""
	start_team_context()
	groups = []
	for doctype, (label, title_field) in RESOURCE_TYPES.items():
		# A site's bench group and server, so the access dialogs can list what a group or server covers
		places = SITE_PLACES if doctype == "Site" else []
		fields = ["name", *([title_field] if title_field else []), *places]
		rows = client.get_list(doctype, fields=fields, limit=RESOURCE_LIMIT)
		items = [
			{
				"name": row["name"],
				"title": (title_field and row[title_field]) or row["name"],
				**{field: row[field] for field in places},
			}
			for row in rows
		]
		groups.append({"doctype": doctype, "label": label, "items": items})
	return groups


@frappe.whitelist()
def get_ticket_form() -> dict:
	"""Helpdesk's new ticket form as this team sees it, for the editable preview of a ticket draft."""
	start_team_context()
	return ticket_form.get_form()


@frappe.whitelist(methods=["POST"])
def create_ticket(
	conversation: str, draft: str, subject: str, description: str, fields: dict | str | None = None
) -> dict:
	"""File the user's version of one of Troubleshoot's ticket drafts on Helpdesk."""
	start_team_context()
	values = frappe.parse_json(fields) if isinstance(fields, str) else fields or {}
	doc = own_conversation(conversation)
	return {"ticket": doc.file_support_ticket(draft, subject, description, values)}


@frappe.whitelist(methods=["POST"])
def send_ticket_reply(conversation: str, draft: str, message: str) -> dict:
	"""Add the user's version of one of Troubleshoot's reply drafts to their ticket on Helpdesk."""
	start_team_context()
	doc = own_conversation(conversation)
	return {"ticket": doc.send_ticket_reply(draft, message)}


def start_team_context():
	check_troubleshoot_enabled()
	# Staff act as a member of the team picked in the dashboard, as the Troubleshoot banner says
	frappe.flags.in_team_context = True


def start_conversation(
	message: str | None,
	resource_type: str | None,
	resource: str | None,
	allow_database_queries: bool = False,
	allow_bench_access: bool = True,
	grants: list | str | None = None,
) -> TroubleshootConversation:
	question = (message or "").strip()
	if not question:
		frappe.throw("Ask a question to start a conversation. Type it in the box and send it.")
	if resource:
		check_resource(resource_type, resource)

	doc = TroubleshootConversation(
		{
			"doctype": "Troubleshoot Conversation",
			"team": frappe.local.team().name,
			"user": frappe.session.user,
			"resource_type": resource_type if resource else None,
			"resource": resource,
			# The switches cover the picked resource, and what a bench group or server holds
			"allow_database_queries": bool(
				allow_database_queries and resource and resource_type in access.GRANTABLE
			),
			"allow_bench_access": bool(allow_bench_access and resource and resource_type in access.GRANTABLE),
			"access_grants": [
				without_reason(row)
				for row in access.clean_rows(frappe.parse_json(grants) if isinstance(grants, str) else grants)
			],
			"provider": frappe.db.get_single_value("Press Settings", "troubleshoot_provider"),
			"title": question[:140],
		}
	)
	return doc.insert(ignore_permissions=True)


def check_resource(resource_type: str | None, resource: str):
	if not resource_type or resource_type not in RESOURCE_TYPES:
		frappe.throw(
			"Pick a site, bench or server from the list. The one sent isn't a kind that Troubleshoot reads."
		)
		return
	# The same rule as the picker: the team owns it and the user's Press Roles allow it
	if not (
		ownership.has_document_access(resource_type, resource) and role_guard.permits(resource_type, resource)
	):
		frappe.throw(f"You don't have access to {resource_type} {resource}", frappe.PermissionError)


def own_conversation(name: str, for_update: bool = False) -> TroubleshootConversation:
	doc = TroubleshootConversation("Troubleshoot Conversation", name, for_update=for_update)
	check_own(doc)
	return doc


def check_own(doc: TroubleshootConversation):
	if doc.user != frappe.session.user or doc.team != frappe.local.team().name:
		frappe.throw("Not permitted", frappe.PermissionError)


def readable_conversation(name: str) -> tuple[TroubleshootConversation, bool]:
	"""The user's own conversation, or any one, read-only, for staff who read chats in Desk.

	Staff skip the team checks: the chat is the customer's, whichever team the dashboard has picked.
	"""
	doc = TroubleshootConversation("Troubleshoot Conversation", name)
	if doc.user == frappe.session.user:
		start_team_context()
		check_own(doc)
		return doc, False
	if not staff_view.can_read(doc):
		frappe.throw("Not permitted", frappe.PermissionError)
	staff_view.log_view(doc)
	return doc, True
