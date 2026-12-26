# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json

import frappe
from frappe.tests.utils import FrappeTestCase

from press.mcp import browser_fetch
from press.mcp.browser_fetch import NeedsBrowser
from press.mcp.github_code import RAW
from press.mcp.troubleshoot_kb import (
	REPOSITORY,
	Ranker,
	read_troubleshoot_issue,
	read_troubleshoot_kb,
	search_troubleshoot_kb,
	seen,
)

ISSUES = [
	{
		"id": "site-update-metadata-lock",
		"product": "frappe-cloud",
		"title": "Site update waits for a metadata lock",
		"kind": "problem",
		"tags": ["metadata-lock", "site-update", "migrate"],
		"tickets": ["71160", "68002"],
		"ticket_dates": {"71160": "2026-11-02", "68002": "2026-06-14"},
		"fix": "suggested",
		"path": "frappe-cloud/issues/site-update-metadata-lock.md",
	},
	{
		"id": "custom-domain-cname",
		"product": "frappe-cloud",
		"title": "Custom domain does not resolve",
		"kind": "how-to",
		"tags": ["custom-domain", "cname", "dns"],
		"tickets": ["56586"],
		"ticket_dates": {"56586": "2025-03-09"},
		"fix": "none",
		"path": "frappe-cloud/issues/custom-domain-cname.md",
	},
	{
		"id": "stock-ledger-negative",
		"product": "erpnext",
		"title": "Stock ledger goes negative after a stock entry",
		"kind": "problem",
		"tags": ["stock-ledger", "valuation", "repost"],
		"tickets": ["70001"],
		"fix": "verified",
		"path": "erpnext/issues/stock-ledger-negative.md",
	},
]
PAGES = {
	"frappe-cloud/issues/site-update-metadata-lock.md": """---
title: "Site update waits for a metadata lock"
---

# Site update waits for a metadata lock

## Symptoms

The update waits for a metadata lock.
""",
	"frappe-cloud/issues/custom-domain-cname.md": """# Custom domain does not resolve

## Fix or steps

Point the domain's CNAME at the site.
""",
	"erpnext/issues/stock-ledger-negative.md": """# Stock ledger goes negative after a stock entry

## Fix or steps

Repost the item valuation.
""",
}
INDEX = {
	"products": [
		{"slug": "frappe-cloud", "name": "Frappe Cloud", "path": "frappe-cloud/README.md"},
		{"slug": "erpnext", "name": "ERPNext", "path": "erpnext/README.md"},
	],
	"issues": ISSUES,
}
CLOUD_README = """---
title: "Frappe Cloud"
---

# Frappe Cloud

## Issues

- [Site update waits for a metadata lock](issues/site-update-metadata-lock.md)
"""
ERPNEXT_README = """# ERPNext

## Issues

- [Stock ledger goes negative after a stock entry](issues/stock-ledger-negative.md)
"""


def kb_url(path: str) -> str:
	return f"{RAW}/{REPOSITORY}/HEAD/{path}"


