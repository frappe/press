# Copyright (c) 2020, Frappe and Contributors
# See license.txt
from __future__ import annotations

import frappe
from frappe.core.doctype.log_settings.log_settings import LogType
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, now_datetime

from press.press.doctype.stripe_webhook_log.stripe_webhook_log import StripeWebhookLog


def insert_invoice(status: str) -> str:
	"""Only the status matters to the log retention, so skip the validation of a full invoice."""
	invoice = frappe.new_doc("Invoice")
	invoice.name = frappe.generate_hash()
	invoice.status = status
	invoice.db_insert()
	return invoice.name


def insert_stripe_webhook_log(age_in_days: int, invoice: str | None = None) -> str:
	"""Skips before_insert, which parses a real Stripe event."""
	log = frappe.new_doc("Stripe Webhook Log")
	log.name = frappe.generate_hash()
	log.event_type = "payment_intent.payment_failed"
	log.payload = frappe.as_json({"data": {"object": {"billing_details": {"email": "payer@example.com"}}}})
	log.invoice = invoice
	log.creation = add_days(now_datetime(), -age_in_days)
	log.db_insert()
	return log.name


class TestStripeWebhookLog(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_log_settings_can_clear_stripe_webhook_logs(self):
		self.assertTrue(issubclass(StripeWebhookLog, LogType))

	def test_clear_old_logs_deletes_logs_older_than_retention_and_keeps_newer_logs(self):
		old = insert_stripe_webhook_log(366)
		recent = insert_stripe_webhook_log(364)

		StripeWebhookLog.clear_old_logs(365)

		self.assertFalse(frappe.db.exists("Stripe Webhook Log", old))
		self.assertTrue(frappe.db.exists("Stripe Webhook Log", recent))

	def test_clear_old_logs_deletes_old_logs_of_paid_invoices(self):
		old = insert_stripe_webhook_log(366, insert_invoice("Paid"))

		StripeWebhookLog.clear_old_logs(365)

		self.assertFalse(frappe.db.exists("Stripe Webhook Log", old))

	def test_clear_old_logs_keeps_old_logs_of_unpaid_invoices_for_the_failed_payment_message(self):
		old = insert_stripe_webhook_log(366, insert_invoice("Unpaid"))

		StripeWebhookLog.clear_old_logs(365)

		self.assertTrue(frappe.db.exists("Stripe Webhook Log", old))
