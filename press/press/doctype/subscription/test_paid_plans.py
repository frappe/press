# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.marketplace.doctype.marketplace_app_plan.test_marketplace_app_plan import (
	create_test_marketplace_app_plan,
)
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.site_plan.test_site_plan import create_test_plan
from press.press.doctype.subscription.subscription import Subscription, paid_plans
from press.press.doctype.team.test_team import create_test_team


def create_marketplace_plan_priced_in(price_inr: float, price_usd: float):
	plan = create_test_marketplace_app_plan()
	frappe.db.set_value(plan.doctype, plan.name, {"price_inr": price_inr, "price_usd": price_usd})
	return plan


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestPaidPlans(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_marketplace_plan_priced_only_in_usd_is_a_paid_plan(self):
		plan = create_marketplace_plan_priced_in(price_inr=0, price_usd=49)

		self.assertIn(plan.name, paid_plans())

	def test_marketplace_plan_priced_only_in_inr_is_a_paid_plan(self):
		plan = create_marketplace_plan_priced_in(price_inr=1000, price_usd=0)

		self.assertIn(plan.name, paid_plans())

	def test_marketplace_plan_with_no_price_is_not_a_paid_plan(self):
		plan = create_marketplace_plan_priced_in(price_inr=0, price_usd=0)

		self.assertNotIn(plan.name, paid_plans())

	def test_usd_team_is_billed_for_site_plan_priced_only_in_usd(self):
		team = create_test_team(country="United States")
		plan = create_test_plan("Site", price_usd=30, price_inr=0)
		site = create_test_site(team=team.name, subscription_plan=plan.name, public_server=True)
		subscription = Subscription(
			"Subscription",
			frappe.db.get_value("Subscription", {"document_type": "Site", "document_name": site.name}),
		)

		self.assertIn(subscription.plan, paid_plans())
		usage_record = subscription.create_usage_record()

		self.assertEqual(usage_record.team, team.name)
		self.assertEqual(usage_record.amount, plan.get_price_for_interval("Daily", "USD"))
		self.assertGreater(usage_record.amount, 0)

	def test_disabled_site_plan_is_paid_only_while_marked_legacy(self):
		plan = create_test_plan("Site", price_usd=5, price_inr=410)
		plan.db_set({"enabled": 0, "legacy_plan": 1})
		self.assertIn(plan.name, paid_plans())

		plan.db_set("legacy_plan", 0)
		self.assertNotIn(plan.name, paid_plans())
