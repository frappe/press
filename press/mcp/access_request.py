# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Ask the user for access to a site or bench group the chat can't read yet: the answer waits for them."""

import frappe

from press.mcp import READ_ONLY, troubleshoot_mcp
from press.press.doctype.troubleshoot_conversation import access


@troubleshoot_mcp.tool(annotations=READ_ONLY)
def request_access(resources: list[dict]) -> dict:
	"""Ask the user for Site Database Access or Bench Access to sites or bench groups this chat can't read yet.

	Call it only when the answer needs a site or bench the chat has no access to, after you used the access it
	has. Ask once per answer, for everything you need, and never again for what the user declined. The answer
	pauses until the user decides, and the result says what they allowed.
	Site Database Access is for sites only: read-only SQL queries on the site's database. Bench Access for a
	site covers its logs and running queries, and its bench's code, disk usage, logs and processes; for a
	bench group, the same for each of its benches and their sites.

	Args:
		resources: One item per site or bench group, such as {"resource_type": "Site", "resource": "a.frappe.cloud",
			"database": true, "bench": false, "reason": "to read the failed rows in its Error Log"}. resource_type is
			"Site" or "Release Group" (a bench group); reason is one short sentence the user reads.
	"""
	name = frappe.flags.get("troubleshoot_conversation")
	if not name:
		frappe.throw("Access is asked for only in a Troubleshoot conversation. Use it from the chat.")
	access.request(name, resources)
	return {"note": "This chat already has that access. Go on with the tools."}
