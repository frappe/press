# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# For license information, please see license.txt

"""End the trial of sites whose trial has ended without a paid plan.

A site is picked by its trial end date and the lack of a paid plan, not by the
name of its plan: a site whose trial request failed never got a trial plan.
Partner teams move to the partner plan. Every other site is suspended.
"""

import frappe
from frappe.utils import add_days, getdate

from press.press.doctype.payment_due_extension.payment_due_extension import teams_with_running_extension
from press.press.doctype.site.site import Site
from press.utils import log_error
from press.utils.jobs import has_job_timeout_exceeded

PARTNER_PLAN = "USD 10"
SITES_PER_RUN = 100


def suspend_expired_trial_sites():
	for name in expired_trial_sites(before=getdate(), limit=SITES_PER_RUN):
		if has_job_timeout_exceeded():
			return
		end_trial(name)


def sites_active_a_day_after_trial() -> list[str]:
	"""For the billing audit: sites that this job missed for more than a day."""
	return expired_trial_sites(before=add_days(getdate(), -1))


def expired_trial_sites(before, limit: int | None = None) -> list[str]:
	site = frappe.qb.DocType("Site")
	team = frappe.qb.DocType("Team")
	query = (
		frappe.qb.from_(site)
		.join(team)
		.on(team.name == site.team)
		.select(site.name)
		.where(
			(site.trial_end_date < before)
			& site.status.isin(["Active", "Broken"])
			& (site.is_standby == 0)
			& (site.free == 0)
			& (team.free_account == 0)
			& (team.name != "Administrator")
			& team.name.notin(teams_with_running_extension())
			& has_no_paid_plan(site)
		)
		.orderby(site.trial_end_date)
	)
	if limit:
		query = query.limit(limit)
	return query.run(pluck=True)


def has_no_paid_plan(site):
	plan = frappe.qb.DocType("Site Plan")
	trial_plans = frappe.qb.from_(plan).select(plan.name).where(plan.is_trial_plan == 1)
	return site.plan.isnull() | (site.plan == "") | site.plan.isin(trial_plans)


def end_trial(name: str):
	if is_partner_team(frappe.db.get_value("Site", name, "team")) and moved_to_partner_plan(name):
		return
	try:
		Site("Site", name).suspend(reason="Trial ended")
		frappe.db.commit()
	except Exception:
		frappe.db.rollback()
		log_error("Trial Site Suspension Error", site=name)


def is_partner_team(team: str) -> bool:
	partner, payment_mode = frappe.db.get_value("Team", team, ["erpnext_partner", "payment_mode"])
	return bool(partner) or payment_mode == "Paid By Partner"


def moved_to_partner_plan(name: str) -> bool:
	try:
		Site("Site", name).change_plan(PARTNER_PLAN)
		frappe.db.commit()
		return True
	except Exception:
		frappe.db.rollback()
		log_error("Trial Site Plan Change Error", site=name)
		return False