class TestTroubleshootKb(FrappeTestCase):
	def setUp(self):
		super().setUp()
		# A new chat for each test, so no test sees another's fetches
		frappe.flags.troubleshoot_conversation = f"test-{frappe.generate_hash(length=10)}"

	def tearDown(self):
		frappe.flags.troubleshoot_conversation = None
		frappe.db.rollback()

	def browser_sent(self, path: str, body: str, status: int = 200):
		url = kb_url(path)
		result = {"url": url, "status": status, "body": body}
		browser_fetch.store(frappe.flags.troubleshoot_conversation, {"url": url, "kind": "file"}, result)

	def send_index(self):
		self.browser_sent("index.json", json.dumps(INDEX))

	def send_whole_kb(self):
		self.send_index()
		self.browser_sent("frappe-cloud/README.md", CLOUD_README)
		self.browser_sent("erpnext/README.md", ERPNEXT_README)
		for path, body in PAGES.items():
			self.browser_sent(path, body)

	def test_the_first_search_pauses_for_the_browser_to_fetch_the_index(self):
		with self.assertRaises(NeedsBrowser) as paused:
			search_troubleshoot_kb("update lock")
		self.assertEqual(paused.exception.fetches, [{"url": kb_url("index.json"), "kind": "file"}])

	def test_the_matching_issues_are_fetched_together_in_one_pause(self):
		self.send_index()
		with self.assertRaises(NeedsBrowser) as paused:
			search_troubleshoot_kb("metadata lock")
		self.assertEqual(
			[fetch["url"] for fetch in paused.exception.fetches],
			[kb_url("frappe-cloud/issues/site-update-metadata-lock.md")],
		)

	def test_search_in_one_product_only_considers_its_issues(self):
		self.send_index()
		with self.assertRaises(NeedsBrowser) as paused:
			search_troubleshoot_kb("stock ledger", product="erpnext")
		self.assertEqual(
			[fetch["url"] for fetch in paused.exception.fetches],
			[kb_url("erpnext/issues/stock-ledger-negative.md")],
		)

	def test_search_returns_the_best_matching_issue_first_with_its_tags_and_the_rules(self):
		self.send_whole_kb()
		result = search_troubleshoot_kb("site update metadata lock")
		first = result["sections"][0]
		self.assertEqual((first["product"], first["issue"]), ("frappe-cloud", "site-update-metadata-lock"))
		self.assertEqual(first["heading"], "Site update waits for a metadata lock")
		self.assertIn("metadata-lock", first["tags"])
		self.assertIn("The update waits for a metadata lock.", first["text"])
		self.assertEqual(first["start_line"], 1)
		self.assertEqual(
			(first["ticket_count"], first["first_seen"], first["last_seen"]), (2, "2026-06-14", "2026-11-02")
		)
		self.assertNotIn("tickets", first)
		self.assertIn("Fixes marked Suggested are not confirmed", result["rules"])
		self.assertIn("Fixes are hints", result["rules"])

	def test_a_tag_match_counts_more_than_a_title_match(self):
		tagged = {
			"title": "Something else",
			"tags": ["restore"],
			"product": "p",
			"id": "a",
			"kind": "problem",
			"fix": "none",
			"path": "a",
		}
		titled = {
			"title": "Restore fails",
			"tags": ["other"],
			"product": "p",
			"id": "b",
			"kind": "problem",
			"fix": "none",
			"path": "b",
		}
		ranker = Ranker([tagged, titled])
		self.assertGreater(ranker.score(tagged, "restore"), ranker.score(titled, "restore"))

	def test_different_forms_of_a_word_match_each_other(self):
		issue = {
			"title": "x",
			"tags": ["restored", "backups"],
			"product": "p",
			"id": "a",
			"kind": "problem",
			"fix": "none",
			"path": "a",
		}
		ranker = Ranker([issue])
		self.assertGreater(ranker.score(issue, "restore"), 0)
		self.assertGreater(ranker.score(issue, "backup"), 0)

	def test_a_rare_word_counts_more_than_a_common_one(self):
		issues = [
			{
				"title": "Custom domain",
				"tags": ["custom-domain"],
				"product": "p",
				"id": str(n),
				"kind": "problem",
				"fix": "none",
				"path": str(n),
			}
			for n in range(3)
		]
		issues += [
			{
				"title": "Site option",
				"tags": ["site"],
				"product": "p",
				"id": f"s{n}",
				"kind": "problem",
				"fix": "none",
				"path": f"s{n}",
			}
			for n in range(20)
		]
		ranker = Ranker(issues)
		self.assertGreater(ranker.weight("domain"), ranker.weight("site"))

	def test_equal_matches_put_the_most_recently_seen_issue_first(self):
		old = {
			**ISSUES[1],
			"id": "old",
			"path": "frappe-cloud/issues/old.md",
			"ticket_dates": {"1": "2024-01-05"},
		}
		new = {
			**ISSUES[1],
			"id": "new",
			"path": "frappe-cloud/issues/new.md",
			"ticket_dates": {"2": "2026-12-01"},
		}
		self.browser_sent("index.json", json.dumps({**INDEX, "issues": [old, new]}))
		with self.assertRaises(NeedsBrowser) as paused:
			search_troubleshoot_kb("custom domain")
		self.assertEqual(paused.exception.fetches[0]["url"], kb_url(new["path"]))

	def test_an_index_without_ticket_dates_still_works(self):
		issue = {key: value for key, value in ISSUES[2].items() if key != "ticket_dates"}
		self.assertEqual(seen(issue), {"ticket_count": 1, "first_seen": None, "last_seen": None})

	def test_search_with_no_match_returns_no_sections(self):
		self.send_whole_kb()
		self.assertEqual(search_troubleshoot_kb("kubernetes")["sections"], [])

	def test_an_unknown_product_is_refused_with_the_list_of_products(self):
		self.send_index()
		with self.assertRaisesRegex(
			frappe.ValidationError, "No product hr in the knowledge base. Products: frappe-cloud, erpnext"
		):
			search_troubleshoot_kb("salary", product="hr")

	def test_a_query_without_a_word_of_three_letters_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "at least one word of 3 letters"):
			search_troubleshoot_kb("a b")

	def test_read_returns_the_product_page_without_front_matter_with_numbered_lines(self):
		self.send_whole_kb()
		result = read_troubleshoot_kb("frappe-cloud", start_line=1, end_line=3)
		self.assertEqual(result["lines"], "1\t\n2\t# Frappe Cloud\n3\t")
		self.assertEqual(result["product"], "frappe-cloud")

	def test_read_issue_returns_the_whole_issue_with_numbered_lines(self):
		self.send_whole_kb()
		result = read_troubleshoot_issue("erpnext", "stock-ledger-negative")
		self.assertIn("1\t# Stock ledger goes negative after a stock entry", result["lines"])
		self.assertIn("Repost the item valuation.", result["lines"])
		self.assertEqual(result["issue"], "stock-ledger-negative")
		self.assertEqual(result["ticket_count"], 1)

	def test_read_issue_refuses_an_issue_that_is_not_in_the_index(self):
		self.send_index()
		with self.assertRaisesRegex(frappe.ValidationError, "No issue missing in erpnext"):
			read_troubleshoot_issue("erpnext", "missing")

	def test_a_knowledge_base_that_isnt_public_is_refused_on_githubs_404(self):
		self.browser_sent("index.json", "Not Found", status=404)
		with self.assertRaisesRegex(frappe.ValidationError, f"{REPOSITORY} isn't public, or has moved"):
			read_troubleshoot_kb("frappe-cloud")

	def test_a_long_issue_is_cut_with_a_pointer_to_the_read_tool(self):
		self.send_index()
		self.browser_sent(
			"frappe-cloud/issues/site-update-metadata-lock.md",
			"# Site update waits for a metadata lock\n\n" + "lock " * 1_000,
		)
		text = search_troubleshoot_kb("metadata lock")["sections"][0]["text"]
		self.assertTrue(text.endswith("[cut: read the rest with read_troubleshoot_issue]"))
