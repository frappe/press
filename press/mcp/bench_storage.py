# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""What takes up a bench's disk space, cut from the Agent's storage breakdown of its server."""

import frappe

from press.mcp import READ_ONLY, dashboard_mcp
from press.mcp.bench_code import check_bench
from press.mcp.guardrails.redaction import redact
from press.press.doctype.server.server import Server

CACHE_SECONDS = 10 * 60
# Each fresh scan walks the whole server's disk
MAX_FRESH_SCANS_PER_RUN = 1
NOT_LISTED = (
	"The server's breakdown lists only its 5 largest benches, and this bench isn't one of them. "
	'On a server the team owns, server_analytics with query "space" gives the disk\'s use over time.'
)


@dashboard_mcp.tool(annotations=READ_ONLY)
def get_bench_storage_breakdown(bench: str, fresh: bool = False) -> dict:
	"""What takes up a bench's disk space: its largest folders and files, 5 deep, largest first.

	Its limits: the server's Agent scans every bench on the server and keeps only the 5 largest entries
	at each folder level. So a small bench on a shared server may not be listed (the result then says so),
	and the entries shown in a folder can add up to less than the folder's size. node_modules, env and
	assets are left out of the scan. The scan is heavy, so a result can be up to 10 minutes old; pass
	fresh only when the user just freed space or needs the size now. One fresh scan per answer.
	For the disk's use over time on a server the team owns, use server_analytics with query "space".

	Args:
		bench: A Bench name, such as the bench a site runs on (its `bench` field).
		fresh: True to scan the server again rather than use a result up to 10 minutes old.
	"""
	doc = frappe.get_doc("Bench", bench)
	check_bench(doc)
	if fresh:
		check_fresh_scan_budget()
	node = bench_node(server_breakdown(doc.server, fresh), doc.name)
	if not node:
		return {"bench": doc.name, "listed": False, "note": NOT_LISTED}
	return redact({"bench": doc.name, "listed": True, "usage": node})


def server_breakdown(server: str, fresh: bool = False) -> dict:
	"""The server's breakdown, from a scan of the last 10 minutes unless `fresh`. A fresh one is kept too."""
	key = cache_key(server)
	if not fresh and (cached := frappe.cache.get_value(key)):
		return cached
	breakdown = Server("Server", server).get_storage_usage()
	frappe.cache.set_value(key, breakdown, expires_in_sec=CACHE_SECONDS)
	return breakdown


def cache_key(server: str) -> str:
	return f"troubleshoot-storage-breakdown:{server}"


def check_fresh_scan_budget():
	scans = (frappe.flags.fresh_storage_scans or 0) + 1
	if scans > MAX_FRESH_SCANS_PER_RUN:
		frappe.throw("The server was scanned fresh once for this answer. Call again without fresh.")
	frappe.flags.fresh_storage_scans = scans


def bench_node(breakdown: dict, bench: str) -> dict | None:
	"""Only this bench's branch: the rest of the tree is other benches, which may be other teams'."""
	benches = (breakdown or {}).get("benches") or {}
	return next((child for child in benches.get("children") or [] if child.get("name") == bench), None)
