# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Read public GitHub code, such as Frappe Framework or a team's open source app.

The user's browser fetches it without a login. GitHub then counts the calls against the user rather than
against Press, and answers 404 for a private repository, so only public code can come back.
"""

import re
from datetime import datetime, timezone
from urllib.parse import quote

import frappe

from press.mcp import READ_ONLY, troubleshoot_mcp
from press.mcp.browser_fetch import fetched
from press.mcp.guardrails.redaction import redact

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
REPOSITORY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
REF = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")
MAX_PATH_CHARS = 500
MAX_QUERY_CHARS = 200
MAX_FILE_BYTES = 1_000_000
MAX_FOUND_FILES = 50
RATE_LIMITED = (403, 429)
ROW_TYPES = {"blob": "file", "tree": "dir", "commit": "submodule"}


@troubleshoot_mcp.tool(annotations=READ_ONLY)
def read_github_code(
	repository: str = "",
	path: str = "",
	ref: str = "",
	app_release: str = "",
	start_line: int = 1,
	end_line: int = 0,
) -> dict:
	"""Read a file, or list a directory, in a public GitHub repository. Private repositories can't be read.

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
	return PublicRepository.pick(repository, ref, app_release).read(path, start_line, end_line)


@troubleshoot_mcp.tool(annotations=READ_ONLY)
def find_github_files(text: str, repository: str = "", ref: str = "", app_release: str = "") -> dict:
	"""Find the files in a public GitHub repository whose path contains a text, such as hooks.py or sales_invoice.

	It matches paths, not what the files contain. To find a text inside the code a bench runs, use
	read_bench_code with grep. Up to 50 paths come back. Then read a file with read_github_code.

	Args:
		text: A part of the path to find, such as "doctype/sales_invoice" or "hooks.py". Case is ignored.
		repository: owner/name on GitHub, such as frappe/frappe. Leave it empty with app_release.
		ref: A branch, tag or commit. Empty for the default branch, or for the release's commit with app_release.
		app_release: An App Release from a Bench App row of one of the team's benches.
	"""
	return PublicRepository.pick(repository, ref, app_release).find(text)


class PublicRepository:
	"""A public repository at one ref, read through the user's browser."""

	def __init__(self, repository: str, ref: str):
		if not REPOSITORY.match(repository or ""):
			frappe.throw(
				"Pass the repository as owner/name, such as frappe/erpnext. A URL or a name alone isn't accepted."
			)
		if ref and (not REF.match(ref) or ".." in ref):
			frappe.throw(
				"That ref isn't a branch, tag or commit name. Pass one such as develop, v15.0.0 or a commit SHA."
			)
		self.repository, self.ref = repository, ref or "HEAD"

	@classmethod
	def pick(cls, repository: str, ref: str, app_release: str) -> "PublicRepository":
		if app_release:
			repository, ref = release_source(app_release)
		return cls(repository, ref)

	def read(self, path: str, start_line: int, end_line: int) -> dict:
		path = clean_path(path)
		result = {"repository": self.repository, "ref": self.ref, "path": path}
		if self.is_directory(path):
			return {**result, "entries": self.entries(path)}
		return redact({**result, **numbered_lines(self.file(path), start_line, end_line)})

	def find(self, text: str) -> dict:
		text = clean_query(text).lower()
		tree = self.listed_tree()
		found = [path for path, kind, _ in tree["rows"] if kind == "blob" and text in path.lower()]
		result = {"repository": self.repository, "ref": self.ref, "total": len(found)}
		result["files"] = found[:MAX_FOUND_FILES]
		if tree["truncated"]:
			result["note"] = "GitHub listed only part of this repository, so some files may be missing."
		return result

	def is_directory(self, path: str) -> bool:
		if path == "":
			return True
		tree = self.tree()
		# Without a listing, read it as a file: the file's own fetch says if there is none
		if tree is None:
			return False
		row = next((row for row in tree["rows"] if row[0] == path), None)
		if row is None and not tree["truncated"]:
			frappe.throw(f"{self.repository} has nothing at {path} on {self.ref}")
		if row and row[1] == "blob" and row[2] > MAX_FILE_BYTES:
			frappe.throw(f"{path} is {row[2]} bytes, too large to read. Find a smaller file with the code.")
		return row is not None and row[1] == "tree"

	def entries(self, path: str) -> list[dict]:
		prefix = f"{path}/" if path else ""
		return [
			{"name": name.removeprefix(prefix), "type": ROW_TYPES.get(kind, kind), "size": size}
			for name, kind, size in self.listed_tree()["rows"]
			if name.startswith(prefix) and "/" not in name.removeprefix(prefix)
		]

	def listed_tree(self) -> dict:
		if (tree := self.tree()) is not None:
			return tree
		raise frappe.ValidationError(
			f"GitHub's hourly limit for the user's network is used up{until(self.tree_result().get('reset'))}, "
			"so it can't list files now. read_github_code can still read a file by its path."
		)

	def tree(self) -> dict | None:
		"""Every path in the repository, as [path, type, size] rows. None when GitHub's limit is used up."""
		result = self.tree_result()
		if result["status"] in RATE_LIMITED:
			return None
		if result["status"] == 404:
			frappe.throw(f"{self.repository} isn't a public repository with a ref {self.ref}")
		return github_body(result)

	def tree_result(self) -> dict:
		url = f"{API}/repos/{self.repository}/git/trees/{quote(self.ref, safe='')}?recursive=1"
		return fetched(url, "tree")

	def file(self, path: str) -> str:
		result = fetched(f"{RAW}/{self.repository}/{self.ref}/{quote(path, safe='/')}", "file")
		if result["status"] == 404:
			frappe.throw(f"{self.repository} has no file at {path} on {self.ref}, or it isn't public")
		return github_body(result)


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


def github_body(result: dict):
	"""The body of a fetch that worked. A failed one stops the tool with what went wrong."""
	if result["status"] != 200:
		frappe.throw(failure_message(result))
	return result["body"]


def failure_message(result: dict) -> str:
	if result["status"] == 0:
		return f"The user's browser couldn't read GitHub: {result['body']}"
	if result["status"] in RATE_LIMITED:
		return f"GitHub's hourly limit for the user's network is used up{until(result.get('reset'))}"
	return f"GitHub answered {result['status']}: {result['body']}"


def until(reset: int | None) -> str:
	if not reset:
		return ""
	return f" until {datetime.fromtimestamp(reset, tz=timezone.utc):%H:%M} UTC"


def clean_query(text: str) -> str:
	text = (text or "").strip()
	if not text or len(text) > MAX_QUERY_CHARS:
		frappe.throw(f"Send a text of 1 to {MAX_QUERY_CHARS} characters to find in the paths")
	return text


def clean_path(path: str) -> str:
	path = (path or "").strip().strip("/")
	if len(path) > MAX_PATH_CHARS or ".." in path.split("/"):
		frappe.throw(f"Send a path inside the repository, of at most {MAX_PATH_CHARS} characters")
	return path


def numbered_lines(text: str, start_line: int, end_line: int) -> dict:
	lines = text.splitlines()
	start = max(start_line or 1, 1)
	end = end_line or len(lines)
	numbered = "\n".join(f"{number}\t{line}" for number, line in enumerate(lines[start - 1 : end], start))
	return {"total_lines": len(lines), "lines": numbered}
