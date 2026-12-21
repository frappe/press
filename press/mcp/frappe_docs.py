# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Search and read the public docs at docs.frappe.io: Frappe Cloud, Frappe Framework, ERPNext and more.

Press fetches them itself: docs.frappe.io doesn't let other sites' pages call it from the browser.
"""

import html
import re

import frappe
import requests

from press.mcp import READ_ONLY, dashboard_mcp
from press.mcp.github_code import numbered_lines

DOCS = "https://docs.frappe.io"
SEARCH = f"{DOCS}/api/method/wiki.frappe_wiki.doctype.wiki_document.search.search"
# The wiki space that holds the Frappe Cloud docs
CLOUD_SPACE = "0uh9cfn2fk"
TIMEOUT_SECONDS = 20
MAX_QUERY_CHARS = 200
MAX_RESULTS = 10
READ_LINES = 200
ROUTE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,300}$")
TAG = re.compile(r"<[^>]+>")


@dashboard_mcp.tool(annotations=READ_ONLY)
def search_frappe_docs(query: str, cloud_only: bool = False) -> dict:
	"""Search the official docs at docs.frappe.io: Frappe Cloud, Frappe Framework, ERPNext, HRMS and more.

	Returns up to 10 pages, best first, each with its title, URL, route and a short excerpt. Read a page
	with read_frappe_docs. Link the page's URL in your answer when it helps the user.
	A page must have every word of the query, so search with one to three key words, then try others.

	Args:
		query: One to three key words, such as "restore backup" or "custom domain".
		cloud_only: True to search only the Frappe Cloud docs.
	"""
	query = clean_query(query)
	params = {"query": query, **({"space": CLOUD_SPACE} if cloud_only else {})}
	found = get(SEARCH, params).json()["message"]
	pages = [page(result) for result in found["results"][:MAX_RESULTS]]
	return {"query": query, "total": found["total"], "pages": pages}


@dashboard_mcp.tool(annotations=READ_ONLY)
def read_frappe_docs(route: str, start_line: int = 1, end_line: int = 0) -> dict:
	"""Read a page of docs.frappe.io as Markdown, with line numbers, 200 lines at a time.

	Args:
		route: The page's route from search_frappe_docs, such as cloud/sites/backups, or its full URL.
		start_line: The first line to return.
		end_line: The last line to return, or 0 for 200 lines from start_line.
	"""
	route = clean_route(route)
	response = get(f"{DOCS}/{route}.md", {}, missing_ok=True)
	if response.status_code == 404:
		frappe.throw(f"docs.frappe.io has no page at {route}. Find its route with search_frappe_docs.")
	start = max(start_line or 1, 1)
	return {
		"url": f"{DOCS}/{route}",
		**numbered_lines(response.text, start, end_line or start + READ_LINES - 1),
	}


def page(result: dict) -> dict:
	return {
		"title": plain(result.get("title")),
		"url": f"{DOCS}/{result['route']}",
		"route": result["route"],
		"excerpt": plain(result.get("content")),
	}


def get(url: str, params: dict, missing_ok: bool = False) -> requests.Response:
	response = requests.get(url, params=params, timeout=TIMEOUT_SECONDS)
	if not (missing_ok and response.status_code == 404):
		response.raise_for_status()
	return response


def plain(text: str | None) -> str:
	"""The search's HTML, such as its <mark> around found words, as plain text."""
	return html.unescape(TAG.sub("", text or "")).strip()


def clean_query(query: str) -> str:
	query = (query or "").strip()
	if not query or len(query) > MAX_QUERY_CHARS:
		frappe.throw(f"Send a query of 1 to {MAX_QUERY_CHARS} characters")
	return query


def clean_route(route: str) -> str:
	route = (route or "").strip().split("#")[0].removeprefix(DOCS).strip("/").removesuffix(".md")
	if not ROUTE.match(route) or any(part in ("", ".", "..") for part in route.split("/")):
		frappe.throw(
			"The docs route is invalid. Search docs.frappe.io first, then pass the result's route or URL."
		)
	return route
