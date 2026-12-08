# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import base64
import json
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.api.tests.test_troubleshoot import sign_in
from press.mcp.github_code import API, read_github_code, search_github_code
from press.mcp.test_bench_code import create_bench_record, create_group_record
from press.press.doctype.team.test_team import create_test_team

GET = "press.mcp.github_code.requests.get"
PUBLIC = {"private": False, "visibility": "public"}
PRIVATE = {"private": True, "visibility": "private"}
HOOKS = "app_name = 'myapp'\ndoc_events = {}\nscheduler_events = {}\n"


def file_reply(path: str, text: str) -> dict:
	encoded = base64.b64encode(text.encode()).decode()
	return {"type": "file", "path": path, "encoding": "base64", "content": encoded}


def fake_github(replies: dict):
	"""A stand-in for requests.get: each API path gets its reply, and any other path a 404."""

	def get(url, params=None, headers=None, timeout=None):
		body = replies.get(url.removeprefix(API))
		status = 404 if body is None else 200
		response = MagicMock(status_code=status, ok=status == 200, text=json.dumps(body))
		response.json.return_value = body
		return response

	return get


def set_github_token(token: str | None):
	frappe.db.set_single_value("Press Settings", "github_access_token", token)
	frappe.clear_document_cache("Press Settings", "Press Settings")


def create_release_on_bench(bench: str, owner: str, repository: str, commit: str) -> str:
	"""Insert bare App Source, App Release and Bench App rows. For use in tests only."""
	source = f"source-{frappe.generate_hash(length=6)}"
	release = f"release-{frappe.generate_hash(length=6)}"
	frappe.qb.into(frappe.qb.DocType("App Source")).columns(
		"name", "app", "repository_owner", "repository"
	).insert(source, "myapp", owner, repository).run()
	frappe.qb.into(frappe.qb.DocType("App Release")).columns("name", "app", "source", "hash").insert(
		release, "myapp", source, commit
	).run()
	frappe.qb.into(frappe.qb.DocType("Bench App")).columns(
		"name", "parent", "parenttype", "parentfield", "app", "source", "release", "hash"
	).insert(frappe.generate_hash(length=10), bench, "Bench", "apps", "myapp", source, release, commit).run()
	return release


