# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from press.utils.deleted_user import DELETED_USER, create_deleted_user


class TestDeletedUser(FrappeTestCase):
	def setUp(self):
		super().setUp()
		create_deleted_user()

	def tearDown(self):
		frappe.db.rollback()

	def test_placeholder_user_is_created_once_disabled_and_without_roles(self):
		create_deleted_user()
		user = frappe.get_doc("User", DELETED_USER)
		self.assertEqual(user.enabled, 0)
		self.assertEqual(user.roles, [])
		self.assertEqual(frappe.db.count("User", {"name": DELETED_USER}), 1)

	def test_placeholder_user_cannot_be_enabled(self):
		user = frappe.get_doc("User", DELETED_USER)
		user.enabled = 1
		with self.assertRaisesRegex(frappe.ValidationError, "cannot sign in or have roles"):
			user.save(ignore_permissions=True)

	def test_placeholder_user_cannot_get_a_role(self):
		user = frappe.get_doc("User", DELETED_USER)
		with self.assertRaisesRegex(frappe.ValidationError, "cannot sign in or have roles"):
			user.add_roles("Press User")

	def test_placeholder_user_cannot_be_deleted(self):
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be deleted"):
			frappe.delete_doc("User", DELETED_USER, ignore_permissions=True)
		self.assertTrue(frappe.db.exists("User", DELETED_USER))
