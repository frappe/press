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
from frappe import _
from frappe.model.rename_doc import get_link_fields
from frappe.query_builder import Table
from frappe.utils import create_batch

from press.press.doctype.team_deletion_request.timing import SLOW_COLUMN_SECONDS, record_duration
from press.utils.deleted_user import DELETED_USER

if TYPE_CHECKING:
	from contextlib import AbstractContextManager

	from press.press.doctype.team_deletion_request.timing import Timing
	from press.press.doctype.team_member_deletion_request.team_member_deletion_request import (
		TeamMemberDeletionRequest,
	)

BATCH_SIZE = 500

# A full scan of a table this small takes well under a second. Audit columns are on almost every table.
SMALL_TABLE_ROWS = 100_000
# Few tables have Dynamic Links, so a larger full scan is fine for each of them
SMALL_DOCUMENT_TABLE_ROWS = 1_000_000

# Named by the email. Rows that point to these by a Dynamic Link, such as comments and shares, are about the user.
EMAIL_NAMED_DOCTYPES = ("User", "Notification Settings")

# Rows that exist only for the user: membership, credentials, settings and login history
OWN_ROW_DOCTYPES = frozenset(
	{
		"Access Log",
		"Activity Log",
		"Dashboard Banner Dismissal",
		"Incident Settings Night Shift",
		"Incident Settings Self Hosted User",
		"Incident Settings User",
		"OAuth Authorization Code",
		"OAuth Bearer Token",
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
		self.team: str | None = team
		self.user = str(row.team_member)
		self.erased = set(json.loads(row.erased_columns or "[]"))

	def erase(self):
		for column in self.get_columns():
			if column.key not in self.erased:
				with self.record_duration(column) as timing:
					timing.rows = column.erase(self.user)
				self.mark_erased(column.key)
		self.reassign_singles()
		self.delete_contacts()
		self.delete_notification_settings()
		self.delete_email_group_memberships()
		self.delete_user()

	def get_columns(self) -> list[Column]:
		return get_columns(self.team)

	def record_duration(self, column: Column) -> AbstractContextManager[Timing]:
		# A slow column with few rows is a scan without an index
		return record_duration(str(self.row.parent), f"erase_users: {column.key}", SLOW_COLUMN_SECONDS)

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

	def delete_notification_settings(self):
		"""Named by the email. Its `user` field holds whoever created it, so match by name.

		Frappe would delete it with the User and keep a copy in Deleted Document.
		"""
		frappe.db.delete("Notification Subscribed Document", {"parent": self.user})
		frappe.db.delete("Notification Settings", {"name": self.user})

	def delete_email_group_memberships(self):
		"""Through the unique index on (email_group, email). Email Group is a small table."""
		groups = frappe.get_all("Email Group", pluck="name")
		if groups:
			frappe.db.delete("Email Group Member", {"email_group": ("in", groups), "email": self.user})

	def delete_user(self):
		if frappe.db.exists("User", self.user):
			delete_permanently("User", self.user)
		# Frappe logs the removal of the roles while it deletes the User, after the column pass
		frappe.db.delete("Permission Log", {"for_doctype": "User", "for_document": self.user})


@dataclass(frozen=True)
class Column:
	table: str
	name: str
	delete: bool = False
	# Other columns of the same rows to overwrite, as (column, value)
	values: tuple[tuple[str, str], ...] = ()
	# Limits the rows to one team, so an index on `team` replaces a full scan
	team: str | None = None
	# The Dynamic Link type column. Limits the rows to the documents named by the email.
	doctype_column: str | None = None

	@property
	def key(self) -> str:
		return f"{self.table}.{self.name}"

	def erase(self, user: str) -> int:
		"""Returns the number of rows that matched."""
		rows = self.matching_rows(user)
		for names in create_batch(rows, BATCH_SIZE):
			self.erase_rows(list(names), user)
			# Short transactions keep the row locks brief
			frappe.db.commit()  # nosemgrep
		# A cached copy would otherwise write the old value back on its next save
		frappe.clear_document_cache(self.table.removeprefix("tab"))
		return len(rows)

	@frappe.read_only()
	def matching_rows(self, user: str) -> list[str]:
		table = Table(self.table)
		query = frappe.qb.from_(table).select(table.name).where(table[self.name] == user)
		return self.scope(query, table).run(pluck=True)

	def erase_rows(self, names: list[str], user: str):
		table = Table(self.table)
		if self.delete:
			delete_dependents(self.table.removeprefix("tab"), names)
			query = frappe.qb.from_(table).delete()
		else:
			query = frappe.qb.update(table).set(table[self.name], DELETED_USER)
			for column, value in self.values:
				query = query.set(table[column], value)
		query = query.where(table.name.isin(names)).where(table[self.name] == user)
		self.scope(query, table).run()

	def scope(self, query, table: Table):
		if self.team:
			query = query.where(table.team == self.team)
		if self.doctype_column:
			query = query.where(table[self.doctype_column].isin(EMAIL_NAMED_DOCTYPES))
		return query


def delete_dependents(doctype: str, names: list[str]):
	"""A raw delete skips what Frappe deletes with a document: child rows, passwords and history."""
	meta = frappe.get_meta(doctype)
	if meta.istable:
		return
	for field in meta.get_table_fields() or []:
		child = str(field.options)
		children = frappe.get_all(child, {"parenttype": doctype, "parent": ("in", names)}, pluck="name")
		if children:
			delete_passwords(child, children)
			frappe.db.delete(child, {"name": ("in", children)})
	delete_passwords(doctype, names)
	if meta.track_changes:
		frappe.db.delete("Version", {"ref_doctype": doctype, "docname": ("in", names)})


def delete_passwords(doctype: str, names: list[str]):
	if frappe.get_meta(doctype).get("fields", {"fieldtype": "Password"}):
		auth = Table("__Auth")
		frappe.qb.from_(auth).delete().where(auth.doctype == doctype).where(auth.name.isin(names)).run()


def get_columns(team: str | None) -> list[Column]:
	"""Deletions first, so that fewer rows are left to reassign."""
	columns = get_link_columns() + list(EMAIL_COLUMNS) + get_own_document_columns() + get_audit_columns(team)
	return sorted(columns, key=lambda column: not column.delete)


# Columns outside Link fields that hold the email
EMAIL_COLUMNS = (
	Column("tabComment", "comment_email", values=(("comment_by", "Deleted User"),)),
	Column("tabEmail Queue Recipient", "recipient", delete=True),
	# User defaults, such as the last team and the dashboard settings
	Column("tabDefaultValue", "parent", delete=True),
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


def get_own_document_columns() -> list[Column]:
	"""Comments, shares, history and permission logs of the User. Only where the lookup is cheap."""
	indexed, sizes = get_indexed_columns(), get_table_sizes()
	columns = []
	for doctype, fieldname, doctype_column in get_dynamic_link_fields():
		table = f"tab{doctype}"
		lookups = {(table, fieldname), (table, doctype_column)}
		cheap = bool(lookups & indexed) or sizes.get(table, 0) < SMALL_DOCUMENT_TABLE_ROWS
		if table in sizes and cheap and has_columns(doctype, fieldname, doctype_column):
			columns.append(Column(table, fieldname, delete=True, doctype_column=doctype_column))
	return columns


def has_columns(doctype: str, *columns: str) -> bool:
	"""Without its type column a Dynamic Link would match rows of every doctype."""
	return all(column and frappe.db.has_column(doctype, column) for column in columns)


def get_dynamic_link_fields() -> list[tuple[str, str, str]]:
	fields = frappe.get_all(
		"DocField",
		{"fieldtype": "Dynamic Link", "parenttype": "DocType"},
		["parent", "fieldname", "options"],
		as_list=True,
	)
	custom = frappe.get_all(
		"Custom Field", {"fieldtype": "Dynamic Link"}, ["dt", "fieldname", "options"], as_list=True
	)
	return [tuple(field) for field in (*fields, *custom)]


def get_audit_columns(team: str | None) -> list[Column]:
	indexed = get_indexed_columns()
	columns = [audit_column(*row, indexed, team) for row in get_audit_column_sizes()]
	return [column for column in columns if column]


def audit_column(table: str, name: str, rows: int, indexed: set, team: str | None) -> Column | None:
	"""Large tables without an index cost a full scan for each user, so they are left out."""
	if (table, name) in indexed or rows < SMALL_TABLE_ROWS:
		return Column(table, name)
	if team and (table, "team") in indexed:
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
		.run()
	)
	return {(table, column) for table, column in rows}


def get_table_sizes() -> dict[str, int]:
	tables = Table("TABLES", schema="information_schema")
	rows = (
		frappe.qb.from_(tables)
		.select(tables.TABLE_NAME, tables.TABLE_ROWS)
		.where(frappe.db.cur_db_name == tables.TABLE_SCHEMA)
		.where(tables.ENGINE == "InnoDB")
		.run()
	)
	return {table: size or 0 for table, size in rows}


def delete_permanently(doctype: str, name: str):
	"""Skip the link check, a scan of every table, and keep no copy in Deleted Document."""
	frappe.delete_doc(doctype, name, force=True, ignore_permissions=True, delete_permanently=True)
	# Frappe logs each deletion as a comment with the name, which is the email or the full name
	subjects = [f"{doctype} {name}", f"{_(doctype)} {name}"]
	frappe.db.delete(
		"Comment", {"comment_type": "Deleted", "reference_doctype": doctype, "subject": ("in", subjects)}
	)
