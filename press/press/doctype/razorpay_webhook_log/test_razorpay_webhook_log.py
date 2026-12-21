# Copyright (c) 2022, Frappe and Contributors
# See license.txt
from __future__ import annotations

import frappe
from frappe.core.doctype.log_settings.log_settings import LogType
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, now_datetime

from press.press.doctype.razorpay_webhook_log.razorpay_webhook_log import RazorpayWebhookLog


def insert_razorpay_webhook_log(age_in_days: int) -> str:
	"""Skips after_insert, which needs a Razorpay Payment Record."""
	log = frappe.new_doc("Razorpay Webhook Log")
	log.name = frappe.generate_hash()
	log.event = "order.paid"
	log.payload = frappe.as_json({"email": "payer@example.com", "vpa": "payer@upi"})
	log.creation = add_days(now_datetime(), -age_in_days)
	log.db_insert()
	return log.name


class TestRazorpayWebhookLog(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_log_settings_can_clear_razorpay_webhook_logs(self):
		self.assertTrue(issubclass(RazorpayWebhookLog, LogType))

	def test_clear_old_logs_deletes_logs_older_than_retention_and_keeps_newer_logs(self):
		old = insert_razorpay_webhook_log(366)
		recent = insert_razorpay_webhook_log(364)

		RazorpayWebhookLog.clear_old_logs(365)

		self.assertFalse(frappe.db.exists("Razorpay Webhook Log", old))
		self.assertTrue(frappe.db.exists("Razorpay Webhook Log", recent))
