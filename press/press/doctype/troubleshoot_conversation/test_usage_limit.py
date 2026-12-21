# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_months, now_datetime

from press.press.doctype.press_role.test_press_role import create_test_site_record
from press.press.doctype.site_plan.test_site_plan import create_test_plan
from press.press.doctype.subscription.test_subscription import create_test_subscription
from press.press.doctype.team.test_team import create_test_team, subscribe_to_server_plan
from press.press.doctype.troubleshoot_conversation import usage_limit
from press.press.doctype.troubleshoot_settings.test_troubleshoot_settings import configure_settings


def subscribe_to_site_plan(team: str, price_usd: float, is_trial_plan: bool = False):
	site = f"usage-{frappe.generate_hash(length=6)}.example.com"
	create_test_site_record(site, site.split(".")[0], team)
	plan = create_test_plan("Site", price_usd=price_usd, is_trial_plan=is_trial_plan)
	# On the plan already, so the subscription doesn't save the bare site and check its links
	frappe.db.set_value("Site", site, "plan", plan.name)
	create_test_subscription(site, plan.name, team)


def add_reply(team: str, cost: float, months_ago: int = 0):
	"""Store a model reply that cost `cost` USD, in a new conversation of the team."""
	conversation = frappe.get_doc(
		{"doctype": "Troubleshoot Conversation", "team": team, "user": "Administrator", "provider": "OpenAI"}
	).insert(ignore_permissions=True)
	message = frappe.get_doc(
		{
			"doctype": "Troubleshoot Message",
			"conversation": conversation.name,
			"role": "assistant",
			"message": json.dumps({"role": "assistant", "content": "It's the database."}),
			"cost": cost,
		}
	).insert(ignore_permissions=True)
	if months_ago:
		message.db_set("creation", add_months(now_datetime(), -months_ago))


class TestUsageLimit(FrappeTestCase):
	def setUp(self):
		super().setUp()
		configure_settings(monthly_limit_percent=10)
		self.team = create_test_team()

	def tearDown(self):
		frappe.db.rollback()
		frappe.clear_document_cache("Troubleshoot Settings", "Troubleshoot Settings")

	def test_limit_is_the_set_share_of_paid_site_and_server_plans_without_trial_plans(self):
		subscribe_to_site_plan(self.team.name, 10)
		subscribe_to_site_plan(self.team.name, 25, is_trial_plan=True)
		subscribe_to_server_plan(self.team, 40)

		self.assertAlmostEqual(usage_limit.monthly_limit(self.team.name), 5.0)

	def test_spend_counts_only_this_months_replies_of_the_team(self):
		other_team = create_test_team()
		add_reply(self.team.name, 1.25)
		add_reply(self.team.name, 0.5)
		add_reply(self.team.name, 3.0, months_ago=1)
		add_reply(other_team.name, 4.0)

		self.assertAlmostEqual(usage_limit.monthly_spend(self.team.name), 1.75)

	def test_percent_used_is_this_months_spend_over_the_limit(self):
		subscribe_to_site_plan(self.team.name, 20)
		add_reply(self.team.name, 0.5)

		self.assertEqual(usage_limit.percent_used(self.team.name), 25.0)

	def test_a_team_without_paid_plans_gets_the_minimum_allowance(self):
		subscribe_to_site_plan(self.team.name, 25, is_trial_plan=True)

		self.assertAlmostEqual(usage_limit.monthly_limit(self.team.name), 1.0)

	def test_a_share_below_the_minimum_is_raised_to_it(self):
		subscribe_to_site_plan(self.team.name, 5)

		self.assertAlmostEqual(usage_limit.monthly_limit(self.team.name), 1.0)

	def test_a_team_has_used_all_of_its_limit_when_the_allowance_is_zero(self):
		configure_settings(min_monthly_allowance=0)

		self.assertEqual(usage_limit.percent_used(self.team.name), 100.0)

	def test_a_question_is_refused_once_the_team_has_used_all_of_its_limit(self):
		subscribe_to_site_plan(self.team.name, 10)
		add_reply(self.team.name, 0.99)
		usage_limit.check_limit(self.team.name)

		add_reply(self.team.name, 0.01)
		with self.assertRaisesRegex(
			frappe.ValidationError, "Your team has used all of this month's Troubleshoot limit"
		):
			usage_limit.check_limit(self.team.name)
