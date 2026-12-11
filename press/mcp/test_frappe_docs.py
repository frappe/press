# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
import requests
from frappe.tests.utils import FrappeTestCase

from press.mcp.frappe_docs import CLOUD_SPACE, DOCS, SEARCH, read_frappe_docs, search_frappe_docs

GET = "press.mcp.frappe_docs.requests.get"
FOUND = {
	"message": {
		"total": 12,
		"results": [
			{
				"name": "abc",
				"title": "<mark>Restore</mark> &amp; Migrate Site",
				"route": "cloud/sites/migrate-an-existing-site",
				"content": "<mark>Restore</mark> an existing site by uploading backup files",
				"score": "3.5",
			}
		]
		* 12,
	}
}
PAGE = '---\ntitle: "Site Backups"\n---\n\n# Introduction\n\nOn Frappe Cloud, backups run daily.\n'


def reply(status: int = 200, json=None, text: str = "") -> Mock:
	response = Mock(status_code=status, text=text)
	response.json.return_value = json
	response.raise_for_status.side_effect = requests.HTTPError(f"{status}") if status >= 400 else None
	return response


class TestFrappeDocs(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_search_returns_ten_pages_as_plain_text_with_their_urls(self):
		with patch(GET, return_value=reply(json=FOUND)) as get:
			result = search_frappe_docs("restore backup")
		get.assert_called_once_with(SEARCH, params={"query": "restore backup"}, timeout=20)
		self.assertEqual(result["total"], 12)
		self.assertEqual(len(result["pages"]), 10)
		self.assertEqual(
			result["pages"][0],
			{
				"title": "Restore & Migrate Site",
				"url": f"{DOCS}/cloud/sites/migrate-an-existing-site",
				"route": "cloud/sites/migrate-an-existing-site",
				"excerpt": "Restore an existing site by uploading backup files",
			},
		)

	def test_cloud_only_searches_the_frappe_cloud_space(self):
		with patch(GET, return_value=reply(json=FOUND)) as get:
			search_frappe_docs("restore", cloud_only=True)
		self.assertEqual(get.call_args.kwargs["params"], {"query": "restore", "space": CLOUD_SPACE})

	def test_read_takes_a_full_url_with_an_anchor_and_returns_numbered_markdown(self):
		with patch(GET, return_value=reply(text=PAGE)) as get:
			result = read_frappe_docs(f"{DOCS}/cloud/sites/backups#schedule", start_line=5, end_line=7)
		self.assertEqual(get.call_args.args[0], f"{DOCS}/cloud/sites/backups.md")
		self.assertEqual(result["url"], f"{DOCS}/cloud/sites/backups")
		self.assertEqual(result["lines"], "5\t# Introduction\n6\t\n7\tOn Frappe Cloud, backups run daily.")

	def test_read_of_a_missing_page_points_to_the_search(self):
		with (
			patch(GET, return_value=reply(status=404)),
			self.assertRaisesRegex(frappe.ValidationError, "no page at cloud/nope. Find its route"),
		):
			read_frappe_docs("cloud/nope")

	def test_a_route_that_leaves_the_docs_is_refused_without_a_request(self):
		for route in ("../private", "cloud//sites", "https://example.com/cloud", ""):
			with patch(GET) as get, self.subTest(route=route):
				with self.assertRaisesRegex(frappe.ValidationError, "Send a docs.frappe.io route"):
					read_frappe_docs(route)
				get.assert_not_called()

	def test_a_failed_search_raises_the_http_error(self):
		with patch(GET, return_value=reply(status=502)), self.assertRaises(requests.HTTPError):
			search_frappe_docs("restore")

	def test_an_empty_query_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Send a query of 1 to 200 characters"):
			search_frappe_docs("  ")
