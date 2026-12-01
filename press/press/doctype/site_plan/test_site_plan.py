# Copyright (c) 2024, Frappe and Contributors
# See license.txt

from __future__ import annotations

from datetime import date
from unittest.mock import patch

import frappe
from frappe.model.naming import make_autoname
from frappe.tests.utils import FrappeTestCase


def create_test_plan(
	document_type: str,
	price_usd: float = 10.0,
	price_inr: float = 750.0,
	cpu_time: int = 1,
	max_database_usage: int = 1000,
	max_storage_usage: int = 1000,
	plan_title: str | None = None,
	plan_name: str | None = None,
	allow_downgrading_from_other_plan: bool = True,
	allowed_apps: list[str] | None = None,
	release_groups: list[str] | None = None,
	private_benches: bool = False,
	is_trial_plan: bool = False,
	offsite_backups: bool = False,
	dedicated_server_plan: bool = False,
):
	"""Create test Plan doc."""
	plan_name = plan_name or f"Test {document_type} plan {make_autoname('.#')}"
	plan_title = plan_name
	plan = frappe.get_doc(
		{
			"doctype": "Site Plan",
			"document_type": "Site",
			"name": plan_name,
			"plan_title": plan_title,
			"price_inr": price_inr,
			"price_usd": price_usd,
			"cpu_time_per_day": cpu_time,
			"max_database_usage": max_database_usage,
			"max_storage_usage": max_storage_usage,
			"allow_downgrading_from_other_plan": allow_downgrading_from_other_plan,
			"disk": 50,
			"instance_type": "t2.micro",
			"private_benches": private_benches,
			"is_trial_plan": is_trial_plan,
			"offsite_backups": offsite_backups,
			"dedicated_server_plan": dedicated_server_plan,
		}
	)
	if allowed_apps:
		for app in allowed_apps:
			plan.append("allowed_apps", {"app": app})
	if release_groups:
		for release_group in release_groups:
			plan.append("release_groups", {"release_group": release_group})

	plan.insert(ignore_if_duplicate=True)
	plan.reload()
	return plan


class TestSitePlan(FrappeTestCase):
	def setUp(self):
		self.plan = create_test_plan("Site")

	def tearDown(self):
		frappe.db.rollback()

	def test_period_int(self):
		self.assertIsInstance(self.plan.period, int)

	def test_per_day_difference(self):
		per_day_usd = self.plan.get_price_per_day("USD")
		per_day_inr = self.plan.get_price_per_day("INR")
		self.assertIsInstance(per_day_inr, (int, float))
		self.assertIsInstance(per_day_usd, (int, float))
		self.assertNotEqual(per_day_inr, per_day_usd)

	def test_dynamic_period(self):
		month_with_29_days = frappe.utils.get_last_day(date(2020, 2, 3))
		month_with_30_days = frappe.utils.get_last_day(date(1997, 4, 3))

		with patch.object(frappe.utils, "get_last_day", return_value=month_with_30_days):
			self.assertEqual(self.plan.period, 30)
			per_day_for_30_usd = self.plan.get_price_per_day("USD")
			per_day_for_30_inr = self.plan.get_price_per_day("INR")

		with patch.object(frappe.utils, "get_last_day", return_value=month_with_29_days):
			self.assertEqual(self.plan.period, 29)
			per_day_for_29_usd = self.plan.get_price_per_day("USD")
			per_day_for_29_inr = self.plan.get_price_per_day("INR")

		self.assertNotEqual(per_day_for_29_usd, per_day_for_30_usd)
		self.assertNotEqual(per_day_for_29_inr, per_day_for_30_inr)

	def test_offsite_backups_reaches_the_dashboard(self):
		"""The backups tab decides what to say about missing days from this flag."""
		from press.api.client import get

		plan = create_test_plan("Site", offsite_backups=True)

		self.assertTrue(get("Site Plan", plan.name).offsite_backups)

	def test_cheapest_private_bench_plan_skips_disabled_plans(self):
		from press.press.doctype.site_plan.site_plan import get_cheapest_private_bench_plan

		frappe.db.set_value("Site Plan", {"private_benches": 1}, "enabled", 0)
		disabled = create_test_plan("Site", price_usd=1, price_inr=1, private_benches=True)
		disabled.db_set({"enabled": 0, "legacy_plan": 1})
		enabled = create_test_plan("Site", price_usd=2, price_inr=2, private_benches=True)

		self.assertEqual(get_cheapest_private_bench_plan(), enabled.name)

	def test_cheapest_private_bench_plan_for_cluster_skips_plans_of_other_providers(self):
		from press.press.doctype.cluster.test_cluster import create_test_cluster
		from press.press.doctype.site_plan.site_plan import get_cheapest_private_bench_plan

		for provider in ("Hetzner", "AWS EC2"):
			frappe.get_doc(
				{"doctype": "Cloud Provider", "name": provider, "title": provider, "image": "/x.png"}
			).insert(ignore_if_duplicate=True)
		frappe.db.set_value("Site Plan", {"private_benches": 1}, "enabled", 0)
		hetzner = create_test_plan("Site", price_usd=1, price_inr=1, private_benches=True)
		hetzner.append("cloud_providers", {"cloud_provider": "Hetzner"})
		hetzner.save()
		aws = create_test_plan("Site", price_usd=2, price_inr=2, private_benches=True)
		aws.append("cloud_providers", {"cloud_provider": "AWS EC2"})
		aws.save()
		cluster = create_test_cluster("Mumbai")
		frappe.db.set_value("Cluster", cluster.name, "cloud_provider", "AWS EC2")

		self.assertEqual(get_cheapest_private_bench_plan(cluster.name), aws.name)
		self.assertEqual(get_cheapest_private_bench_plan(), hetzner.name)
