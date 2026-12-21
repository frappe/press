# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""What a conversation may read: the picked resource's switches, and the user's grants."""

import json

import frappe

from press.access import ownership
from press.guards import role_guard

# Each tool that reads through the Agent, and the argument that names what it reads: a Site or a Bench.
# A log tool says which with its log_type. A new Agent-backed tool must be added here, or it's refused.
BENCH_TOOL_TARGETS = {
	"read_bench_code": ("bench", "Bench"),
	"get_bench_storage_breakdown": ("bench", "Bench"),
	"bench_get_processes": ("name", "Bench"),
	"analytics_mariadb_processlist": ("site", "Site"),
	"log_browser_list_logs": ("doc_name", None),
	"log_browser_read_log": ("doc_name", None),
}
LOG_TYPES = {"site": "Site", "bench": "Bench"}
GRANTABLE = ("Site", "Release Group", "Server")
REQUEST_TOOL = "request_access"
# Sent before every reply, so the model must not read it as a change, nor narrate it
ACCESS_NOTE = (
	"The access this chat has, sent again before each reply. It isn't news: don't mention it to the user "
	"unless they ask, or a call was refused for access."
)
# Each kind of access, and what it lets the model read: the prompt names both, so the model knows to ask
ACCESS_KINDS = (
	(
		"databases",
		"Site Database Access",
		"read-only SQL queries on a site's database, such as a count of its DocTypes or its Error Log rows",
	),
	(
		"benches",
		"Bench Access",
		"a site's logs and running queries, and its bench's code, disk usage, logs and processes",
	),
)
ASK_RULE = (
	"Access to a bench group or server covers its benches and sites. A note after the chat, sent again "
	"before each reply, says which access this chat has. When an answer needs access the chat doesn't "
	f"have, for the picked site or any other, call {REQUEST_TOOL} to ask the user. Never tell the user you "
	"can't check something that this access would let you check."
)
# The same all chat long, so the system prompt stays cached; the access itself goes in a note after the chat
GUIDE = " ".join(
	[
		"Two kinds of access let you read more:",
		*(f"{label} gives {reads}." for _, label, reads in ACCESS_KINDS),
		ASK_RULE,
	]
)
ALREADY_ALLOWED = "This chat already has that access. Go on with the tools."
NOTHING_TO_ASK = (
	"Error: nothing to ask for. Give rows with resource_type Site, Release Group or Server, and database "
	"or bench set."
)


class NeedsAccess(Exception):
	"""The model asked for access the chat doesn't have: the answer waits for the user's decision."""

	def __init__(self, resources: list[dict]):
		super().__init__("Waiting for the user to allow access")
		self.resources = resources


class Scope:
	"""The sites, bench groups and servers one kind of access was given for, and what they cover."""

	def __init__(self):
		self.names: dict[str, set[str]] = {doctype: set() for doctype in GRANTABLE}

	def __bool__(self) -> bool:
		return any(self.names.values())

	def has(self, doctype: str, name: str) -> bool:
		return name in self.names[doctype]

	def site(self, name: str) -> bool:
		"""The site itself, its bench group or its server."""
		if self.has("Site", name):
			return True
		place = frappe.db.get_value("Site", name, ["group", "server"], as_dict=True)
		return bool(place) and (self.has("Release Group", place.group) or self.has("Server", place.server))

	def bench(self, name: str) -> bool:
		"""The bench of a site, or a bench in a bench group or on a server."""
		place = frappe.db.get_value("Bench", name, ["group", "server"], as_dict=True)
		if place and (self.has("Release Group", place.group) or self.has("Server", place.server)):
			return True
		return any(frappe.db.get_value("Site", site, "bench") == name for site in self.names["Site"])

	def covers(self, doctype: str, name: str) -> bool:
		if doctype == "Site":
			return self.site(name)
		if doctype == "Bench":
			return self.bench(name)
		# A bench group or server is covered only as itself: a grant of its parts doesn't cover the rest
		return self.has(doctype, name)

	def describe(self) -> str:
		kinds = (("Site", "the sites"), ("Release Group", "the bench groups"), ("Server", "the servers"))
		return "; ".join(
			f"{label} {', '.join(sorted(self.names[doctype]))}"
			for doctype, label in kinds
			if self.names[doctype]
		)


