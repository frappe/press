# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.site.test_site import create_test_site


class TestSecurityIncident(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_team_is_fetched_from_site_and_breaches_are_saved(self):
		site = create_test_site()
		incident = frappe.get_doc(
			{
				"doctype": "Security Incident",
				"site": site.name,
				"compromised_credentials": 1,
				"malicious_script": 1,
			}
		).insert()

		self.assertEqual(incident.team, site.team)
		self.assertTrue(incident.compromised_credentials)
		self.assertTrue(incident.malicious_script)
		self.assertFalse(incident.data_exfiltration)
