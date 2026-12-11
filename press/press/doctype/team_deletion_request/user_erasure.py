# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Erase a user: delete the rows that exist only for them, and give the rest to the placeholder user.

An UPDATE that scans a table without an index locks every row it reads. So each column is read
first, on the replica when there is one, and then changed by name in small committed batches.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

import frappe
from frappe.model.rename_doc import get_link_fields
from frappe.query_builder import Table
from frappe.utils import create_batch

from press.utils.deleted_user import DELETED_USER

if TYPE_CHECKING:
	from press.press.doctype.team_member_deletion_request.team_member_deletion_request import (
		TeamMemberDeletionRequest,
	)

BATCH_SIZE = 500

# A full scan of a table this small takes well under a second
SMALL_TABLE_ROWS = 100_000

# Rows that exist only for the user: membership, credentials, settings and login history
OWN_ROW_DOCTYPES = frozenset(
	{
		"Access Log",
		"Activity Log",
		"Dashboard Banner Dismissal",
		"Incident Settings Night Shift",
		"Incident Settings Self Hosted User",
		"Incident Settings User",
		"Press Role User",
		"Route History",
		"SSH Certificate",
		"Team Member",
		"Team Member Resource",
		"Troubleshoot Consent",
		"User Group Member",
		"User SSH Certificate",
		"User SSH Key",
	}
)

# Contacts are deleted with the user. The deletion request keeps its own rows until the end.
SKIPPED_DOCTYPES = frozenset({"Contact", "Team Member Deletion Request"})


class UserErasure:
	def __init__(self, row: TeamMemberDeletionRequest, team: str):
		self.row = row
		self.team = team
		self.user = str(row.team_member)
		self.erased = set(json.loads(row.erased_columns or "[]"))

	def erase(self):
		for column in get_columns(self.team):
			if column.key not in self.erased:
				column.erase(self.user)
				self.mark_erased(column.key)
		self.reassign_singles()
		self.delete_contacts()
		self.delete_user()

	def mark_erased(self, key: str):
		self.erased.add(key)
		value = json.dumps(sorted(self.erased))
		frappe.db.set_value(
			self.row.doctype, str(self.row.name), "erased_columns", value, update_modified=False
		)
		# Progress must outlive a timeout, so the retry can skip this column
		frappe.db.commit()  # nosemgrep

	def reassign_singles(self):
		singles = Table("tabSingles")
		frappe.qb.update(singles).set(singles.value, DELETED_USER).where(singles.value == self.user).run()

	def delete_contacts(self):
		by_email = frappe.get_all("Contact Email", {"email_id": self.user}, pluck="parent")
		by_user = frappe.get_all("Contact", {"user": self.user}, pluck="name")
		for contact in set(by_email + by_user):
			delete_permanently("Contact", contact)

	def delete_user(self):
		if frappe.db.exists("User", self.user):
			delete_permanently("User", self.user)


@dataclass(frozen=True)
class Column:
	table: str
	name: str
	delete: bool = False
	# Other columns of the same rows to overwrite, as (column, value)
	values: tuple[tuple[str, str], ...] = ()
	# Limits the rows to one team, so an index on `team` replaces a full scan
	team: str | None = None

	@property
	def key(self) -> str:
		return f"{self.table}.{self.name}"

	def erase(self, user: str):
		for names in create_batch(self.matching_rows(user), BATCH_SIZE):
			self.erase_rows(list(names), user)
			# Short transactions keep the row locks brief
			frappe.db.commit()  # nosemgrep
		# A cached copy would otherwise write the old value back on its next save
		frappe.clear_document_cache(self.table.removeprefix("tab"))

	@frappe.read_only()
	def matching_rows(self, user: str) -> list[str]:
		table = Table(self.table)
		query = frappe.qb.from_(table).select(table.name).where(table[self.name] == user)
		return self.in_team(query, table).run(pluck=True)

	def erase_rows(self, names: list[str], user: str):
		table = Table(self.table)
		if self.delete:
			query = frappe.qb.from_(table).delete()
		else:
			query = frappe.qb.update(table).set(table[self.name], DELETED_USER)
			for column, value in self.values:
				query = query.set(table[column], value)
		query = query.where(table.name.isin(names)).where(table[self.name] == user)
		self.in_team(query, table).run()

	def in_team(self, query, table: Table):
		return query.where(table.team == self.team) if self.team else query


def get_columns(team: str) -> list[Column]:
	"""Deletions first, so that fewer rows are left to reassign."""
	columns = get_link_columns() + list(EMAIL_COLUMNS) + get_audit_columns(team)
	return sorted(columns, key=lambda column: not column.delete)


# Columns outside Link fields that hold the email
EMAIL_COLUMNS = (
	Column("tabComment", "comment_email", values=(("comment_by", "Deleted User"),)),
	Column("tabEmail Queue Recipient", "recipient", delete=True),
)


def get_link_columns() -> list[Column]:
	columns = []
	for link in get_link_fields("User"):
		doctype, fieldname = link["parent"], link["fieldname"]
		if link["issingle"] or doctype in SKIPPED_DOCTYPES:
			continue
		columns.append(Column(f"tab{doctype}", fieldname, deletes_row(doctype, fieldname)))
	return columns


def deletes_row(doctype: str, fieldname: str) -> bool:
	"""Unique links cannot all point to one placeholder, so those rows go too."""
	field = frappe.get_meta(doctype).get_field(fieldname)
	return doctype in OWN_ROW_DOCTYPES or bool(field and field.unique)


def get_audit_columns(team: str) -> list[Column]:
	indexed = get_indexed_columns()
	columns = [audit_column(*row, indexed, team) for row in get_audit_column_sizes()]
	return [column for column in columns if column]


def audit_column(table: str, name: str, rows: int, indexed: set, team: str) -> Column | None:
	"""Large tables without an index cost a full scan for each user, so they are left out."""
	if (table, name) in indexed or rows < SMALL_TABLE_ROWS:
		return Column(table, name)
	if (table, "team") in indexed:
		return Column(table, name, team=team)
	return None


def get_audit_column_sizes() -> list[tuple[str, str, int]]:
	columns = Table("COLUMNS", schema="information_schema")
	tables = Table("TABLES", schema="information_schema")
	return (
		frappe.qb.from_(columns)
		.join(tables)
		.on((columns.TABLE_SCHEMA == tables.TABLE_SCHEMA) & (columns.TABLE_NAME == tables.TABLE_NAME))
		.select(columns.TABLE_NAME, columns.COLUMN_NAME, tables.TABLE_ROWS)
		.where(frappe.db.cur_db_name == columns.TABLE_SCHEMA)
		.where(tables.ENGINE == "InnoDB")
		.where(columns.COLUMN_NAME.isin(["owner", "modified_by"]))
		.run()
	)


def get_indexed_columns() -> set[tuple[str, str]]:
	"""Columns that lead an index, so a lookup on them is cheap."""
	statistics = Table("STATISTICS", schema="information_schema")
	rows = (
		frappe.qb.from_(statistics)
		.select(statistics.TABLE_NAME, statistics.COLUMN_NAME)
		.where(frappe.db.cur_db_name == statistics.TABLE_SCHEMA)
		.where(statistics.SEQ_IN_INDEX == 1)
		.where(statistics.COLUMN_NAME.isin(["owner", "modified_by", "team"]))
		.run()
	)
	return {(table, column) for table, column in rows}


def delete_permanently(doctype: str, name: str):
	"""Skip the link check, a scan of every table, and keep no copy in Deleted Document."""
	frappe.delete_doc(doctype, name, force=True, ignore_permissions=True, delete_permanently=True)
