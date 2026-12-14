# Copyright (c) 2021, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.invoice.invoice import Invoice
from press.press.doctype.payment_due_extension.test_payment_due_extension import (
	create_extension,
	create_unpaid_invoice,
)
from press.press.doctype.team.test_team import create_test_team


def stripe_payment_succeeded(invoice: Invoice):
	return frappe.get_doc(
		doctype="Stripe Payment Event",
		invoice=invoice.name,
		team=invoice.team,
		event_type="Succeeded",
		payment_status="Paid",
		stripe_invoice_object=frappe.as_json(
			{
				"status_transitions": {"paid_at": 1764460800},
				"amount_paid": 1000,
				"hosted_invoice_url": "https://invoice.stripe.com/i/test",
			}
		),
	).insert()


@patch.object(Invoice, "create_invoice_on_frappeio", new=Mock())
@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestStripePaymentEvent(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_stripe_payment_of_the_last_unpaid_invoice_marks_the_running_extension_paid(self):
		team = create_test_team()
		invoice = create_unpaid_invoice(team.name)
		extension = create_extension(team.name)

		stripe_payment_succeeded(invoice)

		self.assertEqual(frappe.db.get_value("Invoice", invoice.name, "status"), "Paid")
		self.assertEqual(frappe.db.get_value(extension.doctype, extension.name, "status"), "Paid")
		self.assertFalse(frappe.db.get_value("Team", team.name, "extend_payment_due_suspension"))
