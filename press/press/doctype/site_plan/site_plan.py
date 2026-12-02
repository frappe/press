# Copyright (c) 2024, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

import frappe
from frappe.permissions import is_system_user

from press.press.doctype.site_plan.plan import Plan


class SitePlan(Plan):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.core.doctype.has_role.has_role import HasRole
		from frappe.types import DF

		from press.press.doctype.cloud_providers.cloud_providers import CloudProviders
		from press.press.doctype.site_plan_allowed_app.site_plan_allowed_app import SitePlanAllowedApp
		from press.press.doctype.site_plan_release_group.site_plan_release_group import SitePlanReleaseGroup

		allow_downgrading_from_other_plan: DF.Check
		allowed_apps: DF.Table[SitePlanAllowedApp]
		cloud_providers: DF.Table[CloudProviders]
		cluster: DF.Link | None
		cpu_time_per_day: DF.Float
		database_access: DF.Check
		dedicated_server_plan: DF.Check
		disk: DF.Int
		document_type: DF.Link
		enabled: DF.Check
		instance_type: DF.Data | None
		interval: DF.Literal["Daily", "Monthly", "Annually"]
		is_frappe_plan: DF.Check
		is_trial_plan: DF.Check
		legacy_plan: DF.Check
		max_database_usage: DF.Int
		max_storage_usage: DF.Int
		memory: DF.Int
		minimum_server_price_usd: DF.Currency
		monitor_access: DF.Check
		offsite_backups: DF.Check
		plan_description: DF.Data | None
		plan_title: DF.Data | None
		price_inr: DF.Currency
		price_usd: DF.Currency
		private_bench_support: DF.Check
		private_benches: DF.Check
		release_groups: DF.Table[SitePlanReleaseGroup]
		restrict_based_on_dedicated_server_plan: DF.Check
		roles: DF.Table[HasRole]
		support_included: DF.Check
		vcpu: DF.Int
	# end: auto-generated types

	dashboard_fields = (
		"name",
		"plan_title",
		"plan_description",
		"document_type",
		"document_name",
		"price_inr",
		"price_usd",
		"period",
		"cpu_time_per_day",
		"max_database_usage",
		"max_storage_usage",
		"database_access",
		"support_included",
		"private_benches",
		"monitor_access",
		"offsite_backups",
		"is_trial_plan",
		"restrict_based_on_dedicated_server_plan",
		"minimum_server_price_usd",
	)

	def get_doc(self, doc):
		doc["price_per_day_inr"] = self.get_price_per_day("INR")
		doc["price_per_day_usd"] = self.get_price_per_day("USD")
		return doc

	@classmethod
	def get_ones_without_offsite_backups(cls) -> list[str]:
		return frappe.get_all("Site Plan", filters={"offsite_backups": False}, pluck="name")

	def validate(self):
		self.validate_restrict_based_on_serve_plan()
		self.validate_active_subscriptions()

	def validate_restrict_based_on_serve_plan(self):
		if self.restrict_based_on_dedicated_server_plan and not self.dedicated_server_plan:
			frappe.throw(
				"The plan is not marked as a dedicated server plan. Please mark it as a dedicated server plan before enabling restriction by server plan price."
			)

	def validate_active_subscriptions(self):
		old_doc = self.get_doc_before_save()
		if old_doc and old_doc.enabled and not self.enabled and not self.legacy_plan:
			active_sub_count = frappe.db.count("Subscription", {"enabled": 1, "plan": self.name})
			if active_sub_count > 0:
				frappe.throw(
					f"Cannot disable this plan. This plan is used in {active_sub_count} active subscription(s)."
				)


def get_cheapest_private_bench_plan(cluster: str | None = None) -> str | None:
	plan = frappe.qb.DocType("Site Plan")
	providers = frappe.qb.DocType("Cloud Providers")
	query = (
		frappe.qb.from_(plan)
		.left_join(providers)
		.on((providers.parent == plan.name) & (providers.parenttype == "Site Plan"))
		.select(plan.name)
		.where((plan.enabled == 1) & (plan.document_type == "Site"))
		.where((plan.private_benches == 1) & (plan.dedicated_server_plan == 0))
		.where((plan.price_inr > 0) & (plan.price_usd > 0))
		.orderby(plan.price_inr)
		.limit(1)
	)
	if cluster:
		# A plan with no providers listed is available on every provider
		provider = get_plan_provider(cluster)
		query = query.where(providers.cloud_provider.isnull() | (providers.cloud_provider == provider))
	plans = query.run(pluck=True)
	return plans[0] if plans else None


def get_plan_provider(cluster: str) -> str:
	provider = frappe.db.get_value("Cluster", cluster, "cloud_provider")
	# Same mapping as planSupportsProvider in dashboard/src/data/plans.js
	return "AWS EC2" if provider in ("Generic", "Scaleway") else provider


def validate_site_plan_is_enabled(plan: str | None):
	if plan and not is_system_user() and not frappe.db.get_value("Site Plan", plan, "enabled"):
		frappe.throw(f"{plan} plan is no longer available. Please choose another plan.")


def get_plan_config(name):
	limits = frappe.db.get_value(
		"Site Plan",
		name,
		["cpu_time_per_day", "max_database_usage", "max_storage_usage"],
		as_dict=True,
	)
	if limits and limits.get("cpu_time_per_day", 0) > 0:
		return {
			"rate_limit": {"limit": limits.cpu_time_per_day * 3600, "window": 86400},
			"plan_limit": {
				"max_database_usage": limits.max_database_usage,
				"max_storage_usage": limits.max_storage_usage,
			},
		}
	return {}
