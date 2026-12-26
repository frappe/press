# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Search the Troubleshoot knowledge base: support know-how by Frappe product, one page per issue, built from support tickets.

It is a public GitHub repository, read through the user's browser like the other GitHub tools.
The search runs on index.json, which lists every issue with its tags. Only the best matches are fetched.
"""

import json
import math
import re
from collections import Counter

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
FRONT_MATTER = re.compile(r"\A---\n.*?\n---\n", re.S)
WORD = re.compile(r"[a-z0-9]{3,}")
SUFFIXES = ("ing", "ed", "es", "s", "e")
RULES = (
	"Ask the user for the facts in Ask the user first before you suggest a fix. Hand off to a person for "
	"anything in Hand off to a person. Fixes marked Suggested are not confirmed: say so when you give them. "
	"Ticket numbers are references only; don't quote them to the user. Fixes are hints: check their details in "
	"the code the site runs before you give them. last_seen is when a ticket last reported the issue: an issue "
	"not seen for a long time may have been fixed since, so check the site's versions and code first."
)


@troubleshoot_mcp.tool(annotations=READ_ONLY)
def search_troubleshoot_kb(query: str, product: str = "") -> dict:
	"""Search Frappe support's knowledge base of single issues: each one a problem, a how-to, a functional query,
	a known bug or a limit, with its symptoms, likely cause, fix or steps, what to ask the user first, and when to
	hand off to a person. Issues are tagged; the search matches the query against their titles and tags.

	Returns the best matching issues, whole, with how many tickets reported each and when they were first and
	last seen, from the ticket dates on each issue's page. Equal matches put the most recently seen first. Read a
	product's list of issues with read_troubleshoot_kb, and any issue in full with read_troubleshoot_issue.
	Products include frappe-cloud, erpnext, frappe-framework and hrms.

	The fixes are hints, not answers. Check their details against the code the site runs, with read_github_code
	or read_bench_code, before you give them. Do so especially for an issue whose last_seen is old: it may have
	been fixed since.

	Args:
		query: Words of the problem, such as "site update stuck metadata lock" or "restore backup fails".
		product: A product's slug, such as frappe-cloud, to search only its issues. Empty to search all.
	"""
	query = clean_query(query)
	knowledge_base = KnowledgeBase()
	if product:
		knowledge_base.check([product])
	ranker = Ranker(knowledge_base.issues)
	scored = [
		(ranker.score(issue, query), issue)
		for issue in knowledge_base.issues
		if not product or issue["product"] == product
	]
	ranked = sorted(scored, key=lambda pair: (pair[0], last_seen(pair[1])), reverse=True)
	found = [issue for points, issue in ranked if points > 0]
	best = found[:MAX_SECTIONS]
	texts = knowledge_base.issue_texts(best)
	sections = [section(issue, texts[issue["path"]]) for issue in best]
	return redact({"query": query, "rules": RULES, "total": len(found), "sections": sections})


@troubleshoot_mcp.tool(annotations=READ_ONLY)
def read_troubleshoot_kb(product: str, start_line: int = 1, end_line: int = 0) -> dict:
	"""Read a product's page in Frappe support's knowledge base: its scope and the list of its issues, with line
	numbers, 120 lines at a time.

	Args:
		product: The product's slug, such as frappe-cloud or erpnext. A wrong slug returns the list of slugs.
		start_line: The first line to return.
		end_line: The last line to return, or 0 for 120 lines from start_line.
	"""
	text = KnowledgeBase().pages([product])[product]
	start = max(start_line or 1, 1)
	result = numbered_lines(text, start, end_line or start + READ_LINES - 1)
	return redact({"product": product, "rules": RULES, **result})


@troubleshoot_mcp.tool(annotations=READ_ONLY)
def read_troubleshoot_issue(product: str, issue: str) -> dict:
	"""Read one issue in full in Frappe support's knowledge base, with line numbers, 120 lines at a time.

	Its fix is a hint. Check it against the code the site runs, especially when last_seen is old.

	Args:
		product: The issue's product slug, such as frappe-cloud.
		issue: The issue's id, as search_troubleshoot_kb returned it.
	"""
	knowledge_base = KnowledgeBase()
	found = knowledge_base.issue(product, issue)
	text = knowledge_base.issue_texts([found])[found["path"]]
	result = numbered_lines(text, 1, READ_LINES)
	return redact({"product": product, "issue": issue, "rules": RULES, **seen(found), **result})


class KnowledgeBase:
	"""The knowledge base's index, its product pages and its issue pages, read from GitHub through the user's browser."""

	def __init__(self):
		index = json.loads(fetch_files(["index.json"])["index.json"])
		self.products = {product["slug"]: product for product in index["products"]}
		self.issues = index["issues"]

	def check(self, slugs: list[str]):
		if unknown := [slug for slug in slugs if slug not in self.products]:
			frappe.throw(
				f"No product {unknown[0]} in the knowledge base. Products: {', '.join(self.products)}"
			)

	def pages(self, slugs: list[str]) -> dict[str, str]:
		"""Each product's page as Markdown, without its front matter."""
		self.check(slugs)
		paths = [self.products[slug]["path"] for slug in slugs]
		files = fetch_files(paths)
		return {
			slug: FRONT_MATTER.sub("", files[path], count=1) for slug, path in zip(slugs, paths, strict=True)
		}

	def issue(self, product: str, issue_id: str) -> dict:
		self.check([product])
		matches = [found for found in self.issues if found["product"] == product and found["id"] == issue_id]
		if not matches:
			frappe.throw(
				f"No issue {issue_id} in {product}. Read the product's page with read_troubleshoot_kb."
			)
		return matches[0]

	def issue_texts(self, issues: list[dict]) -> dict[str, str]:
		"""Each issue's Markdown without its front matter, keyed by path."""
		files = fetch_files([found["path"] for found in issues])
		return {path: FRONT_MATTER.sub("", text, count=1) for path, text in files.items()}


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


