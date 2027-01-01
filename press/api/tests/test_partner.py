# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from contextlib import contextmanager
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.api.partner import get_lead_owners, remove_partner
from press.press.doctype.team.test_team import create_test_press_admin_team, create_test_team


class TestLeadOwners(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		self.other_team = create_test_press_admin_team()
		self.create_lead(self.team)
		self.create_lead(self.other_team)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def create_lead(self, team):
		frappe.get_doc(
			{
				"doctype": "Partner Lead",
				"lead_name": "Test Lead",
				"partner_team": team.name,
				"lead_owner": team.user,
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)

	@contextmanager
	def as_partner(self):
		frappe.set_user(self.team.user)
		frappe.local.request = frappe._dict(method="POST", headers={"X-Press-Team": self.team.name})
		try:
			yield
		finally:
			del frappe.local.request
			frappe.set_user("Administrator")

	def owners(self, **kwargs) -> set[str]:
		return {owner["value"] for owner in get_lead_owners(**kwargs)}

	def test_partner_sees_only_owners_of_their_own_teams_leads(self):
		with self.as_partner():
			self.assertEqual(self.owners(), {self.team.user})

	def test_partner_cannot_request_owners_of_all_teams(self):
		with self.as_partner(), patch.object(frappe.local, "system_user", return_value=False):
			self.assertEqual(self.owners(all_teams=True), {self.team.user})

	def test_staff_can_request_owners_of_all_teams(self):
		with patch.object(frappe.local, "system_user", return_value=True):
			self.assertLessEqual({self.team.user, self.other_team.user}, self.owners(all_teams=True))


class TestRemovePartner(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.partner = create_test_team()
		frappe.db.set_value(
			"Team", self.partner.name, {"erpnext_partner": 1, "partner_email": self.partner.user}
		)
		self.customer = create_test_press_admin_team()
		self.customer.partner_email = self.partner.user
		self.customer.partnership_date = "2026-01-01"
		self.customer.append("team_members", {"user": self.partner.user})
		self.customer.save()
		sendmail = patch("frappe.sendmail")
		self.sendmail: Mock = sendmail.start()
		self.addCleanup(sendmail.stop)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def remove_partner_as_customer(self):
		frappe.set_user(self.customer.user)
		frappe.local.request = frappe._dict(method="POST", headers={"X-Press-Team": self.customer.name})
		try:
			remove_partner()
		finally:
			del frappe.local.request
			frappe.set_user("Administrator")

	def test_unlinking_the_partner_sends_the_partner_removed_email_to_the_partner(self):
		self.remove_partner_as_customer()
		self.sendmail.assert_called_once()
		email = self.sendmail.call_args.kwargs
		self.assertEqual(email["recipients"], self.partner.user)
		self.assertEqual(email["template"], "partner_removed")
		self.assertEqual(email["args"]["customer_email"], self.customer.user)

	def test_partner_removed_email_renders_with_the_arguments_it_is_sent(self):
		self.remove_partner_as_customer()
		email = self.sendmail.call_args.kwargs
		html = frappe.render_template(f"templates/emails/{email['template']}.html", email["args"])
		self.assertIn(f"{self.customer.billing_name} ({self.customer.user}) unlinked your partner account", html)
		self.assertIn("no longer have access to their sites and servers", html)

	def test_unlinking_the_partner_removes_the_partner_member_partner_email_and_partnership_date(self):
		self.remove_partner_as_customer()
		self.customer.reload()
		self.assertFalse(self.customer.partner_email)
		self.assertIsNone(self.customer.partnership_date)
		self.assertNotIn(self.partner.user, [member.user for member in self.customer.team_members])

	def test_paid_by_partner_team_cannot_unlink_and_no_email_is_sent(self):
		frappe.db.set_value("Team", self.customer.name, "payment_mode", "Paid By Partner")
		with self.assertRaisesRegex(frappe.ValidationError, "change the payment mode"):
			self.remove_partner_as_customer()
		self.assertEqual(frappe.db.get_value("Team", self.customer.name, "partner_email"), self.partner.user)
		self.sendmail.assert_not_called()

	def test_team_without_a_partner_sends_no_email(self):
		frappe.db.set_value("Team", self.customer.name, "partner_email", "")
		self.remove_partner_as_customer()
		self.sendmail.assert_not_called()

	def test_partner_who_is_not_a_team_member_is_still_emailed(self):
		self.customer.team_members = [m for m in self.customer.team_members if m.user != self.partner.user]
		self.customer.save()
		self.remove_partner_as_customer()
		self.assertFalse(frappe.db.get_value("Team", self.customer.name, "partner_email"))
		self.assertEqual(self.sendmail.call_args.kwargs["recipients"], self.partner.user)

	def test_unlinking_a_partner_whose_team_is_gone_still_unlinks_and_emails_by_address(self):
		frappe.db.set_value("Team", self.partner.name, "erpnext_partner", 0)
		self.remove_partner_as_customer()
		self.assertFalse(frappe.db.get_value("Team", self.customer.name, "partner_email"))
		self.assertEqual(self.sendmail.call_args.kwargs["args"]["partner_name"], self.partner.user)

	def test_email_names_the_customer_by_their_billing_name(self):
		frappe.db.set_value("Team", self.customer.name, "billing_name", "Acme Customer Ltd")
		self.remove_partner_as_customer()
		self.assertEqual(self.sendmail.call_args.kwargs["args"]["customer_name"], "Acme Customer Ltd")

	def test_relinking_after_unlink_sets_a_fresh_partnership_date(self):
		self.remove_partner_as_customer()
		request = frappe.get_doc(
			{
				"doctype": "Partner Approval Request",
				"partner": self.partner.name,
				"requested_by": self.customer.name,
				"status": "Pending",
				"approved_by_partner": 1,
				"approved_by_frappe": 1,
			}
		).insert(ignore_permissions=True)
		customer = frappe.db.get_value(
			"Team", self.customer.name, ["partner_email", "partnership_date"], as_dict=True
		)
		self.assertEqual(customer.partner_email, self.partner.user)
		self.assertEqual(customer.partnership_date, frappe.utils.getdate(request.creation))
