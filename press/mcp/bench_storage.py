# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""What takes up a bench's disk space, cut from the Agent's storage breakdown of its server."""

import frappe

from press.access import ownership
from press.guards import role_guard
from press.mcp import READ_ONLY, dashboard_mcp
from press.mcp.bench_code import check_bench
from press.mcp.guardrails.redaction import redact
from press.press.doctype.server.server import Server

CACHE_SECONDS = 10 * 60
# A scan walks the whole server's disk, so a server is scanned at most once in this window, whoever asks
SCAN_EVERY_SECONDS = 2 * 60
NOT_LISTED = (
	"The server's breakdown lists only its 5 largest benches, and this bench isn't one of them. "
	'Use server_analytics with query "space" for the disk\'s use over time.'
)
SCAN_FAILED = (
	"The server's storage scan failed or timed out, so there is no breakdown now. "
	'Use server_analytics with query "space" for the disk\'s use over time.'
)
SHARED_SERVER = (
	"Bench {bench} runs on a shared Frappe Cloud server, and its disk scan covers other teams' benches. "
	"The storage breakdown works only on your team's own servers. Use site_current_plan for a site's "
	"database and file sizes."
)


@dashboard_mcp.tool(annotations=READ_ONLY)
def get_bench_storage_breakdown(bench: str, fresh: bool = False) -> dict:
	"""What takes up a bench's disk space on a server the team owns: its largest folders and files, 5 deep.

	Its limits: the server's Agent scans every bench on the server and keeps only the 5 largest entries at
	each folder level. So a small bench may not be listed, and the entries shown in a folder can add up to
	less than the folder's size; the result says when the bench isn't listed or the scan failed.
	node_modules, env and assets are left out of the scan. The scan is heavy, so a result can be up to 10
	minutes old; pass fresh only when the user just freed space. A server is scanned at most once in 2
	minutes. Benches on shared servers are refused. For the disk's use over time, use server_analytics
	with query "space".

	Args:
		bench: A Bench name, such as the bench a site runs on (its `bench` field).
		fresh: True to scan the server again rather than use a result up to 10 minutes old.
	"""
	doc = frappe.get_doc("Bench", bench)
	check_bench(doc)
	check_own_server(doc)
	breakdown = server_breakdown(doc.server, fresh)
	if not scanned(breakdown):
		return {"bench": doc.name, "listed": False, "note": SCAN_FAILED}
	node = bench_node(breakdown, doc.name)
	if not node:
		return {"bench": doc.name, "listed": False, "note": NOT_LISTED}
	return redact({"bench": doc.name, "listed": True, "usage": node})


def check_own_server(doc):
	"""A shared server's scan is of every team's benches: only a server the team owns is scanned."""
	if not (ownership.has_document_access("Server", doc.server) and role_guard.permits("Server", doc.server)):
		frappe.throw(SHARED_SERVER.format(bench=doc.name), frappe.PermissionError)


def server_breakdown(server: str, fresh: bool = False) -> dict:
	"""The server's last good breakdown, or a new scan when it has none or `fresh`, unless one just ran."""
	cached = frappe.cache.get_value(cache_key(server))
	if (cached and not fresh) or not start_scan(server):
		return cached or {}
	breakdown = Server("Server", server).get_storage_usage()
	if scanned(breakdown):
		frappe.cache.set_value(cache_key(server), breakdown, expires_in_sec=CACHE_SECONDS)
	return breakdown


def start_scan(server: str) -> bool:
	"""Whether the server may be scanned now: at most once in SCAN_EVERY_SECONDS, for every caller."""
	key = f"troubleshoot-storage-scanned:{server}"
	if frappe.cache.get_value(key):
		return False
	frappe.cache.set_value(key, 1, expires_in_sec=SCAN_EVERY_SECONDS)
	return True


def scanned(breakdown) -> bool:
	"""Whether a scan finished: a failed or timed out one has an error and no benches."""
	return isinstance(breakdown, dict) and bool(breakdown.get("benches"))


def cache_key(server: str) -> str:
	return f"troubleshoot-storage-breakdown:{server}"


def bench_node(breakdown: dict, bench: str) -> dict | None:
	"""Only this bench's branch: the rest of the tree is other benches, which may be other teams'."""
	benches = (breakdown or {}).get("benches") or {}
	return next((child for child in benches.get("children") or [] if child.get("name") == bench), None)
