# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Each month a team may spend a share of its paid plans' price on Troubleshoot's model, or a minimum allowance."""

import datetime

import frappe
from frappe.query_builder.functions import Sum
from frappe.utils import add_days, flt, formatdate, get_first_day, get_last_day, getdate

PAID_PLAN_TYPES = ("Site Plan", "Server Plan")


def check_limit(team: str):
	"""Refuse a question once the team has used all of this month's limit."""
	if percent_used(team) >= 100:
		frappe.throw(
			"Your team has used all of this month's Troubleshoot limit. "
			f"It resets on {formatdate(resets_on(), 'd MMMM')}, and it grows with your paid plans."
		)


def percent_used(team: str) -> float:
	limit = monthly_limit(team)
	if limit <= 0:
		return 100.0
	return flt(monthly_spend(team) / limit * 100, 1)


def resets_on() -> datetime.date:
	return add_days(get_last_day(getdate()), 1)


def monthly_limit(team: str) -> float:
	"""The set share of the team's paid plans' monthly price in USD, or the minimum allowance if that's higher."""
	settings = frappe.get_cached_doc("Troubleshoot Settings")
	share = paid_plans_price(team) * flt(settings.monthly_limit_percent) / 100
	return max(share, flt(settings.min_monthly_allowance))


def paid_plans_price(team: str, currency: str = "USD") -> float:
	return sum(plans_price(team, plan_type, currency) for plan_type in PAID_PLAN_TYPES)


def plans_price(team: str, plan_type: str, currency: str = "USD") -> float:
	"""The monthly price of the team's active plans of one type, in USD or INR, trial plans left out."""
	subscription = frappe.qb.DocType("Subscription")
	plan = frappe.qb.DocType(plan_type)
	query = (
		frappe.qb.from_(subscription)
		.join(plan)
		.on(plan.name == subscription.plan)
		.select(Sum(plan.price_inr if currency == "INR" else plan.price_usd))
		.where(subscription.team == team)
		.where(subscription.enabled == 1)
		.where(subscription.plan_type == plan_type)
	)
	if plan_type == "Site Plan":
		query = query.where(plan.is_trial_plan == 0)
	return flt(query.run()[0][0])


def monthly_spend(team: str) -> float:
	"""What the team's model replies cost in USD since the first of this month."""
	message = frappe.qb.DocType("Troubleshoot Message")
	conversation = frappe.qb.DocType("Troubleshoot Conversation")
	query = (
		frappe.qb.from_(message)
		.join(conversation)
		.on(conversation.name == message.conversation)
		.select(Sum(message.cost))
		.where(conversation.team == team)
		.where(message.creation >= get_first_day(getdate()))
	)
	return flt(query.run()[0][0])
