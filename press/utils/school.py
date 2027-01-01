# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import frappe
from frappe.frappeclient import FrappeClient


def get_school_connection() -> FrappeClient:
	settings = frappe.get_cached_doc("Press Settings")
	return FrappeClient(
		settings.school_url,
		api_key=settings.school_api_key,
		api_secret=settings.get_password("school_api_secret"),
	)
