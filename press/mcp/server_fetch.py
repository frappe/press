# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Fetches Press makes itself when an answer's chat page stopped fetching, such as after its tab closed.

They go through Press's GitHub App, whose token can read private repositories too. So GitHub is asked
whether each repository is public first, and files are read without a login, as the user's browser does.
"""

import re

import frappe
import requests

from press.api.github import get_access_token, get_jwt_token

API = "https://api.github.com"
TIMEOUT_SECONDS = 20
MAX_ERROR_CHARS = 300
# The two URLs that the GitHub tools ask a browser for
TREE_URL = re.compile(r"^https://api\.github\.com/repos/([^/]+/[^/]+)/git/trees/[^/?]+\?recursive=1$")
FILE_URL = re.compile(r"^https://raw\.githubusercontent\.com/([^/]+/[^/]+)/[^/]+/.+$")
# What GitHub answers a browser without a login for a private repository
NOT_FOUND = {"status": 404, "body": "Not Found"}


def app_token() -> str | None:
	"""A token for the GitHub App's installation on its own account, or its first one."""
	if not frappe.db.get_single_value("Press Settings", "github_app_private_key"):
		return None
	headers = api_headers(get_jwt_token())
	owner = get(f"{API}/app", headers).json().get("owner", {}).get("login")
	installations = get(f"{API}/app/installations", headers, {"per_page": 100}).json()
	if not isinstance(installations, list) or not installations:
		return None
	own = [i for i in installations if i.get("account", {}).get("login") == owner]
	return get_access_token(str((own or installations)[0]["id"]))


def fetch(fetch: dict, token: str | None) -> dict:
	"""What GitHub gives for one fetch, in the shape the user's browser sends: url, status, body, reset."""
	try:
		return {"url": fetch["url"], **result(fetch["url"], fetch["kind"], token)}
	except requests.RequestException as error:
		return {"url": fetch["url"], "status": 0, "body": str(error)[:MAX_ERROR_CHARS]}


def result(url: str, kind: str, token: str | None) -> dict:
	match = (TREE_URL if kind == "tree" else FILE_URL).match(url)
	if not match:
		return {"status": 0, "body": "Press fetches only the GitHub URLs its tools ask for"}
	if not token:
		return {"status": 0, "body": "Press couldn't sign in to GitHub to read this"}
	visibility = get(f"{API}/repos/{match.group(1)}", api_headers(token))
	if not visibility.ok:
		return NOT_FOUND if visibility.status_code == 404 else failure(visibility)
	details = visibility.json()
	if details.get("private") or details.get("visibility") != "public":
		return NOT_FOUND
	# Only the API gets the token; a file is read without a login, so a private one can't come back
	response = get(url, api_headers(token) if kind == "tree" else {})
	if not response.ok:
		return failure(response)
	if kind == "file":
		return {"status": 200, "body": response.text}
	tree = response.json()
	rows = [[entry["path"], entry["type"], entry.get("size") or 0] for entry in tree.get("tree", [])]
	return {"status": 200, "body": {"truncated": bool(tree.get("truncated")), "rows": rows}}


def failure(response: requests.Response) -> dict:
	reset = response.headers.get("x-ratelimit-reset")
	return {
		"status": response.status_code,
		"body": response.text[:MAX_ERROR_CHARS],
		"reset": int(reset) if reset and reset.isdigit() else None,
	}


def api_headers(token: str) -> dict:
	return {
		"Authorization": f"Bearer {token}",
		"Accept": "application/vnd.github+json",
		"X-GitHub-Api-Version": "2022-11-28",
	}


def get(url: str, headers: dict, params: dict | None = None) -> requests.Response:
	return requests.get(url, headers=headers, params=params, timeout=TIMEOUT_SECONDS)
