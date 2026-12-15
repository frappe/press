# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""What takes up a bench's disk space, cut from the Agent's storage breakdown of its server."""

import frappe
from frappe.utils.caching import redis_cache

from press.mcp import READ_ONLY, dashboard_mcp
from press.mcp.bench_code import check_bench
from press.mcp.guardrails.redaction import redact
from press.press.doctype.server.server import Server

NOT_LISTED = (
	"The server's breakdown lists only its 5 largest benches, and this bench isn't one of them. "
	'On a server the team owns, server_analytics with query "space" gives the disk\'s use over time.'
)


@dashboard_mcp.tool(annotations=READ_ONLY)
def get_bench_storage_breakdown(bench: str) -> dict:
	"""What takes up a bench's disk space: its largest folders and files, 5 deep, largest first.

	Its limits: the server's Agent scans every bench on the server and keeps only the 5 largest entries
	at each folder level. So a small bench on a shared server may not be listed (the result then says so),
	and the entries shown in a folder can add up to less than the folder's size. node_modules, env and
	assets are left out of the scan. The scan is heavy, so a result can be up to 10 minutes old.
	For the disk's use over time on a server the team owns, use server_analytics with query "space".

	Args:
		bench: A Bench name, such as the bench a site runs on (its `bench` field).
	"""
	doc = frappe.get_doc("Bench", bench)
	check_bench(doc)
	node = bench_node(server_breakdown(doc.server), doc.name)
	if not node:
		return {"bench": doc.name, "listed": False, "note": NOT_LISTED}
	return redact({"bench": doc.name, "listed": True, "usage": node})


@redis_cache(ttl=10 * 60)
def server_breakdown(server: str) -> dict:
	return Server("Server", server).get_storage_usage()


def bench_node(breakdown: dict, bench: str) -> dict | None:
	"""Only this bench's branch: the rest of the tree is other benches, which may be other teams'."""
	benches = (breakdown or {}).get("benches") or {}
	return next((child for child in benches.get("children") or [] if child.get("name") == bench), None)
