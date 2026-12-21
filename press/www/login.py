# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from urllib.parse import urlencode, urlparse

import frappe

no_cache = 1


def get_context(context):
	"""Send /login to the dashboard login, keeping Frappe's `redirect-to` as `redirect`."""
	redirect = same_origin_path(frappe.form_dict.get("redirect-to"))
	location = "/dashboard/login"
	if redirect:
		location += "?" + urlencode({"redirect": redirect})

	frappe.local.flags.redirect_location = location
	raise frappe.Redirect(302)


def same_origin_path(url: str | None) -> str | None:
	"""Return `url` as a path with its query, or None if it leaves this site."""
	if not url:
		return None

	parsed = urlparse(url)
	if parsed.netloc and parsed.netloc != urlparse(frappe.request.url).netloc:
		return None
	if parsed.scheme not in ("", "http", "https"):
		return None
	if not parsed.path.startswith("/") or parsed.path.startswith(("//", "/\\")):
		return None

	return f"{parsed.path}?{parsed.query}" if parsed.query else parsed.path
