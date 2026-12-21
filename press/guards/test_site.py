# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from press.guards import site
from press.press.doctype.press_role.test_press_role import create_test_site_record
from press.press.doctype.site_plan.test_site_plan import create_test_plan
from press.press.doctype.team.test_team import create_test_team


@site.feature("monitor_access")
def read_monitoring(site: str) -> str:
	return site


class TestSiteFeature(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.plan = create_test_plan("Site").name
		self.site = f"feature-{frappe.generate_hash(length=6)}.example.com"
		create_test_site_record(self.site, self.site.split(".")[0], create_test_team().name)
		frappe.db.set_value("Site", self.site, "plan", self.plan)

	def tearDown(self):
		frappe.db.rollback()

	def test_feature_reads_the_site_from_the_arguments_when_there_is_no_request(self):
		frappe.db.set_value("Site Plan", self.plan, "monitor_access", 1)
		self.assertEqual(read_monitoring(site=self.site), self.site)

	def test_feature_refuses_a_site_whose_plan_does_not_include_it(self):
		with self.assertRaisesRegex(frappe.PermissionError, "Current plan does not support this feature"):
			read_monitoring(site=self.site)
