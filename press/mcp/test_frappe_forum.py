# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
import requests
from frappe.tests.utils import FrappeTestCase

from press.mcp.frappe_forum import FORUM, read_frappe_forum_topic, search_frappe_forum

GET = "press.mcp.frappe_forum.requests.get"
FOUND = {
	"posts": [
		{"topic_id": 7, "post_number": 3, "created_at": "2024-02-01T10:00:00Z", "blurb": "Run bench migrate"}
	]
	* 10,
	"topics": [{"id": 7, "title": "Timestamp mismatch on save", "has_accepted_answer": True}],
}
TOPIC = "alice | 2024-02-01 10:00:00 UTC | #1\n\nSaving fails\n\n---\n\nbob | #2\n\nRun bench migrate\n"


def reply(status: int = 200, json=None, text: str = "") -> Mock:
	response = Mock(status_code=status, text=text)
	response.json.return_value = json
	response.raise_for_status.side_effect = requests.HTTPError(f"{status}") if status >= 400 else None
	return response


class TestFrappeForum(FrappeTestCase):
	def setUp(self):
		frappe.flags.forum_searches = 0

	def tearDown(self):
		frappe.flags.forum_searches = 0
		frappe.db.rollback()

	def test_search_returns_eight_topics_with_title_url_and_solved_state(self):
		with patch(GET, return_value=reply(json=FOUND)) as get:
			result = search_frappe_forum("timestamp mismatch")
		get.assert_called_once_with(f"{FORUM}/search.json", params={"q": "timestamp mismatch"}, timeout=20)
		self.assertEqual(len(result["topics"]), 8)
		self.assertEqual(
			result["topics"][0],
			{
				"topic_id": 7,
				"title": "Timestamp mismatch on save",
				"url": f"{FORUM}/t/7/3",
				"posted": "2024-02-01",
				"solved": True,
				"excerpt": "Run bench migrate",
			},
		)

	def test_third_search_in_one_run_is_refused_without_calling_the_forum(self):
		with patch(GET, return_value=reply(json=FOUND)) as get:
			search_frappe_forum("one")
			search_frappe_forum("two")
			with self.assertRaisesRegex(frappe.ValidationError, "searched 2 times for this answer"):
				search_frappe_forum("three")
		self.assertEqual(get.call_count, 2)

	def test_read_topic_returns_numbered_lines_from_the_raw_endpoint(self):
		with patch(GET, return_value=reply(text=TOPIC)) as get:
			result = read_frappe_forum_topic(7, start_line=3, end_line=3)
		get.assert_called_once_with(f"{FORUM}/raw/7", params={}, timeout=20)
		self.assertEqual(result["url"], f"{FORUM}/t/7")
		self.assertEqual(result["lines"], "3\tSaving fails")

	def test_read_missing_topic_says_to_search_first(self):
		with (
			patch(GET, return_value=reply(status=404)),
			self.assertRaisesRegex(frappe.ValidationError, "has no topic 99"),
		):
			read_frappe_forum_topic(99)
