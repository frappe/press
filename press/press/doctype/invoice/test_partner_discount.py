# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils.data import add_days, today

from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.invoice.invoice import PARTNER_DISCOUNT_NOTE, Invoice
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.team.team import Team
from press.press.doctype.team.test_team import create_test_team


def create_partner_team(partner_status: str) -> Team:
	team = create_test_team()
	frappe.db.set_value(
		"Team",
		team.name,
		{"erpnext_partner": 1, "partner_status": partner_status, "partner_email": team.user},
	)
	return team


def create_invoice_with_site_item(team: Team, discount_percentage: float = 0, **fields) -> Invoice:
	site = create_test_site(team=team.name)
	invoice = frappe.get_doc(
		doctype="Invoice",
		team=team.name,
		period_start=today(),
		period_end=add_days(today(), 10),
		**fields,
	)
	invoice.append(
		"items",
		{
			"document_type": "Site",
			"document_name": site.name,
			"quantity": 1,
			"rate": 1000,
			"discount_percentage": discount_percentage,
		},
	)
	return invoice.insert()


def seed_partner_discount(invoice: Invoice, status: str = "Draft") -> None:
	invoice.items[0].discount_percentage = 10
	invoice.items[0].db_update()
	invoice.db_set({"discount_note": PARTNER_DISCOUNT_NOTE, "status": status})
	invoice.reload()


@patch.object(Invoice, "create_invoice_on_frappeio", new=Mock())
@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestPartnerDiscount(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	@patch.object(Team, "get_partner_level", new=Mock(return_value=("Bronze", 3)))
	def test_active_partner_gets_partner_discount_on_site_items(self):
		team = create_partner_team("Active")

		invoice = create_invoice_with_site_item(team)

		self.assertEqual(invoice.items[0].discount_percentage, 15)
		self.assertEqual(invoice.discount_note, PARTNER_DISCOUNT_NOTE)
		self.assertEqual(invoice.total, 850)

	def test_draft_invoice_drops_partner_discount_after_partner_becomes_inactive(self):
		team = create_partner_team("Inactive")
		invoice = create_invoice_with_site_item(team)
		seed_partner_discount(invoice)

		invoice.save()

		self.assertEqual(invoice.items[0].discount_percentage, 0)
		self.assertIsNone(invoice.discount_note)
		self.assertEqual(invoice.total, 1000)

	def test_unpaid_invoice_keeps_partner_discount_after_partner_becomes_inactive(self):
		team = create_partner_team("Inactive")
		invoice = create_invoice_with_site_item(team)
		seed_partner_discount(invoice, status="Unpaid")

		invoice.save()

		self.assertEqual(invoice.items[0].discount_percentage, 10)
		self.assertEqual(invoice.discount_note, PARTNER_DISCOUNT_NOTE)
		self.assertEqual(invoice.total, 900)

	def test_staff_discount_on_non_partner_team_is_kept(self):
		team = create_test_team()

		invoice = create_invoice_with_site_item(team, discount_percentage=10)
		invoice.save()

		self.assertEqual(invoice.items[0].discount_percentage, 10)
		self.assertEqual(invoice.total, 900)
