# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json

import frappe
from frappe.tests.utils import FrappeTestCase

from press.mcp import browser_fetch
from press.mcp.browser_fetch import NeedsBrowser
from press.mcp.github_code import RAW
from press.mcp.troubleshoot_kb import REPOSITORY, read_troubleshoot_kb, search_troubleshoot_kb

INDEX = {
	"products": [
		{"slug": "frappe-cloud", "path": "frappe-cloud/README.md"},
		{"slug": "erpnext", "path": "erpnext/README.md"},
	]
}
CLOUD = """---
title: "Frappe Cloud"
---

# Frappe Cloud

## Common problems

### Site update fails or hangs

Symptoms: the update waits for a metadata lock.

### Custom domain or SSL

Fix: point the domain's CNAME at the site.

## Ask the user first

- The site's name.
"""
ERPNEXT = """# ERPNext

## Common problems

### Stock ledger out of balance

Fix: repost the item valuation.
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

	def send_whole_kb(self):
		self.browser_sent("index.json", json.dumps(INDEX))
		self.browser_sent("frappe-cloud/README.md", CLOUD)
		self.browser_sent("erpnext/README.md", ERPNEXT)

	def test_the_first_search_pauses_for_the_browser_to_fetch_the_index(self):
		with self.assertRaises(NeedsBrowser) as paused:
			search_troubleshoot_kb("update lock")
		self.assertEqual(paused.exception.fetches, [{"url": kb_url("index.json"), "kind": "file"}])

	def test_a_search_of_all_products_asks_for_every_page_in_one_pause(self):
		self.browser_sent("index.json", json.dumps(INDEX))
		with self.assertRaises(NeedsBrowser) as paused:
			search_troubleshoot_kb("update lock")
		self.assertEqual(
			[fetch["url"] for fetch in paused.exception.fetches],
			[kb_url("frappe-cloud/README.md"), kb_url("erpnext/README.md")],
		)

	def test_a_search_in_one_product_asks_only_for_its_page(self):
		self.browser_sent("index.json", json.dumps(INDEX))
		with self.assertRaises(NeedsBrowser) as paused:
			search_troubleshoot_kb("update lock", product="erpnext")
		self.assertEqual([fetch["url"] for fetch in paused.exception.fetches], [kb_url("erpnext/README.md")])

	def test_search_returns_the_best_matching_sections_first_with_their_line_and_the_rules(self):
		self.send_whole_kb()
		result = search_troubleshoot_kb("site update lock")
		first = result["sections"][0]
		self.assertEqual((first["product"], first["heading"]), ("frappe-cloud", "Site update fails or hangs"))
		self.assertIn("metadata lock", first["text"])
		# Line numbers count from the page without its front matter, as read_troubleshoot_kb shows it
		self.assertEqual(first["start_line"], 6)
		self.assertIn("Fixes marked Suggested are not confirmed", result["rules"])
		self.assertNotIn(
			"Stock ledger out of balance", [section["heading"] for section in result["sections"]]
		)

	def test_search_with_no_match_returns_no_sections(self):
		self.send_whole_kb()
		self.assertEqual(search_troubleshoot_kb("kubernetes")["sections"], [])

	def test_an_unknown_product_is_refused_with_the_list_of_products(self):
		self.browser_sent("index.json", json.dumps(INDEX))
		with self.assertRaisesRegex(
			frappe.ValidationError, "No product hr in the knowledge base. Products: frappe-cloud, erpnext"
		):
			search_troubleshoot_kb("salary", product="hr")

	def test_a_query_without_a_word_of_three_letters_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "at least one word of 3 letters"):
			search_troubleshoot_kb("a b")

	def test_read_returns_the_page_without_front_matter_with_numbered_lines(self):
		self.send_whole_kb()
		result = read_troubleshoot_kb("frappe-cloud", start_line=1, end_line=3)
		self.assertEqual(result["lines"], "1\t\n2\t# Frappe Cloud\n3\t")
		self.assertEqual(result["product"], "frappe-cloud")

	def test_a_knowledge_base_that_isnt_public_is_refused_on_githubs_404(self):
		self.browser_sent("index.json", "Not Found", status=404)
		with self.assertRaisesRegex(frappe.ValidationError, f"{REPOSITORY} isn't public, or has moved"):
			read_troubleshoot_kb("frappe-cloud")

	def test_a_long_section_is_cut_with_a_pointer_to_the_read_tool(self):
		self.browser_sent("index.json", json.dumps(INDEX))
		self.browser_sent("frappe-cloud/README.md", "### Site update fails\n" + "lock " * 1_000)
		self.browser_sent("erpnext/README.md", ERPNEXT)
		text = search_troubleshoot_kb("lock")["sections"][0]["text"]
		self.assertTrue(text.endswith("[cut: read the rest with read_troubleshoot_kb]"))
