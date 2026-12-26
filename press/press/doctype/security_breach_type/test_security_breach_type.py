# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.security_breach_type.security_breach_type import (
	DECEMBER_2026_BREACH_TYPES,
	create_december_2026_breach_types,
)


class TestSecurityBreachType(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_december_2026_breach_types_are_created_once(self):
		create_december_2026_breach_types()
		create_december_2026_breach_types()

		for breach_type, category, _definition in DECEMBER_2026_BREACH_TYPES:
			self.assertEqual(frappe.db.get_value("Security Breach Type", breach_type, "category"), category)
		self.assertEqual(frappe.db.count("Security Breach Type"), len(DECEMBER_2026_BREACH_TYPES))
