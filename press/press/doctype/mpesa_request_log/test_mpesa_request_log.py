# Copyright (c) 2025, Frappe and Contributors
# See license.txt
from __future__ import annotations

import frappe
from frappe.core.doctype.log_settings.log_settings import LogType
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, now_datetime

from press.press.doctype.mpesa_request_log.mpesa_request_log import MpesaRequestLog


def insert_mpesa_request_log(age_in_days: int, status: str = "Completed") -> str:
	log = frappe.new_doc("Mpesa Request Log")
	log.name = frappe.generate_hash()
	log.request_id = frappe.generate_hash()
	log.status = status
	log.data = frappe.as_json({"MSISDN": "254700000000", "FirstName": "Payer"})
	log.creation = add_days(now_datetime(), -age_in_days)
	log.db_insert()
	return log.name


class TestMpesaRequestLog(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_log_settings_can_clear_mpesa_request_logs(self):
		self.assertTrue(issubclass(MpesaRequestLog, LogType))

	def test_clear_old_logs_deletes_processed_logs_older_than_retention_and_keeps_newer_logs(self):
		old = insert_mpesa_request_log(366)
		recent = insert_mpesa_request_log(364)

		MpesaRequestLog.clear_old_logs(365)

		self.assertFalse(frappe.db.exists("Mpesa Request Log", old))
		self.assertTrue(frappe.db.exists("Mpesa Request Log", recent))

	def test_clear_old_logs_keeps_old_queued_logs_that_still_wait_for_mpesa(self):
		queued = insert_mpesa_request_log(366, status="Queued")

		MpesaRequestLog.clear_old_logs(365)

		self.assertTrue(frappe.db.exists("Mpesa Request Log", queued))
