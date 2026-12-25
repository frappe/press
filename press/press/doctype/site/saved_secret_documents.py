# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import re
from typing import TYPE_CHECKING
from urllib.parse import quote

import frappe

if TYPE_CHECKING:
	from collections.abc import Callable

# The name goes into queries, so skip the lookup for anything that Frappe wouldn't accept as a doctype
VALID_DOCTYPE = re.compile(r"[\w -]+")

TABLE_NAMES_QUERY = """
	SELECT table_name FROM information_schema.tables
	WHERE table_schema = DATABASE() ORDER BY table_name
"""


class SecretDocuments:
	"""Finds the document on which to change a saved secret."""

	def __init__(self, site: str, read_all: Callable[[str], list]):
		self.site = site
		self.read_all = read_all
		self.child_tables = dict(read_all("SELECT name, istable FROM `tabDocType` ORDER BY name"))
		self.tables = {table for (table,) in read_all(TABLE_NAMES_QUERY)}

	def locate(self, doctype: str, names: list[str]) -> list[dict]:
		"""The label and link of each document. The link is None if the document no longer exists."""
		if doctype not in self.child_tables:
			return [{"name": name, "link": None} for name in names]
		documents = {name: {"name": name, "link": self.link(doctype, name)} for name in names}
		# Settings pages have no table
		if f"tab{doctype}" in self.tables and VALID_DOCTYPE.fullmatch(doctype):
			try:
				is_child = int(self.child_tables[doctype] or 0)
				documents.update(self.parents(doctype) if is_child else {})
				documents.update(self.missing(doctype))
			except frappe.ValidationError:
				# The list is still useful without this, so keep the plain links
				pass
		return [documents[name] for name in names]

	def parents(self, doctype: str) -> dict[str, dict]:
		"""A row of a child table has no page of its own, so point to the document it is in."""
		rows = self.read_all(
			f"SELECT child.name, child.parenttype, child.parent, child.idx FROM `tab{doctype}` child "
			f"WHERE child.name IN ({self.secrets(doctype)}) ORDER BY child.name"
		)
		return {
			name: {
				"name": f"{parent if parent == parenttype else f'{parenttype} {parent}'}, row {idx}",
				"link": self.link(parenttype, parent),
			}
			for name, parenttype, parent, idx in rows
			if parenttype and parent
		}

	def missing(self, doctype: str) -> dict[str, dict]:
		rows = self.read_all(
			f"SELECT DISTINCT secret.name FROM ({self.secrets(doctype)}) secret "
			f"LEFT JOIN `tab{doctype}` document ON document.name = secret.name "
			"WHERE document.name IS NULL ORDER BY secret.name"
		)
		return {name: {"name": name, "link": None} for (name,) in rows}

	def secrets(self, doctype: str) -> str:
		return f"SELECT name FROM `__Auth` WHERE encrypted = 1 AND doctype = '{doctype}'"

	def link(self, doctype: str, name: str) -> str:
		url = f"https://{self.site}/app/{quote(doctype.lower().replace(' ', '-'))}"
		# A settings page has the same name as its doctype
		return url if name == doctype else f"{url}/{quote(name, safe='')}"
