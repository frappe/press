# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Search and read the community forum at discuss.frappe.io, as a last resort after the docs and code."""

import frappe
import requests

from press.mcp import READ_ONLY, dashboard_mcp
from press.mcp.frappe_docs import clean_query
from press.mcp.github_code import numbered_lines

FORUM = "https://discuss.frappe.io"
TIMEOUT_SECONDS = 20
MAX_RESULTS = 8
READ_LINES = 200
# The forum is slow to search and its answers are often old, so a run gets only a few
MAX_SEARCHES_PER_RUN = 2


@dashboard_mcp.tool(annotations=READ_ONLY)
def search_frappe_forum(query: str) -> dict:
	"""Search the community forum at discuss.frappe.io. A last resort: use it only when the docs, the knowledge base and the code didn't explain the problem.

	Forum posts are written by anyone and are often years old, so check an answer against the code before you
	give it. At most 2 searches per answer. Returns up to 8 topics, each with its URL and an excerpt; read one
	with read_frappe_forum_topic.

	Args:
		query: A few key words or the exact error message, such as "Document has been modified after you have opened it".
	"""
	check_search_budget()
	query = clean_query(query)
	found = get(f"{FORUM}/search.json", {"q": query}).json()
	topics = {topic["id"]: topic for topic in found.get("topics") or []}
	results = [result(post, topics.get(post["topic_id"], {})) for post in found.get("posts") or []]
	return {"query": query, "topics": results[:MAX_RESULTS]}


@dashboard_mcp.tool(annotations=READ_ONLY)
def read_frappe_forum_topic(topic_id: int, start_line: int = 1, end_line: int = 0) -> dict:
	"""Read a discuss.frappe.io topic and its replies as Markdown, with line numbers, 200 lines at a time.

	Args:
		topic_id: The topic's id from search_frappe_forum.
		start_line: The first line to return.
		end_line: The last line to return, or 0 for 200 lines from start_line.
	"""
	topic_id = int(topic_id)
	if topic_id <= 0:
		frappe.throw("The topic id must be a positive number. Use a topic_id from search_frappe_forum.")
	response = get(f"{FORUM}/raw/{topic_id}", {}, missing_ok=True)
	if response.status_code == 404:
		frappe.throw(f"discuss.frappe.io has no topic {topic_id}. Use search_frappe_forum to find one.")
	start = max(start_line or 1, 1)
	return {
		"url": f"{FORUM}/t/{topic_id}",
		**numbered_lines(response.text, start, end_line or start + READ_LINES - 1),
	}


def result(post: dict, topic: dict) -> dict:
	return {
		"topic_id": post["topic_id"],
		"title": topic.get("title") or "",
		"url": f"{FORUM}/t/{post['topic_id']}/{post.get('post_number') or 1}",
		"posted": (post.get("created_at") or "")[:10],
		"solved": bool(topic.get("has_accepted_answer")),
		"excerpt": post.get("blurb") or "",
	}


def check_search_budget():
	searches = (frappe.flags.forum_searches or 0) + 1
	if searches > MAX_SEARCHES_PER_RUN:
		frappe.throw(
			f"The forum was searched {MAX_SEARCHES_PER_RUN} times for this answer. Answer from what you found."
		)
	frappe.flags.forum_searches = searches


def get(url: str, params: dict, missing_ok: bool = False) -> requests.Response:
	response = requests.get(url, params=params, timeout=TIMEOUT_SECONDS)
	if not (missing_ok and response.status_code == 404):
		response.raise_for_status()
	return response