class Access:
	"""What one conversation may read now, from the picked resource's switches and the user's grants."""

	def __init__(self, conversation: str):
		doc = frappe.db.get_value(
			"Troubleshoot Conversation",
			conversation,
			["resource_type", "resource", "allow_database_queries", "allow_bench_access"],
			as_dict=True,
		)
		self.databases = Scope()
		self.benches = Scope()
		if doc.resource_type in GRANTABLE and doc.resource:
			self.add(doc.resource_type, doc.resource, doc.allow_database_queries, doc.allow_bench_access)
		for row in grants_of(conversation):
			self.add(row.resource_type, row.resource, row.database, row.bench)

	def add(self, resource_type: str, resource: str, database, bench):
		if database:
			self.databases.names[resource_type].add(resource)
		if bench:
			self.benches.names[resource_type].add(resource)

	def database(self, site: str) -> bool:
		"""Queries on a site's database: given for the site, its bench group or its server."""
		return self.databases.site(site)

	def bench(self, doctype: str, name: str) -> bool:
		"""Bench Access to a Site, Bench, Release Group or Server, given for it or for what holds it."""
		return self.benches.covers(doctype, name)

	def summary(self) -> str:
		"""The access the chat has now, as sentences for the note after the chat."""
		return " ".join([ACCESS_NOTE, *(self.kind_summary(scope, label) for scope, label, _ in ACCESS_KINDS)])

	def kind_summary(self, scope: str, label: str) -> str:
		given: Scope = getattr(self, scope)
		if given:
			return f"{label}: {given.describe()}."
		return (
			f"No {label}: the user hasn't allowed it. Ask for it with {REQUEST_TOOL} if an answer needs it."
		)


def bench_target(tool: str, arguments: dict) -> tuple[str, str] | None:
	"""The Site or Bench a bench tool call reads, or None when the call doesn't say."""
	argument, doctype = BENCH_TOOL_TARGETS[tool]
	doctype = doctype or LOG_TYPES.get(str(arguments.get("log_type")))
	name = arguments.get(argument)
	return (doctype, name) if doctype and isinstance(name, str) and name else None


def refusal(tool: str, arguments: dict, access: Access) -> str | None:
	"""Why a bench tool call is refused in this chat, or None to run it."""
	target = bench_target(tool, arguments)
	if not target:
		return f"Error: {tool} must name the site or bench it reads."
	if access.bench(*target):
		return None
	return no_access("Bench Access", *target)


def database_refusal(arguments: dict, access: Access) -> str | None:
	"""Why a database query is refused in this chat, or None to run it, or to let the tool say what's wrong."""
	site = arguments.get("site")
	if not isinstance(site, str) or not site or access.database(site):
		return None
	return no_access("Site Database Access", "Site", site)


def no_access(label: str, doctype: str, name: str) -> str:
	# Not "Error:": a refusal is no fault, and the prompt treats errors as reported to the team
	return f"No access: this chat has no {label} to {doctype} {name}. Call {REQUEST_TOOL} to ask the user."


def grants_of(conversation: str) -> list:
	return frappe.get_all(
		"Troubleshoot Access Grant",
		{"parent": conversation, "parenttype": "Troubleshoot Conversation"},
		["resource_type", "resource", "database", "bench"],
	)


