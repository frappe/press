# Copyright (c) 2025, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils.data import add_days, add_months, get_first_day, get_last_day, today

from press.patches.v0_8_0.settle_payment_due_extensions import execute as settle_payment_due_extensions
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.invoice.invoice import Invoice
from press.press.doctype.payment_due_extension.payment_due_extension import (
	PaymentDueExtension,
	remove_payment_due_extension,
	running_extension,
)
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.site_plan.test_site_plan import create_test_plan
from press.press.doctype.team.suspend_sites import get_teams_with_unpaid_invoices
from press.press.doctype.team.test_team import create_test_team


def create_extension(team: str, days: int = 5) -> PaymentDueExtension:
	extension = frappe.get_doc(
		doctype="Payment Due Extension",
		team=team,
		extension_date=add_days(today(), days),
		reason="Customer asked for more time",
	).insert()
	extension.submit()
	return extension


def end_extension(extension: PaymentDueExtension, status: str | None = "Active"):
	extension.db_set({"extension_date": add_days(today(), -1), "status": status})


def create_unpaid_invoice(team: str, months_ago: int = 1) -> Invoice:
	last_month = add_months(today(), -months_ago)
	invoice = frappe.get_doc(
		doctype="Invoice",
		team=team,
		type="Subscription",
		period_start=get_first_day(last_month),
		period_end=get_last_day(last_month),
	).insert()
	invoice.db_set("status", "Unpaid")
	return invoice


@patch.object(Invoice, "create_invoice_on_frappeio", new=Mock())
@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestPaymentDueExtension(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_team()

	def tearDown(self):
		frappe.db.rollback()

	def team_flag(self) -> int:
		return frappe.db.get_value("Team", self.team.name, "extend_payment_due_suspension")

	def test_submitted_extension_is_active_and_running(self):
		extension = create_extension(self.team.name)

		self.assertEqual(extension.status, "Active")
		self.assertEqual(running_extension(self.team.name), extension.name)
		self.assertTrue(self.team_flag())

	def test_cancelled_extension_is_cancelled_and_no_longer_running(self):
		extension = create_extension(self.team.name)

		extension.cancel()

		self.assertEqual(frappe.db.get_value(extension.doctype, extension.name, "status"), "Cancelled")
		self.assertIsNone(running_extension(self.team.name))
		self.assertFalse(self.team_flag())

	def test_paying_the_last_unpaid_invoice_marks_the_extension_paid(self):
		invoice = create_unpaid_invoice(self.team.name)
		extension = create_extension(self.team.name)

		invoice.db_set("status", "Paid")
		invoice.unsuspend_sites_if_applicable()

		self.assertEqual(frappe.db.get_value(extension.doctype, extension.name, "status"), "Paid")
		self.assertIsNone(running_extension(self.team.name))
		self.assertFalse(self.team_flag())

	def test_paying_one_of_two_unpaid_invoices_keeps_the_extension_active(self):
		invoice = create_unpaid_invoice(self.team.name)
		create_unpaid_invoice(self.team.name, months_ago=2)
		extension = create_extension(self.team.name)

		invoice.db_set("status", "Paid")
		invoice.unsuspend_sites_if_applicable()

		self.assertEqual(frappe.db.get_value(extension.doctype, extension.name, "status"), "Active")
		self.assertTrue(self.team_flag())

	def test_ended_extension_with_money_owed_expires(self):
		create_unpaid_invoice(self.team.name)
		extension = create_extension(self.team.name)
		end_extension(extension)

		remove_payment_due_extension()

		self.assertEqual(frappe.db.get_value(extension.doctype, extension.name, "status"), "Expired")
		self.assertFalse(self.team_flag())

	def test_ended_extension_with_nothing_owed_is_paid(self):
		extension = create_extension(self.team.name)
		end_extension(extension)

		remove_payment_due_extension()

		self.assertEqual(frappe.db.get_value(extension.doctype, extension.name, "status"), "Paid")

	def test_ended_extension_stuck_in_draft_or_without_status_is_closed(self):
		create_unpaid_invoice(self.team.name)
		stuck_in_draft = create_extension(self.team.name)
		end_extension(stuck_in_draft, status="Draft")
		without_status = create_extension(self.team.name)
		end_extension(without_status, status=None)

		remove_payment_due_extension()

		for extension in (stuck_in_draft, without_status):
			self.assertEqual(frappe.db.get_value(extension.doctype, extension.name, "status"), "Expired")

	def test_suspension_skips_a_team_only_while_its_extension_runs(self):
		plan = create_test_plan("Site", price_usd=10, price_inr=750)
		create_test_site(team=self.team.name, subscription_plan=plan.name, public_server=True)
		create_unpaid_invoice(self.team.name)
		extension = create_extension(self.team.name)

		self.assertNotIn(self.team.name, teams_to_suspend())

		end_extension(extension)
		self.assertIn(self.team.name, teams_to_suspend())

	def test_patch_activates_running_and_cancels_cancelled_extensions_without_status(self):
		cancelled = create_extension(self.team.name)
		cancelled.cancel()
		cancelled.db_set("status", None)
		running = create_extension(self.team.name)
		running.db_set("status", None)
		frappe.db.set_value("Team", self.team.name, "extend_payment_due_suspension", 0)

		settle_payment_due_extensions()

		self.assertEqual(frappe.db.get_value(running.doctype, running.name, "status"), "Active")
		self.assertEqual(frappe.db.get_value(cancelled.doctype, cancelled.name, "status"), "Cancelled")
		self.assertTrue(self.team_flag())

	def test_patch_unticks_the_flag_of_a_team_without_a_running_extension(self):
		frappe.db.set_value("Team", self.team.name, "extend_payment_due_suspension", 1)

		settle_payment_due_extensions()

		self.assertFalse(self.team_flag())


def teams_to_suspend() -> list[str]:
	return [row.team for row in get_teams_with_unpaid_invoices()]
