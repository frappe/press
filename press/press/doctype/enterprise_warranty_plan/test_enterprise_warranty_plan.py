# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.enterprise_warranty_plan.enterprise_warranty_plan import gst_split


def create_test_enterprise_plan(**overrides):
	return frappe.get_doc(
		{
			"doctype": "Enterprise Warranty Plan",
			"__newname": frappe.mock("name"),
			"title": "Enterprise",
			"price_inr": 2400000,
			"price_usd": 25000,
			"max_price_lock_years": 3,
			"coverage": "Bug fixes\nSecurity fixes",
			**overrides,
		}
	).insert()


def create_test_address(state: str) -> str:
	return (
		frappe.get_doc(
			{
				"doctype": "Address",
				"address_title": frappe.mock("name"),
				"address_line1": "12 MG Road",
				"city": "Mumbai",
				"state": state,
				"pincode": "400001",
				"country": "India",
				"gstin": "Not Applicable",
			}
		)
		.insert(ignore_permissions=True)
		.name
	)


class TestEnterpriseWarrantyPlan(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_dashboard_view_is_priced_in_the_team_currency(self):
		plan = create_test_enterprise_plan()

		self.assertEqual(plan.as_dashboard("USD")["yearly_price"], 25000)
		self.assertEqual(plan.as_dashboard("INR")["yearly_price"], 2400000)
		self.assertEqual(plan.as_dashboard("INR")["coverage"], ["Bug fixes", "Security fixes"])
		self.assertEqual(plan.as_dashboard("INR")["price_lock_years"], [1, 2, 3])

	def test_dashboard_view_lists_apps_and_the_servers_and_sites_covered(self):
		plan = create_test_enterprise_plan(
			apps_covered="ERPNext\n\nFrappe HR ", servers_covered="2", sites_covered="Unlimited"
		)
		view = plan.as_dashboard("USD")

		self.assertEqual(view["apps"], ["ERPNext", "Frappe HR"])
		self.assertEqual(view["limits"], ["Up to 2 servers", "Unlimited sites"])

	def test_servers_and_sites_are_optional(self):
		view = create_test_enterprise_plan(sites_covered="1").as_dashboard("USD")

		self.assertEqual(view["limits"], ["Up to 1 site"])
		self.assertEqual(view["apps"], ["All core apps built by Frappe"])

	def test_servers_and_sites_are_stored_as_typed_cleanly(self):
		plan = create_test_enterprise_plan(servers_covered="  unlimited ", sites_covered=" 05")

		self.assertEqual((plan.servers_covered, plan.sites_covered), ("Unlimited", "5"))
		self.assertEqual(plan.as_dashboard("USD")["limits"], ["Unlimited servers", "Up to 5 sites"])

	def test_values_saved_before_cleaning_still_show(self):
		plan = create_test_enterprise_plan()
		plan.db_set({"servers_covered": " unlimited", "sites_covered": "lots"})

		self.assertEqual(plan.as_dashboard("USD")["limits"], ["Unlimited servers"])

	def test_servers_covered_must_be_a_number_or_unlimited(self):
		for value in ("0", "00", "-1", "two", "5 servers", "²"):
			with self.assertRaisesRegex(frappe.ValidationError, "must be a number above 0, or Unlimited"):
				create_test_enterprise_plan(servers_covered=value)

	def test_dashboard_view_charges_gst_on_inr_but_not_when_paid_with_credits(self):
		frappe.db.set_single_value("Press Settings", "gst_percentage", 0.18)
		view = create_test_enterprise_plan().as_dashboard("INR")

		self.assertEqual(view["amount_due"], {"amount": 2400000, "gst": 432000, "total": 2832000})
		self.assertEqual(view["amount_due_with_credits"], {"amount": 2400000, "gst": 0, "total": 2400000})

	def test_gst_split_compares_the_billing_state_with_the_home_state(self):
		frappe.db.set_single_value("Press Settings", "gst_home_state", " maharashtra ")
		mumbai = create_test_address("Maharashtra")
		bengaluru = create_test_address("Karnataka")

		self.assertEqual(gst_split(mumbai), "intra_state")
		self.assertEqual(gst_split(bengaluru), "inter_state")
		self.assertIsNone(gst_split(None))

		frappe.db.set_single_value("Press Settings", "gst_home_state", None)
		self.assertIsNone(gst_split(mumbai))

	def test_plan_without_a_price_lock_period_is_rejected(self):
		with self.assertRaisesRegex(frappe.ValidationError, "at least 1 year"):
			create_test_enterprise_plan(max_price_lock_years=0)
