# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""What a conversation may read: the picked site's or bench group's switches, and the user's grants."""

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
GRANTABLE = ("Site", "Release Group")
REQUEST_TOOL = "request_access"
ALREADY_ALLOWED = "This chat already has that access. Go on with the tools."
NOTHING_TO_ASK = (
	"Error: nothing to ask for. Give rows with resource_type Site or Release Group, and database or bench "
	"set; database is only for a Site."
)


class NeedsAccess(Exception):
	"""The model asked for access the chat doesn't have: the answer waits for the user's decision."""

	def __init__(self, resources: list[dict]):
		super().__init__("Waiting for the user to allow access")
		self.resources = resources


class Access:
	"""What one conversation may read now, from the saved switches and grants."""

	def __init__(self, conversation: str):
		doc = frappe.db.get_value(
			"Troubleshoot Conversation",
			conversation,
			["resource_type", "resource", "allow_database_queries", "allow_bench_access"],
			as_dict=True,
		)
		self.databases: set[str] = set()
		self.bench_sites: set[str] = set()
		self.bench_groups: set[str] = set()
		if doc.resource_type in GRANTABLE:
			self.add(doc.resource_type, doc.resource, doc.allow_database_queries, doc.allow_bench_access)
		for row in grants_of(conversation):
			self.add(row.resource_type, row.resource, row.database, row.bench)

	def add(self, resource_type: str, resource: str, database, bench):
		if resource_type == "Site" and database:
			self.databases.add(resource)
		if bench:
			(self.bench_sites if resource_type == "Site" else self.bench_groups).add(resource)

	def database(self, site: str) -> bool:
		return site in self.databases

	def bench(self, doctype: str, name: str) -> bool:
		"""A site's Bench Access covers the site and its bench; a bench group's, its benches and their sites."""
		if doctype == "Site":
			return name in self.bench_sites or frappe.db.get_value("Site", name, "group") in self.bench_groups
		if doctype == "Release Group":
			return name in self.bench_groups
		group = frappe.db.get_value("Bench", name, "group")
		sites_bench = {frappe.db.get_value("Site", site, "bench") for site in self.bench_sites}
		return group in self.bench_groups or name in sites_bench

	@property
	def any_bench(self) -> bool:
		return bool(self.bench_sites or self.bench_groups)

	def summary(self) -> str:
		"""The access as a sentence for the system prompt."""
		parts = []
		if self.databases:
			parts.append(f"Site Database Access to {', '.join(sorted(self.databases))}")
		if self.bench_sites:
			parts.append(f"Bench Access to the sites {', '.join(sorted(self.bench_sites))} and their benches")
		if self.bench_groups:
			parts.append(f"Bench Access to the bench groups {', '.join(sorted(self.bench_groups))}")
		have = (
			f"This chat has {'; '.join(parts)}."
			if parts
			else "This chat has no Site Database Access or Bench Access."
		)
		return f"{have} For any other site or bench, call {REQUEST_TOOL}."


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
	return f"Error: this chat has no Bench Access to {target[0]} {target[1]}. Call {REQUEST_TOOL} to ask the user."


def grants_of(conversation: str) -> list:
	return frappe.get_all(
		"Troubleshoot Access Grant",
		{"parent": conversation, "parenttype": "Troubleshoot Conversation"},
		["resource_type", "resource", "database", "bench"],
	)


def clean_rows(rows) -> list[dict]:
	"""Rows the team may grant: its own sites and bench groups, with only the access each can have."""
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
		database = int(bool(row.get("database")) and resource_type == "Site")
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
		wants_database = row["database"] and not access.database(row["resource"])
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
	allowed = {(row["resource_type"], row["resource"]): row for row in clean_rows(granted)}
	for row in allowed.values():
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
