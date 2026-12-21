# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Change history keeps the old values of a document, so a redaction must rewrite it too."""

from __future__ import annotations

import json
import re

import frappe
from frappe.query_builder import CustomFunction

from press.utils.deleted_user import REDACTED

Replace = CustomFunction("REPLACE", ["text", "old", "new"])

# Shorter values match inside unrelated text
MINIMUM_SECRET_LENGTH = 4
IDENTIFIER = re.compile(r"[a-z_]+")


def with_json_escapes(pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
	"""Version data is JSON, where quotes and line breaks are escaped."""
	escaped = [(json.dumps(secret)[1:-1], value) for secret, value in pairs]
	return pairs + [pair for pair in escaped if pair not in pairs]


def is_secret(value) -> bool:
	"""Short values and identifier-like words would also match JSON keys and field names."""
	if not isinstance(value, str) or len(value) < MINIMUM_SECRET_LENGTH:
		return False
	return not IDENTIFIER.fullmatch(value)


def redaction_pairs(values: list) -> list[tuple[str, str]]:
	"""Longest first, so that a value inside another value does not leave the rest behind."""
	texts = sorted({value for value in values if is_secret(value)}, key=len, reverse=True)
	return with_json_escapes([(text, REDACTED) for text in texts])


def delete_versions(doctype: str, names: list[str]):
	if names:
		frappe.db.delete("Version", {"ref_doctype": doctype, "docname": ("in", names)})


def redact_versions(
	doctype: str, names: list[str], secrets: list[tuple[str, str]], containing: str | None = None
):
	"""With `containing`, only the rows that hold it are rewritten."""
	version = frappe.qb.DocType("Version")
	data = version.data
	for secret, replacement in secrets:
		data = Replace(data, secret, replacement)
	query = frappe.qb.update(version).set(version.data, data)
	query = query.where(version.ref_doctype == doctype).where(version.docname.isin(names))
	if containing:
		query = query.where(version.data.like(f"%{containing}%"))
	query.run()