class TestGithubCode(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_team()
		self.bench = create_bench_record(self.team.name, create_group_record(self.team.name))
		sign_in(self.team.user, self.team.name)
		frappe.flags.in_team_context = True
		for repository in ("acme/myapp", "acme/secret"):
			frappe.cache.delete_value(f"press:github_repository_public:{repository}")

	def tearDown(self):
		frappe.flags.in_team_context = False
		if hasattr(frappe.local, "request"):
			del frappe.local.request
		frappe.set_user("Administrator")
		frappe.db.rollback()
		frappe.clear_document_cache("Press Settings", "Press Settings")

	def test_a_private_repository_is_refused_before_its_code_is_read(self):
		replies = {
			"/repos/acme/secret": PRIVATE,
			"/repos/acme/secret/contents/hooks.py": file_reply("hooks.py", HOOKS),
		}

		with (
			patch(GET, side_effect=fake_github(replies)) as get,
			self.assertRaisesRegex(frappe.PermissionError, "acme/secret isn't public"),
		):
			read_github_code("acme/secret", "hooks.py")
		self.assertEqual([call.args[0] for call in get.call_args_list], [f"{API}/repos/acme/secret"])

	def test_a_repositorys_visibility_is_asked_once_and_then_cached(self):
		replies = {
			"/repos/acme/myapp": PUBLIC,
			"/repos/acme/myapp/contents/hooks.py": file_reply("hooks.py", HOOKS),
		}

		with patch(GET, side_effect=fake_github(replies)) as get:
			read_github_code("acme/myapp", "hooks.py")
			read_github_code("acme/myapp", "hooks.py")

		visibility_calls = [call for call in get.call_args_list if call.args[0] == f"{API}/repos/acme/myapp"]
		self.assertEqual(len(visibility_calls), 1)

	def test_a_file_comes_back_with_the_asked_lines_numbered(self):
		replies = {
			"/repos/acme/myapp": PUBLIC,
			"/repos/acme/myapp/contents/myapp/hooks.py": file_reply("myapp/hooks.py", HOOKS),
		}

		with patch(GET, side_effect=fake_github(replies)):
			result = read_github_code("acme/myapp", "myapp/hooks.py", start_line=2, end_line=3)

		self.assertEqual(result["total_lines"], 3)
		self.assertEqual(result["lines"], "2\tdoc_events = {}\n3\tscheduler_events = {}")

	def test_a_directory_comes_back_as_its_entries(self):
		listing = [{"name": "myapp", "type": "dir", "size": 0, "sha": "abc"}]
		replies = {"/repos/acme/myapp": PUBLIC, "/repos/acme/myapp/contents/": listing}

		with patch(GET, side_effect=fake_github(replies)):
			result = read_github_code("acme/myapp")

		self.assertEqual(result["entries"], [{"name": "myapp", "type": "dir", "size": 0}])

	def test_an_app_release_reads_its_repository_at_the_release_commit(self):
		release = create_release_on_bench(self.bench, "acme", "myapp", "c0ffee")
		replies = {
			"/repos/acme/myapp": PUBLIC,
			"/repos/acme/myapp/contents/hooks.py": file_reply("hooks.py", HOOKS),
		}

		with patch(GET, side_effect=fake_github(replies)) as get:
			result = read_github_code(path="hooks.py", app_release=release)

		self.assertEqual((result["repository"], result["ref"]), ("acme/myapp", "c0ffee"))
		self.assertEqual(get.call_args_list[-1].kwargs["params"], {"ref": "c0ffee"})

	def test_an_app_release_on_another_teams_bench_is_refused(self):
		other_team = create_test_team()
		other_bench = create_bench_record(other_team.name, create_group_record(other_team.name))
		release = create_release_on_bench(other_bench, "acme", "myapp", "c0ffee")

		with (
			patch(GET) as get,
			self.assertRaisesRegex(frappe.PermissionError, "isn't on any of your benches"),
		):
			read_github_code(path="hooks.py", app_release=release)
		get.assert_not_called()

	def test_a_path_that_leaves_the_repository_is_refused(self):
		with (
			patch(GET, side_effect=fake_github({"/repos/acme/myapp": PUBLIC})),
			self.assertRaisesRegex(frappe.ValidationError, "Send a path inside the repository"),
		):
			read_github_code("acme/myapp", "../../users/acme")

	def test_a_repository_that_isnt_owner_and_name_is_refused(self):
		with (
			patch(GET) as get,
			self.assertRaisesRegex(frappe.ValidationError, "Pass the repository as owner/name"),
		):
			read_github_code("https://github.com/acme/myapp")
		get.assert_not_called()

	def test_search_is_refused_without_a_github_token(self):
		set_github_token(None)

		with patch(GET) as get, self.assertRaisesRegex(frappe.ValidationError, "Code search needs a GitHub"):
			search_github_code("acme/myapp", "def execute")
		get.assert_not_called()

	def test_search_sends_one_exact_phrase_and_drops_files_of_other_repositories(self):
		set_github_token("test-token")
		found = {
			"total_count": 2,
			"items": [
				{
					"path": "myapp/api.py",
					"repository": {"full_name": "acme/myapp"},
					"text_matches": [{"fragment": "def execute(filters):"}],
				},
				{"path": "leak.py", "repository": {"full_name": "acme/secret"}, "text_matches": []},
			],
		}
		replies = {"/repos/acme/myapp": PUBLIC, "/search/code": found}

		with patch(GET, side_effect=fake_github(replies)) as get:
			result = search_github_code("acme/myapp", "def execute repo:acme/secret")

		self.assertEqual(result["files"], [{"path": "myapp/api.py", "matches": ["def execute(filters):"]}])
		self.assertEqual(
			get.call_args_list[-1].kwargs["params"]["q"], '"def execute repo:acme/secret" repo:acme/myapp'
		)

	def test_a_query_with_double_quotes_is_refused(self):
		set_github_token("test-token")
		with (
			patch(GET, side_effect=fake_github({"/repos/acme/myapp": PUBLIC})),
			self.assertRaisesRegex(frappe.ValidationError, "without double quotes"),
		):
			search_github_code("acme/myapp", 'x" repo:acme/secret "y')
