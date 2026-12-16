# Copyright (c) 2021, Frappe and Contributors
# See license.txt

from __future__ import annotations

import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.account_request.account_request import AccountRequest


def create_test_account_request(
	subdomain: str,
	email: str | None = None,
	erpnext: bool = True,
	creation=None,
	saas: bool = False,
	saas_app: str | None = None,
	product_trial: str | None = None,
):
	creation = creation or frappe.utils.now_datetime()
	email = email or frappe.mock("email")
	with patch.object(AccountRequest, "send_verification_email"):
		account_request = frappe.get_doc(
			{
				"doctype": "Account Request",
				"subdomain": subdomain,
				"email": email,
				"erpnext": erpnext,
				"saas": saas,
				"saas_app": saas_app,
				"product_trial": product_trial,
				"otp": "",
			}
		).insert(ignore_if_duplicate=True)
		account_request.db_set("creation", creation)
		account_request.reload()
		return account_request


class TestAccountRequest(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_bare(self):
		account_request = frappe.get_doc(
			{
				"doctype": "Account Request",
				"email": frappe.mock("email"),
			}
		)

		self.assertIsNotNone(account_request.insert())

	@patch("press.utils.disposable_emails.domains")
	def test_temporary_email_provider(self, domains):
		frappe.db.set_value("Press Settings", "Press Settings", "disallow_disposable_emails", 1)
		domain = frappe.mock("domain_name")
		domains.return_value = [domain]

		account_request = frappe.get_doc(
			{
				"doctype": "Account Request",
				"email": "hello@" + domain,
			}
		)

		with self.assertRaises(frappe.ValidationError):
			account_request.insert()
			domains.assert_called_once()

	def test_account_request_keeps_country_and_timezone_but_not_the_precise_location_or_isp(self):
		lookup = {
			"country": "India",
			"countryCode": "IN",
			"regionName": "Kerala",
			"continent": "Asia",
			"timezone": "Asia/Kolkata",
			"mobile": False,
			"city": "Kochi",
			"zip": "682001",
			"lat": 9.9312,
			"lon": 76.2673,
			"isp": "Example ISP",
			"as": "AS64500 Example",
			"query": "192.0.2.1",
		}
		with patch.object(AccountRequest, "get_country_info", return_value=lookup):
			account_request = frappe.get_doc(
				{"doctype": "Account Request", "email": frappe.mock("email")}
			).insert()

		stored = frappe.parse_json(account_request.get("geo_location"))
		self.assertEqual(
			set(stored), {"country", "countryCode", "regionName", "continent", "timezone", "mobile"}
		)
		self.assertEqual(account_request.get("state"), "Kerala")
		self.assertEqual(account_request.get("country"), "India")

	def test_patch_removes_the_precise_location_from_old_account_requests_and_keeps_the_rest(self):
		from press.patches.v0_8_0 import minimize_account_request_geo_location as patch_module

		old = frappe.get_doc({"doctype": "Account Request", "email": frappe.mock("email")}).insert()
		full = {
			"country": "India",
			"timezone": "Asia/Kolkata",
			"lat": 9.93,
			"lon": 76.26,
			"isp": "Example ISP",
		}
		old.db_set("geo_location", json.dumps(full), update_modified=False)

		# The patch commits each batch, which would keep this test's rows
		with patch.object(frappe.db, "commit"):
			patch_module.execute()

		stored = frappe.parse_json(frappe.db.get_value("Account Request", old.name, "geo_location"))
		self.assertEqual(stored, {"country": "India", "timezone": "Asia/Kolkata"})