def section(issue: dict, text: str) -> dict:
	"""One issue as a search result. Its heading is its title, and its text starts on line 1 of its file."""
	return {
		"product": issue["product"],
		"issue": issue["id"],
		"heading": issue["title"],
		"kind": issue["kind"],
		"tags": issue["tags"],
		"fix": issue["fix"],
		**seen(issue),
		"start_line": 1,
		"text": shortened(text.strip()),
	}


def seen(issue: dict) -> dict:
	"""How many tickets reported the issue, and when the first and last were opened. Older indexes have no dates."""
	dates = sorted((issue.get("ticket_dates") or {}).values())
	return {
		"ticket_count": len(issue.get("tickets") or []),
		"first_seen": dates[0] if dates else None,
		"last_seen": dates[-1] if dates else None,
	}


def last_seen(issue: dict) -> str:
	return max((issue.get("ticket_dates") or {}).values(), default="")


class Ranker:
	"""Scores issues against a query. A word matches when its stem is in a tag or the title.

	A tag match counts three times a title match. Each word counts more the fewer issues have it, so a rare
	word such as "domain" outweighs a common one such as "site".
	"""

	def __init__(self, issues: list[dict]):
		self.total = len(issues)
		self.docs = [(tag_stems(issue), title_stems(issue)) for issue in issues]
		self.df: Counter[str] = Counter()
		for tags, title in self.docs:
			self.df.update(tags | title)

	def weight(self, word: str) -> float:
		if not (count := self.df.get(word)):
			return 0.0
		return math.log((self.total + 1) / (count + 1)) + 0.5

	def score(self, issue: dict, query: str) -> float:
		tags, title = tag_stems(issue), title_stems(issue)
		return sum(self.weight(word) * (3 * (word in tags) + 2 * (word in title)) for word in words_of(query))


def tag_stems(issue: dict) -> set[str]:
	return {stem(part) for tag in issue["tags"] for part in tag.lower().split("-") if len(part) >= 3}


def title_stems(issue: dict) -> set[str]:
	return words_of(issue["title"])


def words_of(text: str) -> set[str]:
	return {stem(word) for word in WORD.findall(text.lower())}


def stem(word: str) -> str:
	"""Drops a common ending, so "restored", "restores" and "restore" all become "restor"."""
	for suffix in SUFFIXES:
		if word.endswith(suffix) and len(word) - len(suffix) >= 4:
			return word[: -len(suffix)]
	return word


def shortened(text: str) -> str:
	if len(text) <= MAX_SECTION_CHARS:
		return text
	return text[:MAX_SECTION_CHARS] + " [cut: read the rest with read_troubleshoot_issue]"


def clean_query(query: str) -> str:
	query = (query or "").strip()
	if not WORD.search(query.lower()) or len(query) > MAX_QUERY_CHARS:
		frappe.throw(f"Send 1 to {MAX_QUERY_CHARS} characters with at least one word of 3 letters or more")
	return query
