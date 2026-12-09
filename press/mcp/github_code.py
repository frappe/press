# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Read and search the code of public GitHub repositories, such as Frappe Framework or a team's open source app."""

import base64
import re
from urllib.parse import quote

import frappe
import requests

from press.mcp import READ_ONLY, dashboard_mcp
from press.mcp.guardrails.redaction import redact

API = "https://api.github.com"
REPOSITORY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
MAX_PATH_CHARS = 500
MAX_QUERY_CHARS = 200
MAX_SEARCH_RESULTS = 20
TIMEOUT_SECONDS = (5, 20)
VISIBILITY_CACHE_SECONDS = 24 * 60 * 60


@dashboard_mcp.tool(annotations=READ_ONLY)
def read_github_code(
	repository: str = "",
	path: str = "",
	ref: str = "",
	app_release: str = "",
	start_line: int = 1,
	end_line: int = 0,
) -> dict:
	"""Read a file, or list a directory, in a public GitHub repository. Private repositories are refused.

	To read the exact code a bench runs, pass app_release: the release of an app in the bench's apps table
	(Bench App). Its repository and commit are used, and the reply names them. Otherwise pass repository.
	A file comes with line numbers; read a long file in parts with start_line and end_line.

	Args:
		repository: owner/name on GitHub, such as frappe/erpnext. Leave it empty with app_release.
		path: A file or directory in the repository, such as frappe/app.py. Empty for the top directory.
		ref: A branch, tag or commit. Empty for the default branch, or for the release's commit with app_release.
		app_release: An App Release from a Bench App row of one of the team's benches.
		start_line: The first line of a file to return.
		end_line: The last line of a file to return, or 0 for the end of the file.
	"""
	if app_release:
		repository, ref = release_source(app_release)
	check_public(repository)
	content = github_get(f"/repos/{repository}/contents/{quoted(path)}", {"ref": ref} if ref else None)
	result = {"repository": repository, "ref": ref or None, "path": path}
	if isinstance(content, list):
		entries = [{"name": entry["name"], "type": entry["type"], "size": entry["size"]} for entry in content]
		return {**result, "entries": entries}
	return redact({**result, **file_lines(content, start_line, end_line)})


@dashboard_mcp.tool(annotations=READ_ONLY)
def search_github_code(repository: str, query: str) -> dict:
	"""Find the files in a public GitHub repository that contain a text, such as an error message or a function name.

	GitHub searches only the default branch, as an exact phrase. Up to 20 files come back, each with its
	matching lines. Then read a file with read_github_code.

	Args:
		repository: owner/name on GitHub, such as frappe/frappe. read_github_code with app_release names it.
		query: The text to find, such as "def get_permission_query_conditions".
	"""
	if not github_token():
		frappe.throw(
			"Code search needs a GitHub Access Token in Press Settings. Use read_github_code to read files instead."
		)
	check_public(repository)
	phrase = check_query(query)
	found = github_get(
		"/search/code",
		{"q": f'"{phrase}" repo:{repository}', "per_page": MAX_SEARCH_RESULTS},
		accept="application/vnd.github.text-match+json",
	)
	files = [
		{"path": item["path"], "matches": [match["fragment"] for match in item.get("text_matches", [])]}
		for item in found["items"]
		if item["repository"]["full_name"].lower() == repository.lower()
	]
	return redact({"repository": repository, "total": found["total_count"], "files": files})


def release_source(app_release: str) -> tuple[str, str]:
	"""The repository and commit of a release that runs on one of the team's benches."""
	bench_app = frappe.qb.DocType("Bench App")
	bench = frappe.qb.DocType("Bench")
	on_a_team_bench = (
		frappe.qb.from_(bench_app)
		.join(bench)
		.on(bench.name == bench_app.parent)
		.select(bench_app.name)
		.where(bench_app.parenttype == "Bench")
		.where(bench_app.release == app_release)
		.where(bench.team == frappe.local.team().name)
		.limit(1)
		.run()
	)
	if not on_a_team_bench:
		frappe.throw(f"App Release {app_release} isn't on any of your benches", frappe.PermissionError)
	source, commit = frappe.db.get_value("App Release", app_release, ["source", "hash"])
	owner, name = frappe.db.get_value("App Source", source, ["repository_owner", "repository"])
	return f"{owner}/{name}", commit


def check_public(repository: str):
	if not REPOSITORY.match(repository or ""):
		frappe.throw(
			"Pass the repository as owner/name, such as frappe/erpnext. A URL or a name alone isn't accepted."
		)
	if not is_public(repository):
		frappe.throw(f"{repository} isn't public, so its code can't be read", frappe.PermissionError)


def is_public(repository: str) -> bool:
	"""Press's token can read private repositories too, so GitHub's answer decides, kept for a day."""
	key = f"press:github_repository_public:{repository.lower()}"
	public = frappe.cache.get_value(key)
	if public is None:
		details = github_get(f"/repos/{repository}")
		public = not details.get("private") and details.get("visibility") == "public"
		frappe.cache.set_value(key, public, expires_in_sec=VISIBILITY_CACHE_SECONDS)
	return public


def check_query(query: str) -> str:
	"""The query as one exact phrase, so it can't add qualifiers such as repo: of its own."""
	phrase = (query or "").strip()
	if not phrase or len(phrase) > MAX_QUERY_CHARS or '"' in phrase:
		frappe.throw(f"Send a query of 1 to {MAX_QUERY_CHARS} characters, without double quotes")
	return phrase


def quoted(path: str) -> str:
	path = (path or "").strip().strip("/")
	if len(path) > MAX_PATH_CHARS or ".." in path.split("/"):
		frappe.throw(f"Send a path inside the repository, of at most {MAX_PATH_CHARS} characters")
	return quote(path, safe="/")


def file_lines(content: dict, start_line: int, end_line: int) -> dict:
	# The contents API sends no content for files over 1 MB
	if content.get("type") != "file" or content.get("encoding") != "base64":
		frappe.throw(f"{content.get('path')} is a {content.get('type')} or too large to read")
	lines = base64.b64decode(content["content"]).decode("utf-8", errors="replace").splitlines()
	start = max(start_line or 1, 1)
	end = end_line or len(lines)
	numbered = "\n".join(f"{number}\t{line}" for number, line in enumerate(lines[start - 1 : end], start))
	return {"total_lines": len(lines), "lines": numbered}


def github_get(path: str, params: dict | None = None, accept: str = "application/vnd.github+json"):
	headers = {"Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}
	if token := github_token():
		headers["Authorization"] = f"Bearer {token}"
	response = requests.get(f"{API}{path}", params=params, headers=headers, timeout=TIMEOUT_SECONDS)
	if response.status_code == 404:
		frappe.throw(f"GitHub has nothing at {path}")
	if not response.ok:
		frappe.throw(f"GitHub answered {response.status_code}: {response.text[:300]}")
	return response.json()


def github_token() -> str | None:
	return frappe.get_cached_value("Press Settings", None, "github_access_token")
