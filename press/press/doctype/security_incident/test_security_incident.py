# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.site.test_site import create_test_site


def create_incident(site, **kwargs):
	return frappe.get_doc({"doctype": "Security Incident", "site": site, **kwargs}).insert()


class TestSecurityIncident(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_team_is_fetched_and_single_breaches_are_saved(self):
		site = create_test_site()
		doc = create_incident(site.name, site_database_scanned=1, api_key_created=1)

		self.assertEqual(doc.name, site.name)
		self.assertEqual(doc.team, site.team)
		self.assertTrue(doc.site_database_scanned)
		self.assertTrue(doc.api_key_created)
		self.assertFalse(doc.database_dumped)
		self.assertEqual(doc.status, "Uncommunicated")
		self.assertFalse(doc.notified_on)

	def test_notified_on_is_set_when_status_leaves_uncommunicated(self):
		doc = create_incident(create_test_site().name)
		doc.status = "Awaiting Acknowledgement"
		doc.save()

		self.assertEqual(str(doc.notified_on), frappe.utils.today())

	def test_one_record_per_site(self):
		site = create_test_site()
		create_incident(site.name)

		with self.assertRaises(frappe.DuplicateEntryError):
			create_incident(site.name)

	def test_last_seen_before_first_seen_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			create_incident(
				create_test_site().name,
				first_seen="2026-12-23 22:00:00",
				last_seen="2026-12-23 18:00:00",
			)
