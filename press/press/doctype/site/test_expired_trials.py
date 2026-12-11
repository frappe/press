# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# For license information, please see license.txt

from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, today

from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.payment_due_extension.test_payment_due_extension import create_extension
from press.press.doctype.site.expired_trials import (
	sites_active_a_day_after_trial,
	suspend_expired_trial_sites,
)
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.site_plan.test_site_plan import create_test_plan
from press.press.doctype.team.test_team import create_test_team


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
@patch("press.press.doctype.site.site._change_dns_record", new=Mock())
class TestExpiredTrials(FrappeTestCase):
	def setUp(self):
		# The job commits per site; keep the test data inside the test transaction
		self.patches = [patch.object(frappe.db, "commit"), patch.object(frappe.db, "rollback")]
		for p in self.patches:
			p.start()

	def tearDown(self):
		for p in self.patches:
			p.stop()
		frappe.db.rollback()

	def trial_site(self, plan: str | None = None, trial_ended_days_ago: int = 1, team: str | None = None):
		site = create_test_site(team=team or create_test_team().name)
		site.db_set({"plan": plan, "trial_end_date": add_days(today(), -trial_ended_days_ago)})
		return site.name

	def status(self, site: str) -> str:
		return frappe.db.get_value("Site", site, "status")

	def test_site_without_a_plan_is_suspended_the_day_after_its_trial_ends(self):
		site = self.trial_site(plan=None)
		suspend_expired_trial_sites()
		self.assertEqual(self.status(site), "Suspended")
		reason = frappe.db.get_value("Site Activity", {"site": site, "action": "Suspend Site"}, "reason")
		self.assertEqual(reason, "Trial ended")

	def test_site_on_a_trial_plan_is_suspended_after_its_trial_ends(self):
		site = self.trial_site(plan=create_test_plan("Site", is_trial_plan=True).name)
		suspend_expired_trial_sites()
		self.assertEqual(self.status(site), "Suspended")

	def test_site_whose_trial_ends_today_stays_active(self):
		site = self.trial_site(trial_ended_days_ago=0)
		suspend_expired_trial_sites()
		self.assertEqual(self.status(site), "Active")

	def test_site_on_a_paid_plan_stays_active_after_its_trial_date(self):
		site = self.trial_site(plan=create_test_plan("Site", price_usd=10, price_inr=750).name)
		suspend_expired_trial_sites()
		self.assertEqual(self.status(site), "Active")

	def test_site_marked_free_stays_active_after_its_trial_ends(self):
		site = self.trial_site()
		frappe.db.set_value("Site", site, "free", 1)
		suspend_expired_trial_sites()
		self.assertEqual(self.status(site), "Active")

	def test_standby_site_stays_active_after_its_trial_ends(self):
		site = self.trial_site()
		frappe.db.set_value("Site", site, "is_standby", 1)
		suspend_expired_trial_sites()
		self.assertEqual(self.status(site), "Active")

	def test_site_of_a_free_account_team_stays_active_after_its_trial_ends(self):
		site = self.trial_site(team=create_test_team(free_account=True).name)
		suspend_expired_trial_sites()
		self.assertEqual(self.status(site), "Active")

	def test_site_of_the_administrator_team_stays_active_after_its_trial_ends(self):
		if not frappe.db.exists("Team", "Administrator"):
			frappe.db.set_value("Team", create_test_team().name, "name", "Administrator")
		site = self.trial_site(team="Administrator")
		suspend_expired_trial_sites()
		self.assertEqual(self.status(site), "Active")

	def test_broken_site_is_suspended_after_its_trial_ends(self):
		site = self.trial_site()
		frappe.db.set_value("Site", site, "status", "Broken")
		suspend_expired_trial_sites()
		self.assertEqual(self.status(site), "Suspended")

	def test_site_of_a_team_with_a_running_payment_extension_stays_active(self):
		team = create_test_team().name
		create_extension(team)
		site = self.trial_site(team=team)
		suspend_expired_trial_sites()
		self.assertEqual(self.status(site), "Active")

	def test_trial_site_of_an_erpnext_partner_moves_to_the_partner_plan(self):
		create_test_plan("Site", price_usd=10, price_inr=750, plan_name="USD 10")
		team = create_test_team()
		team.db_set("erpnext_partner", 1)
		site = self.trial_site(team=team.name)
		suspend_expired_trial_sites()
		plan, status, trial_end = frappe.db.get_value("Site", site, ["plan", "status", "trial_end_date"])
		self.assertEqual((plan, status, trial_end), ("USD 10", "Active", None))

	def test_trial_site_of_a_paid_by_partner_team_moves_to_the_partner_plan(self):
		create_test_plan("Site", price_usd=10, price_inr=750, plan_name="USD 10")
		team = create_test_team()
		team.db_set("payment_mode", "Paid By Partner")
		site = self.trial_site(team=team.name)
		suspend_expired_trial_sites()
		self.assertEqual(frappe.db.get_value("Site", site, "plan"), "USD 10")

	@patch("press.press.doctype.site.expired_trials.PARTNER_PLAN", "Plan that does not exist")
	@patch("press.press.doctype.site.expired_trials.log_error")
	def test_partner_trial_site_is_suspended_when_the_plan_change_fails(self, log_error):
		team = create_test_team()
		team.db_set("erpnext_partner", 1)
		site = self.trial_site(team=team.name)
		suspend_expired_trial_sites()
		self.assertEqual(self.status(site), "Suspended")
		log_error.assert_called_once_with("Trial Site Plan Change Error", site=site)

	def test_billing_audit_lists_a_site_without_a_plan_two_days_after_its_trial(self):
		missed = self.trial_site(plan=None, trial_ended_days_ago=2)
		due_today = self.trial_site(plan=None, trial_ended_days_ago=1)
		sites = sites_active_a_day_after_trial()
		self.assertIn(missed, sites)
		self.assertNotIn(due_today, sites)
