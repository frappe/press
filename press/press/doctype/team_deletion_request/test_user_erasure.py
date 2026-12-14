# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json
from unittest.mock import Mock, patch

import frappe
from frappe.query_builder import Table
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.team.test_team import create_paid_invoice, create_test_team
from press.press.doctype.team_deletion_request.user_erasure import (
	SMALL_TABLE_ROWS,
	Column,
	UserErasure,
	audit_column,
)
from press.press.doctype.user_2fa.test_user_2fa import create_test_user_2fa
from press.press.doctype.user_2fa.user_2fa import User2FA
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

	@patch("press.press.doctype.team_deletion_request.user_erasure.SLOW_COLUMN_SECONDS", new=0)
	def test_erasure_records_the_duration_and_rows_of_a_slow_column(self):
		UserErasure(self.row, str(self.team.name)).erase()

		filters = {"parent": self.request.name, "step": "erase_users: tabTeam.user"}
		timing = frappe.db.get_value("Team Deletion Step Timing", filters, ["duration", "rows"], as_dict=True)
		self.assertGreaterEqual(timing.duration, 0)
		self.assertEqual(timing.rows, 1)

	@patch("press.press.doctype.team_deletion_request.timing.monotonic", new=Mock(return_value=0.0))
	def test_erasure_records_no_duration_for_a_fast_column(self):
		UserErasure(self.row, str(self.team.name)).erase()

		filters = {"parent": self.request.name, "step": ("like", "erase_users: %")}
		self.assertFalse(frappe.db.exists("Team Deletion Step Timing", filters))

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

	def test_erasure_leaves_no_copy_of_the_notification_settings_named_by_the_email(self):
		# Frappe sets `user` to whoever creates the settings, not to the user they belong to
		if not frappe.db.exists("Notification Settings", self.user):
			frappe.get_doc({"doctype": "Notification Settings", "name": self.user}).insert()
		invitee = create_test_team().user
		frappe.db.set_value("Notification Settings", invitee, "user", self.user)

		UserErasure(self.row, str(self.team.name)).erase()

		self.assertFalse(frappe.db.exists("Notification Settings", self.user))
		self.assertTrue(frappe.db.exists("Notification Settings", invitee))
		self.assertFalse(frappe.db.exists("Deleted Document", {"deleted_name": self.user}))

	def test_erasure_deletes_records_about_the_user_and_the_logs_of_its_deletion(self):
		comment = {"doctype": "Comment", "comment_type": "Info", "content": "hi"}
		comment |= {"reference_doctype": "User", "reference_name": self.user}
		frappe.get_doc(comment).insert(ignore_permissions=True)
		frappe.defaults.set_user_default("e2e_key", "1", user=self.user)
		group = frappe.get_doc({"doctype": "Email Group", "title": frappe.generate_hash()}).insert()
		frappe.get_doc(
			{"doctype": "Email Group Member", "email_group": group.name, "email": self.user}
		).insert()

		UserErasure(self.row, str(self.team.name)).erase()

		self.assertFalse(frappe.db.exists("Comment", {"reference_name": self.user}))
		self.assertFalse(frappe.db.exists("Comment", {"subject": ("like", f"%{self.user}%")}))
		self.assertFalse(frappe.db.exists("DefaultValue", {"parent": self.user}))
		self.assertFalse(frappe.db.exists("Permission Log", {"for_document": self.user}))
		self.assertFalse(frappe.db.exists("Email Group Member", {"email": self.user}))

	def test_erasure_deletes_oauth_credentials_instead_of_giving_them_to_the_placeholder(self):
		token = frappe.generate_hash(length=24)
		code = frappe.generate_hash(length=24)
		frappe.get_doc(
			{"doctype": "OAuth Bearer Token", "user": self.user, "access_token": token}
		).db_insert()
		frappe.get_doc(
			{"doctype": "OAuth Authorization Code", "user": self.user, "authorization_code": code}
		).db_insert()

		UserErasure(self.row, str(self.team.name)).erase()

		self.assertFalse(frappe.db.exists("OAuth Bearer Token", token))
		self.assertFalse(frappe.db.exists("OAuth Authorization Code", code))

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

	def test_erasure_deletes_the_two_factor_secret_recovery_codes_and_history(self):
		two_factor = create_test_user_2fa(self.user)
		for code in User2FA.generate_recovery_codes():
			two_factor.append("recovery_codes", {"code": code})
		two_factor.save(ignore_permissions=True)
		codes = [str(row.name) for row in two_factor.recovery_codes]
		auth = Table("__Auth")
		passwords = frappe.qb.from_(auth).select(auth.name).where(auth.name.isin([self.user, *codes]))
		self.assertTrue(passwords.run())

		UserErasure(self.row, str(self.team.name)).erase()

		self.assertFalse(passwords.run())
		self.assertFalse(frappe.db.exists("User 2FA Recovery Code", {"name": ("in", codes)}))
		self.assertFalse(frappe.db.exists("Version", {"ref_doctype": "User 2FA", "docname": self.user}))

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
