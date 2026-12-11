# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import unittest
from datetime import datetime, timezone

import frappe
from frappe.tests.utils import FrappeTestCase

from press.api.tests.test_troubleshoot import sign_in
from press.mcp import browser_fetch, dashboard_mcp, frappe_mcp, runner
from press.mcp.browser_fetch import CACHE_SECONDS, FAILURE_SECONDS, NeedsBrowser, kept_for
from press.mcp.github_code import API, RAW, find_github_files, read_github_code
from press.mcp.test_bench_code import create_bench_record, create_group_record
from press.press.doctype.team.test_team import create_test_team

HOOKS = "app_name = 'myapp'\ndoc_events = {}\nscheduler_events = {}\n"
TREE = {
	"truncated": False,
	"rows": [
		["README.md", "blob", 20],
		["big.json", "blob", 2_000_000],
		["myapp", "tree", 0],
		["myapp/Hooks.py", "blob", 60],
		["myapp/api.py", "blob", 100],
		["myapp/hooks", "tree", 0],
	],
}


def tree_url(repository: str = "acme/myapp", ref: str = "HEAD") -> str:
	return f"{API}/repos/{repository}/git/trees/{ref}?recursive=1"


def raw_url(path: str, repository: str = "acme/myapp", ref: str = "HEAD") -> str:
	return f"{RAW}/{repository}/{ref}/{path}"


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
		# A new chat for each test, so no test sees another's fetches
		frappe.flags.troubleshoot_conversation = f"test-{frappe.generate_hash(length=10)}"

	def tearDown(self):
		frappe.flags.in_team_context = False
		frappe.flags.troubleshoot_conversation = None
		if hasattr(frappe.local, "request"):
			del frappe.local.request
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def browser_sent(self, url: str, kind: str, status: int = 200, body=None, reset: int | None = None):
		result = {"url": url, "status": status, "body": body, "reset": reset}
		browser_fetch.store(frappe.flags.troubleshoot_conversation, {"url": url, "kind": kind}, result)

	def assertPausesFor(self, url: str, kind: str, read):
		with self.assertRaises(NeedsBrowser) as paused:
			read()
		self.assertEqual(paused.exception.fetches, [{"url": url, "kind": kind}])

	def test_the_first_read_of_a_repository_pauses_for_the_browser_to_fetch_its_tree(self):
		self.assertPausesFor(tree_url(), "tree", lambda: read_github_code("acme/myapp", "myapp/api.py"))

	def test_a_file_is_fetched_from_raw_after_the_tree_and_comes_back_with_the_asked_lines_numbered(self):
		self.browser_sent(tree_url(), "tree", body=TREE)
		self.assertPausesFor(
			raw_url("myapp/Hooks.py"), "file", lambda: read_github_code("acme/myapp", "myapp/Hooks.py")
		)
		self.browser_sent(raw_url("myapp/Hooks.py"), "file", body=HOOKS)

		result = read_github_code("acme/myapp", "myapp/Hooks.py", start_line=2, end_line=3)

		self.assertEqual(result["total_lines"], 3)
		self.assertEqual(result["lines"], "2\tdoc_events = {}\n3\tscheduler_events = {}")

	def test_a_directory_is_listed_from_the_tree_without_another_fetch(self):
		self.browser_sent(tree_url(), "tree", body=TREE)

		top = read_github_code("acme/myapp")
		inside = read_github_code("acme/myapp", "myapp/")

		self.assertEqual([entry["name"] for entry in top["entries"]], ["README.md", "big.json", "myapp"])
		self.assertEqual(
			inside["entries"],
			[
				{"name": "Hooks.py", "type": "file", "size": 60},
				{"name": "api.py", "type": "file", "size": 100},
				{"name": "hooks", "type": "dir", "size": 0},
			],
		)

	def test_a_private_or_missing_repository_is_refused_on_githubs_404(self):
		self.browser_sent(tree_url("acme/secret"), "tree", status=404, body="Not Found")

		with self.assertRaisesRegex(frappe.ValidationError, "acme/secret isn't a public repository"):
			read_github_code("acme/secret", "hooks.py")

	def test_a_path_missing_from_the_tree_is_refused_without_fetching_it(self):
		self.browser_sent(tree_url(), "tree", body=TREE)

		with self.assertRaisesRegex(frappe.ValidationError, "acme/myapp has nothing at myapp/nope.py"):
			read_github_code("acme/myapp", "myapp/nope.py")

	def test_a_file_over_a_megabyte_is_refused_before_it_is_fetched(self):
		self.browser_sent(tree_url(), "tree", body=TREE)

		with self.assertRaisesRegex(frappe.ValidationError, "big.json is 2000000 bytes, too large to read"):
			read_github_code("acme/myapp", "big.json")

	def test_with_githubs_limit_used_up_a_file_is_still_read_by_its_path(self):
		self.browser_sent(tree_url(), "tree", status=403, body="rate limit exceeded")
		self.browser_sent(raw_url("myapp/api.py"), "file", body="import frappe\n")

		result = read_github_code("acme/myapp", "myapp/api.py")

		self.assertEqual(result["lines"], "1\timport frappe")

	def test_with_githubs_limit_used_up_a_listing_says_until_when(self):
		reset = int(datetime(2026, 12, 10, 12, 34, tzinfo=timezone.utc).timestamp())
		self.browser_sent(tree_url(), "tree", status=403, body="rate limit exceeded", reset=reset)

		with self.assertRaisesRegex(
			frappe.ValidationError, "used up until 12:34 UTC, so it can't list files"
		):
			read_github_code("acme/myapp", "")

	def test_a_reply_in_the_wrong_shape_from_the_browser_is_kept_as_a_failure(self):
		self.browser_sent(tree_url(), "tree", body={"rows": [["myapp", "tree", "not a size"]]})

		with self.assertRaisesRegex(frappe.ValidationError, "browser couldn't read GitHub: .* wrong shape"):
			read_github_code("acme/myapp")

	def test_an_app_release_reads_its_repository_at_the_release_commit(self):
		release = create_release_on_bench(self.bench, "acme", "myapp", "c0ffee")
		self.browser_sent(tree_url(ref="c0ffee"), "tree", body=TREE)

		result = read_github_code(path="myapp", app_release=release)

		self.assertEqual((result["repository"], result["ref"]), ("acme/myapp", "c0ffee"))

	def test_an_app_release_on_another_teams_bench_is_refused(self):
		other_team = create_test_team()
		other_bench = create_bench_record(other_team.name, create_group_record(other_team.name))
		release = create_release_on_bench(other_bench, "acme", "myapp", "c0ffee")

		with self.assertRaisesRegex(frappe.PermissionError, "isn't on any of your benches"):
			read_github_code(path="hooks.py", app_release=release)

	def test_a_path_that_leaves_the_repository_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Send a path inside the repository"):
			read_github_code("acme/myapp", "../../users/acme")

	def test_a_repository_that_isnt_owner_and_name_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Pass the repository as owner/name"):
			read_github_code("https://github.com/acme/myapp")

	def test_a_ref_that_climbs_out_of_the_url_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "That ref isn.t a branch, tag or commit name"):
			read_github_code("acme/myapp", "hooks.py", ref="../../other/repo")

	def test_find_matches_file_paths_ignoring_case_and_skips_directories(self):
		self.browser_sent(tree_url(), "tree", body=TREE)

		result = find_github_files("HOOKS", "acme/myapp")

		self.assertEqual(result["files"], ["myapp/Hooks.py"])
		self.assertEqual(result["total"], 1)

	def test_the_tools_refuse_to_run_outside_a_troubleshoot_chat(self):
		frappe.flags.troubleshoot_conversation = None

		with self.assertRaisesRegex(frappe.ValidationError, "works only in Troubleshoot's chat"):
			read_github_code("acme/myapp")

	def test_githubs_answer_is_kept_for_the_chat_but_a_failed_fetch_only_briefly(self):
		self.assertEqual(kept_for({"status": 200, "body": ""}), CACHE_SECONDS)
		self.assertEqual(kept_for({"status": 404, "body": "Not Found"}), CACHE_SECONDS)
		# A network error or a used-up limit may pass, so a later call asks the browser again
		self.assertEqual(kept_for({"status": 0, "body": "Failed to fetch"}), FAILURE_SECONDS)
		self.assertEqual(kept_for({"status": 403, "body": "rate limit exceeded"}), FAILURE_SECONDS)


@unittest.skipUnless(frappe_mcp, "the tool registries need frappe-mcp")
class TestGithubToolsStayInTroubleshoot(unittest.TestCase):
	def test_the_github_tools_run_in_troubleshoot_but_arent_served_on_the_mcp_endpoint(self):
		github_tools = {"read_github_code", "find_github_files"}

		self.assertLessEqual(github_tools, set(runner.registry()))
		# They need the user's browser, which an external MCP client doesn't have
		self.assertFalse(github_tools & set(dashboard_mcp._tool_registry))  # type: ignore[union-attr]
