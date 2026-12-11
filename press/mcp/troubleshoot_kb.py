# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Search the Troubleshoot knowledge base: support know-how by Frappe product, built from support tickets.

It is a public GitHub repository, read through the user's browser like the other GitHub tools.
"""

import json
import re

import frappe

from press.mcp import READ_ONLY, troubleshoot_mcp
from press.mcp.browser_fetch import fetched_all
from press.mcp.github_code import RAW, github_body, numbered_lines
from press.mcp.guardrails.redaction import redact

REPOSITORY = "regdocs/troubleshoot-kb"
MAX_QUERY_CHARS = 200
MAX_SECTIONS = 5
MAX_SECTION_CHARS = 2_500
READ_LINES = 120
HEADING = re.compile(r"^(#{2,3}) (.+)$")
FRONT_MATTER = re.compile(r"\A---\n.*?\n---\n", re.S)
WORD = re.compile(r"[a-z0-9]{3,}")
RULES = (
	"Ask the user for the facts in Ask the user first before you suggest a fix. Hand off to a person for "
	"anything in Hand off to a person. Fixes marked Suggested are not confirmed: say so when you give them. "
	"Ticket numbers are references only; don't quote them to the user."
)


@troubleshoot_mcp.tool(annotations=READ_ONLY)
def search_troubleshoot_kb(query: str, product: str = "") -> dict:
	"""Search Frappe support's knowledge base: common problems, their causes and fixes, known bugs and limits,
	when to hand off to a person, and what to ask the user first, by product. It is built from support tickets.

	Returns the best matching sections, whole, with the line each starts on. Read more of a product's page
	with read_troubleshoot_kb. Products include frappe-cloud, erpnext, frappe-framework and hrms.

	Args:
		query: Words of the problem, such as "site update stuck metadata lock" or "backup restore fails".
		product: A product's slug, such as frappe-cloud, to search only its page. Empty to search all.
	"""
	query = clean_query(query)
	knowledge_base = KnowledgeBase()
	pages = knowledge_base.pages([product] if product else knowledge_base.slugs())
	scored = [
		(score(section, query), section)
		for slug, text in pages.items()
		for section in split_sections(slug, text)
	]
	found = [section for points, section in sorted(scored, key=lambda pair: -pair[0]) if points > 0]
	return redact({"query": query, "rules": RULES, "total": len(found), "sections": found[:MAX_SECTIONS]})


@troubleshoot_mcp.tool(annotations=READ_ONLY)
def read_troubleshoot_kb(product: str, start_line: int = 1, end_line: int = 0) -> dict:
	"""Read a product's page in Frappe support's knowledge base, with line numbers, 120 lines at a time.

	Args:
		product: The product's slug, such as frappe-cloud or erpnext. A wrong slug returns the list of slugs.
		start_line: The first line to return.
		end_line: The last line to return, or 0 for 120 lines from start_line.
	"""
	text = KnowledgeBase().pages([product])[product]
	start = max(start_line or 1, 1)
	result = numbered_lines(text, start, end_line or start + READ_LINES - 1)
	return redact({"product": product, "rules": RULES, **result})


class KnowledgeBase:
	"""The knowledge base's product pages, read from GitHub through the user's browser."""

	def __init__(self):
		index = json.loads(fetch_files(["index.json"])["index.json"])
		self.paths = {product["slug"]: product["path"] for product in index["products"]}

	def slugs(self) -> list[str]:
		return list(self.paths)

	def pages(self, slugs: list[str]) -> dict[str, str]:
		"""Each product's page as Markdown, without its front matter."""
		if unknown := [slug for slug in slugs if slug not in self.paths]:
			frappe.throw(f"No product {unknown[0]} in the knowledge base. Products: {', '.join(self.paths)}")
		files = fetch_files([self.paths[slug] for slug in slugs])
		return {slug: FRONT_MATTER.sub("", files[self.paths[slug]], count=1) for slug in slugs}


def fetch_files(paths: list[str]) -> dict[str, str]:
	"""Each file's text by its path. The files the browser hasn't fetched yet are asked for together."""
	urls = {path: f"{RAW}/{REPOSITORY}/HEAD/{path}" for path in paths}
	results = fetched_all(list(urls.values()), "file")
	for result in results.values():
		if result["status"] == 404:
			frappe.throw(
				f"The knowledge base at {REPOSITORY} isn't public, or has moved. Ask an administrator to check its access and URL."
			)
	return {path: github_body(results[url]) for path, url in urls.items()}


def split_sections(slug: str, text: str) -> list[dict]:
	"""A page cut at each ## and ### heading, each piece with the line it starts on."""
	sections: list[dict] = []
	current: dict | None = None
	for number, line in enumerate(text.splitlines(), 1):
		if match := HEADING.match(line):
			current = {"product": slug, "heading": match.group(2).strip(), "start_line": number, "text": ""}
			sections.append(current)
		elif current is not None:
			current["text"] = f"{current['text']}{line}\n"
	for section in sections:
		section["text"] = shortened(f"{section['text']}".strip())
	return sections


def score(section: dict, query: str) -> int:
	"""How many of the query's words the section has. A word in the heading counts three times."""
	heading, text = section["heading"].lower(), section["text"].lower()
	return sum(3 * (word in heading) + (word in text) for word in set(WORD.findall(query.lower())))


def shortened(text: str) -> str:
	if len(text) <= MAX_SECTION_CHARS:
		return text
	return text[:MAX_SECTION_CHARS] + " [cut: read the rest with read_troubleshoot_kb]"


def clean_query(query: str) -> str:
	query = (query or "").strip()
	if not WORD.search(query.lower()) or len(query) > MAX_QUERY_CHARS:
		frappe.throw(f"Send 1 to {MAX_QUERY_CHARS} characters with at least one word of 3 letters or more")
	return query
