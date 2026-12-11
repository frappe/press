# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.team.test_team import create_paid_invoice, create_test_team
from press.press.doctype.team_deletion_request.user_erasure import (
	SMALL_TABLE_ROWS,
	Column,
	UserErasure,
	audit_column,
)
from press.press.doctype.user_2fa.test_user_2fa import create_test_user_2fa
from press.press.doctype.user_ssh_key.test_user_ssh_key import create_test_user_ssh_key
from press.utils.deleted_user import DELETED_USER, create_deleted_user


@patch("frappe.db.commit", new=Mock())
class TestUserErasure(FrappeTestCase):
	def setUp(self):
		super().setUp()
		create_deleted_user()
		self.team = create_test_team()
		self.user = self.team.user
		# Test users get every role, and staff accounts are never erased
		frappe.db.set_value("User", self.user, "user_type", "Website User")
		with patch("frappe.sendmail"):
			self.request = self.team.delete(workflow=True)
		self.row = self.request.users_anonymized[0]

	def tearDown(self):
		frappe.db.rollback()

	def test_erasure_gives_owned_and_linked_records_to_the_placeholder_and_deletes_the_user(self):
		frappe.db.set_value("Team", self.team.name, "owner", self.user, update_modified=False)

		UserErasure(self.row, str(self.team.name)).erase()

		self.assertFalse(frappe.db.exists("User", self.user))
		self.assertEqual(frappe.db.get_value("Team", self.team.name, "user"), DELETED_USER)
		self.assertEqual(frappe.db.get_value("Team", self.team.name, "owner"), DELETED_USER)
		self.assertFalse(
			frappe.db.exists("Deleted Document", {"deleted_doctype": "User", "deleted_name": self.user})
		)

	def test_team_scoped_column_leaves_the_rows_of_other_teams(self):
		own = create_paid_invoice(self.team)
		other = create_paid_invoice(create_test_team())
		for invoice in (own, other):
			frappe.db.set_value("Invoice", invoice.name, "owner", self.user, update_modified=False)

		Column("tabInvoice", "owner", team=str(self.team.name)).erase(str(self.user))

		self.assertEqual(frappe.db.get_value("Invoice", own.name, "owner"), DELETED_USER)
		self.assertEqual(frappe.db.get_value("Invoice", other.name, "owner"), self.user)

	def test_erasure_deletes_team_membership_instead_of_reassigning_it(self):
		UserErasure(self.row, str(self.team.name)).erase()

		self.assertFalse(frappe.db.exists("Team Member", {"user": self.user}))
		self.assertFalse(frappe.db.exists("Team Member", {"user": DELETED_USER, "parent": self.team.name}))

	def test_erasure_deletes_ssh_keys_and_unique_two_factor_rows_of_the_user(self):
		create_test_user_ssh_key(self.user)
		create_test_user_2fa(self.user)

		UserErasure(self.row, str(self.team.name)).erase()

		self.assertFalse(frappe.db.exists("User SSH Key", {"user": ("in", [self.user, DELETED_USER])}))
		self.assertFalse(frappe.db.exists("User 2FA", {"user": ("in", [self.user, DELETED_USER])}))

	def test_erasure_replaces_the_email_and_name_on_comments_of_the_user(self):
		comment = self.team.add_comment("Comment", "hello", comment_email=self.user, comment_by="Jane Doe")

		UserErasure(self.row, str(self.team.name)).erase()

		values = frappe.db.get_value("Comment", comment.name, ["comment_email", "comment_by"], as_dict=True)
		self.assertEqual(values, {"comment_email": DELETED_USER, "comment_by": "Deleted User"})

	def test_erasure_saves_progress_so_a_retry_skips_erased_columns(self):
		self.row.erased_columns = json.dumps(["tabTeam.user"])

		UserErasure(self.row, str(self.team.name)).erase()

		self.assertEqual(frappe.db.get_value("Team", self.team.name, "user"), self.user)
		erased = json.loads(frappe.db.get_value(self.row.doctype, self.row.name, "erased_columns"))
		self.assertIn("tabTeam.owner", erased)


class TestAuditColumnChoice(FrappeTestCase):
	def test_indexed_and_small_tables_are_erased_in_full(self):
		indexed = {("tabSite", "owner")}

		self.assertEqual(audit_column("tabSite", "owner", 10**7, indexed, "t1"), Column("tabSite", "owner"))
		self.assertEqual(audit_column("tabBench", "owner", 10, set(), "t1"), Column("tabBench", "owner"))

	def test_large_table_with_a_team_index_is_erased_for_that_team_only(self):
		column = audit_column("tabInvoice", "owner", SMALL_TABLE_ROWS, {("tabInvoice", "team")}, "t1")

		self.assertEqual(column, Column("tabInvoice", "owner", team="t1"))

	def test_large_table_without_an_index_is_left_out(self):
		self.assertIsNone(audit_column("tabAgent Job", "owner", SMALL_TABLE_ROWS, set(), "t1"))
