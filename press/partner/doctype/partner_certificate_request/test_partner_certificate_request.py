# Copyright (c) 2025, Frappe and Contributors
# See license.txt

import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.team.test_team import create_test_press_admin_team

CONNECTION = (
	"press.partner.doctype.partner_certificate_request.partner_certificate_request.get_school_connection"
)


class TestPartnerCertificateRequest(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.addCleanup(frappe.db.rollback)
		self.team = create_test_press_admin_team()
		self.team.db_set("company_name", "Partner Company")

	def request(self, school_url: str | None = "https://school.example.com"):
		frappe.db.set_single_value("Press Settings", "school_url", school_url)
		return frappe.get_doc(
			doctype="Partner Certificate Request",
			partner_team=self.team.name,
			partner_member_email=self.team.user,
			course="erpnext-distribution",
		).insert(ignore_permissions=True)

	@patch(CONNECTION)
	def test_school_gets_the_member_and_the_company_of_the_team(self, connection):
		self.request()
		method, arguments = connection.return_value.post_api.call_args.args
		self.assertEqual(method, "add_partner_to_evaluation_batch")
		member = json.loads(arguments["data"])
		self.assertEqual(member["partner"], "Partner Company")
		self.assertEqual(member["email"], self.team.user)
		self.assertEqual(member["course"], "erpnext-distribution")

	@patch(CONNECTION)
	def test_request_fails_when_school_does_not_accept_it(self, connection):
		connection.return_value.post_api.side_effect = Exception("refused")
		with self.assertRaisesRegex(frappe.ValidationError, "could not schedule"):
			self.request()

	@patch(CONNECTION)
	def test_site_without_school_only_saves_the_request(self, connection):
		self.request(school_url=None)
		connection.assert_not_called()
