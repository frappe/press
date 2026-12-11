# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Fetches that Troubleshoot's tools leave to the user's browser, so GitHub counts them against the user, not Press.

A tool asks for a URL with `fetched`. Until the browser has sent what it got, that raises `NeedsBrowser`:
the answer pauses, the browser fetches the URL, `store` keeps the result for the chat, and the tool runs again.
If the chat page has left, such as a closed tab, Press fetches the URL itself after a while: see server_fetch.
"""

import hashlib

import frappe
from frappe.utils import cint

CACHE_SECONDS = 60 * 60
# Long enough for the paused call to read the failure; a later call asks the browser again
FAILURE_SECONDS = 2 * 60
MAX_FILE_CHARS = 2_000_000
MAX_TREE_ROWS = 200_000
MAX_ERROR_CHARS = 300


class NeedsBrowser(Exception):
	"""A tool can't finish until the user's browser fetches one or more URLs."""

	def __init__(self, urls: list[str], kind: str):
		super().__init__(f"The user's browser must fetch {', '.join(urls)}")
		self.fetches = [{"url": url, "kind": kind} for url in urls]


def fetched(url: str, kind: str) -> dict:
	"""What the user's browser got from the URL in this chat: a status and a body."""
	return fetched_all([url], kind)[url]


def fetched_all(urls: list[str], kind: str) -> dict[str, dict]:
	"""What the user's browser got from each URL. The ones it hasn't fetched yet are asked for in one pause."""
	conversation = frappe.flags.troubleshoot_conversation
	if not conversation:
		frappe.throw(
			"This tool works only in Troubleshoot's chat, which reads GitHub through the user's browser. Ask there."
		)
	results = {url: frappe.cache.get_value(cache_key(conversation, url)) for url in urls}
	if missing := [url for url, result in results.items() if result is None]:
		raise NeedsBrowser(missing, kind)
	return results


def store(conversation: str, fetch: dict, result):
	"""Keep what the browser sent for one fetch, for the tool that asked for it."""
	result = cleaned(fetch["kind"], result)
	frappe.cache.set_value(cache_key(conversation, fetch["url"]), result, expires_in_sec=kept_for(result))


def kept_for(result: dict) -> int:
	"""Seconds to keep a result. GitHub's answer holds for the chat; a network error or a limit may pass."""
	return CACHE_SECONDS if result["status"] in (200, 404) else FAILURE_SECONDS


def cleaned(kind: str, result) -> dict:
	"""The browser's result in a shape the tools can trust. It comes from the user, so any other shape fails."""
	if not isinstance(result, dict) or not isinstance(result.get("status"), int):
		return failure("The user's browser sent nothing for it")
	status, body = result["status"], result.get("body")
	if status != 200:
		return {
			"status": status,
			"body": str(body or "")[:MAX_ERROR_CHARS],
			"reset": cint(result.get("reset")),
		}
	if kind == "file" and isinstance(body, str) and len(body) <= MAX_FILE_CHARS:
		return {"status": 200, "body": body}
	if kind == "tree" and (tree := cleaned_tree(body)):
		return {"status": 200, "body": tree}
	return failure("The user's browser sent a reply in the wrong shape")


def cleaned_tree(body) -> dict | None:
	"""A tree as [path, type, size] rows, or None when the body isn't one."""
	rows = body.get("rows") if isinstance(body, dict) else None
	if not isinstance(rows, list) or len(rows) > MAX_TREE_ROWS:
		return None
	if not all(is_tree_row(row) for row in rows):
		return None
	return {"truncated": bool(body.get("truncated")), "rows": [list(row) for row in rows]}


def is_tree_row(row) -> bool:
	return (
		isinstance(row, list)
		and len(row) == 3
		and isinstance(row[0], str)
		and isinstance(row[1], str)
		and isinstance(row[2], int)
	)


def failure(reason: str) -> dict:
	return {"status": 0, "body": reason}


def cache_key(conversation: str, url: str) -> str:
	return f"troubleshoot:browser_fetch:{conversation}:{hashlib.sha256(url.encode()).hexdigest()}"