def clean_rows(rows) -> list[dict]:
	"""Rows the team may grant: its own sites, bench groups and servers, one row for each."""
	cleaned = {}
	for row in rows if isinstance(rows, list) else []:
		resource_type, resource = row.get("resource_type"), row.get("resource")
		if resource_type not in GRANTABLE or not isinstance(resource, str) or not resource:
			continue
		if not (
			ownership.has_document_access(resource_type, resource)
			and role_guard.permits(resource_type, resource)
		):
			frappe.throw(f"You don't have access to {resource_type} {resource}", frappe.PermissionError)
		database = int(bool(row.get("database")))
		bench = int(bool(row.get("bench")))
		if database or bench:
			cleaned[(resource_type, resource)] = {
				"resource_type": resource_type,
				"resource": resource,
				"database": database,
				"bench": bench,
				**({"reason": str(row["reason"])[:200]} if row.get("reason") else {}),
			}
	return list(cleaned.values())


def request(conversation: str, rows) -> str:
	"""Raises NeedsAccess with the rows the chat doesn't have yet; otherwise why there is nothing to ask."""
	asked = clean_rows(rows)
	if not asked:
		return NOTHING_TO_ASK
	access = Access(conversation)
	missing = []
	for row in asked:
		# Asked only for what nothing already given covers, such as a site on a server the chat can read
		wants_database = row["database"] and not access.databases.covers(
			row["resource_type"], row["resource"]
		)
		wants_bench = row["bench"] and not access.bench(row["resource_type"], row["resource"])
		if wants_database or wants_bench:
			missing.append({**row, "database": int(wants_database), "bench": int(wants_bench)})
	if missing:
		raise NeedsAccess(missing)
	return ALREADY_ALLOWED


def merged(rows: list[dict]) -> list[dict]:
	"""One row per resource, with the access of every row for it: requests of several calls in one reply."""
	rows_by_resource: dict[tuple, dict] = {}
	for row in rows:
		key = (row["resource_type"], row["resource"])
		if same := rows_by_resource.get(key):
			same["database"] = int(same["database"] or row["database"])
			same["bench"] = int(same["bench"] or row["bench"])
		else:
			rows_by_resource[key] = dict(row)
	return list(rows_by_resource.values())


def answer(conversation, granted: list[dict]) -> str:
	"""Save what the user allowed of a pending request, and the tool result that tells the model."""
	asked = json.loads(conversation.access_request or "[]")
	ticked = {(row["resource_type"], row["resource"]): row for row in clean_rows(granted)}
	# Only what was asked is granted here, so the outcome the model reads is exactly what changed
	allowed = {}
	for row in asked:
		key = (row["resource_type"], row["resource"])
		if got := ticked.get(key):
			allowed[key] = {
				**row,
				"database": int(bool(row["database"] and got["database"])),
				"bench": int(bool(row["bench"] and got["bench"])),
			}
	for row in allowed.values():
		if row["database"] or row["bench"]:
			save_grant(conversation, row)
	lines = [outcome(row, allowed.get((row["resource_type"], row["resource"]))) for row in asked]
	return "\n".join(lines) or "The user allowed nothing new. Answer with what you have."


def save_grant(conversation, row: dict):
	"""Add the row's access to the chat's grants, merging with a row for the same resource."""
	for grant in conversation.access_grants:
		if (grant.resource_type, grant.resource) == (row["resource_type"], row["resource"]):
			grant.database = int(grant.database or row["database"])
			grant.bench = int(grant.bench or row["bench"])
			return
	conversation.append(
		"access_grants", {key: row[key] for key in ("resource_type", "resource", "database", "bench")}
	)


def outcome(asked: dict, allowed: dict | None) -> str:
	got = [
		label
		for key, label in (("database", "Site Database Access"), ("bench", "Bench Access"))
		if asked.get(key) and allowed and allowed.get(key)
	]
	refused = [
		label
		for key, label in (("database", "Site Database Access"), ("bench", "Bench Access"))
		if asked.get(key) and not (allowed and allowed.get(key))
	]
	parts = [f"allowed {' and '.join(got)}"] if got else []
	parts += [f"declined {' and '.join(refused)}"] if refused else []
	return f"{asked['resource_type']} {asked['resource']}: the user {', and '.join(parts)}."
