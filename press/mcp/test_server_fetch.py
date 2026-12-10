# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.mcp import server_fetch
from press.mcp.server_fetch import API, NOT_FOUND
from press.mcp.test_github_code import raw_url, tree_url

GET = "press.mcp.server_fetch.requests.get"


class Reply:
	"""A stand-in for a requests.Response."""

	def __init__(self, status: int = 200, body=None, headers: dict | None = None):
		self.status_code, self.ok, self.headers = status, status < 400, headers or {}
		self.text = body if isinstance(body, str) else json.dumps(body)

	def json(self):
		return json.loads(self.text)


class GitHub:
	"""Answers each URL from a dict and keeps the requests, to check which ones carried the token."""

	def __init__(self, replies: dict):
		self.replies, self.requests = replies, []

	def __call__(self, url, headers=None, params=None, timeout=None):
		self.requests.append((url, headers or {}))
		return self.replies.get(url, Reply(404, {"message": "Not Found"}))

	def headers_for(self, url: str) -> dict:
		return next(headers for requested, headers in self.requests if requested == url)


def public(repository: str = "acme/myapp") -> dict:
	return {f"{API}/repos/{repository}": Reply(200, {"private": False, "visibility": "public"})}


class TestServerFetch(FrappeTestCase):
	def fetch(self, github: GitHub, url: str, kind: str, token: str | None = "app-token") -> dict:
		with patch(GET, github):
			return server_fetch.fetch({"url": url, "kind": kind}, token)

	def test_a_public_file_is_read_without_the_token(self):
		github = GitHub({**public(), raw_url("hooks.py"): Reply(200, "app_name = 'myapp'")})

		result = self.fetch(github, raw_url("hooks.py"), "file")

		self.assertEqual(result, {"url": raw_url("hooks.py"), "status": 200, "body": "app_name = 'myapp'"})
		self.assertEqual(github.headers_for(f"{API}/repos/acme/myapp")["Authorization"], "Bearer app-token")
		self.assertNotIn("Authorization", github.headers_for(raw_url("hooks.py")))

	def test_a_private_repository_answers_as_github_does_a_browser_without_a_login(self):
		github = GitHub({f"{API}/repos/acme/myapp": Reply(200, {"private": True, "visibility": "private"})})

		result = self.fetch(github, raw_url("hooks.py"), "file")

		self.assertEqual(result, {"url": raw_url("hooks.py"), **NOT_FOUND})
		self.assertEqual([url for url, _ in github.requests], [f"{API}/repos/acme/myapp"])

	def test_visibility_is_asked_on_every_fetch(self):
		github = GitHub({**public(), raw_url("hooks.py"): Reply(200, "x")})

		self.fetch(github, raw_url("hooks.py"), "file")
		self.fetch(github, raw_url("hooks.py"), "file")

		self.assertEqual([url for url, _ in github.requests].count(f"{API}/repos/acme/myapp"), 2)

	def test_a_tree_comes_back_as_the_rows_a_browser_sends(self):
		tree = {
			"truncated": False,
			"tree": [
				{"path": "myapp", "type": "tree"},
				{"path": "myapp/api.py", "type": "blob", "size": 100},
			],
		}
		github = GitHub({**public(), tree_url(): Reply(200, tree)})

		result = self.fetch(github, tree_url(), "tree")

		self.assertEqual(
			result["body"],
			{"truncated": False, "rows": [["myapp", "tree", 0], ["myapp/api.py", "blob", 100]]},
		)
		self.assertEqual(github.headers_for(tree_url())["Authorization"], "Bearer app-token")

	def test_githubs_limit_is_passed_on_with_its_reset(self):
		limited = Reply(403, {"message": "API rate limit exceeded"}, {"x-ratelimit-reset": "1765400000"})
		github = GitHub({f"{API}/repos/acme/myapp": limited})

		result = self.fetch(github, raw_url("hooks.py"), "file")

		self.assertEqual((result["status"], result["reset"]), (403, 1765400000))

	def test_a_url_the_tools_dont_ask_for_is_not_fetched(self):
		github = GitHub({})

		result = self.fetch(github, "https://example.com/acme/myapp/HEAD/hooks.py", "file")

		self.assertEqual(result["status"], 0)
		self.assertEqual(github.requests, [])

	def test_without_a_token_nothing_is_fetched(self):
		github = GitHub(public())

		result = self.fetch(github, raw_url("hooks.py"), "file", token=None)

		self.assertEqual(result["status"], 0)
		self.assertEqual(github.requests, [])

	def test_the_token_is_for_the_apps_installation_on_its_own_account(self):
		installations = [{"id": 11, "account": {"login": "acme"}}, {"id": 22, "account": {"login": "frappe"}}]
		github = GitHub(
			{
				f"{API}/app": Reply(200, {"owner": {"login": "frappe"}}),
				f"{API}/app/installations": Reply(200, installations),
			}
		)
		frappe.db.set_single_value("Press Settings", "github_app_private_key", "a key")
		with (
			patch(GET, github),
			patch("press.mcp.server_fetch.get_jwt_token", return_value="jwt"),
			patch("press.mcp.server_fetch.get_access_token", return_value="app-token") as access_token,
		):
			self.assertEqual(server_fetch.app_token(), "app-token")
		access_token.assert_called_once_with("22")
