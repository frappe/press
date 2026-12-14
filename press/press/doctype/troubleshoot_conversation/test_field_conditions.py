# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import unittest

from press.press.doctype.troubleshoot_conversation.field_conditions import (
	Unsupported,
	holds,
	parse,
	parse_or,
)

# The conditions on support.frappe.io's HD Ticket fields, as get_one returns them
SITE_REQUIRED = (
	"eval:doc.custom_app == 'Frappe Cloud' && doc.custom_reference_module == 'Site' "
	"&& doc.custom_sub_reference_module != 'Creation' "
)
BENCH_SHOWN = "eval:doc.custom_app == 'Frappe Cloud' && doc.custom_reference_module == 'Bench'"
MODULE_REQUIRED = "eval:['ERPNext', 'HRMS', 'Frappe Cloud'].includes(doc.custom_app)"
FRAPPE_CLOUD_SITE = {"custom_app": "Frappe Cloud", "custom_reference_module": "Site"}


class TestFieldConditions(unittest.TestCase):
	def test_site_is_required_for_a_site_ticket_unless_it_is_about_creating_one(self):
		condition = parse(SITE_REQUIRED)

		self.assertTrue(holds(condition, {**FRAPPE_CLOUD_SITE, "custom_sub_reference_module": "Error"}))
		self.assertFalse(holds(condition, {**FRAPPE_CLOUD_SITE, "custom_sub_reference_module": "Creation"}))
		self.assertFalse(
			holds(condition, {"custom_app": "Frappe Cloud", "custom_reference_module": "Billing"})
		)

	def test_bench_is_shown_only_for_a_bench_ticket(self):
		condition = parse(BENCH_SHOWN)

		self.assertFalse(holds(condition, FRAPPE_CLOUD_SITE))
		self.assertTrue(holds(condition, {"custom_app": "Frappe Cloud", "custom_reference_module": "Bench"}))

	def test_includes_reads_a_list_of_values(self):
		condition = parse(MODULE_REQUIRED)

		self.assertTrue(holds(condition, {"custom_app": "Frappe Cloud"}))
		self.assertFalse(holds(condition, {"custom_app": "Raven"}))

	def test_strict_operators_double_quotes_and_literals_parse(self):
		self.assertEqual(
			parse('doc.status_category !== "Open"'), {"all": [{"field": "status_category", "is_not": "Open"}]}
		)
		self.assertFalse(holds(parse("false"), {}))
		self.assertTrue(holds(parse("true"), {}))
		self.assertIsNone(parse(""))

	def test_a_shape_it_does_not_read_falls_back_instead_of_guessing(self):
		with self.assertRaises(Unsupported):
			parse("eval:doc.a == 'x' || doc.b == 'y'")
		self.assertEqual(parse_or("eval:frappe.user.has_role('Agent')", {"never": True}), {"never": True})
