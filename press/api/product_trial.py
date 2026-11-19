# Copyright (c) 2023, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import random

import frappe
import frappe.utils
from frappe.rate_limiter import rate_limit

from press.api.account import get_account_request_from_key
from press.press.doctype.team.team import Team
from press.saas.doctype.product_trial.product_trial import ProductTrial, send_verification_mail_for_login
from press.utils.telemetry import capture
from press.utils.user import get_user_by_email


def _get_active_site(product: str, team: str | None) -> str | None:
	if team is None:
		return None
	product_trial_linked_sites = frappe.get_all(
		"Product Trial Request",
		{"product_trial": product, "team": team, "status": ["not in", ["Pending", "Error", "Expired"]]},
		pluck="site",
	)
	if not product_trial_linked_sites:
		return None
	existing_sites = frappe.get_all(
		"Site",
		{
			"name": ["in", product_trial_linked_sites],
			"status": ["!=", "Archived"],
		},
		pluck="name",
		limit=1,
	)
	if len(existing_sites) > 0:
		return existing_sites[0]
	return None


@frappe.whitelist(allow_guest=True)
def send_verification_code_for_login(email: str, product: str):
	user = get_user_by_email(email)
	is_user_exists = (
		user
		and frappe.db.exists("Team", {"user": user})
		and _get_active_site(product, frappe.db.get_value("Team", {"user": user}, "name"))
	)
	if not is_user_exists:
		frappe.throw("You have no active sites for this product. Please try signing up.")
	# generate otp and store in redis
	otp = str(random.randint(100000, 999999))
	frappe.cache.set_value(
		f"product_trial_login_verification_code:{email}",
		frappe.utils.sha256_hash(otp),
		expires_in_sec=300,
	)

	send_verification_mail_for_login(email, product, otp)


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=10, seconds=300)
def login_using_code(email: str, product: str, code: str):
	user = get_user_by_email(email)
	team_exists = user and frappe.db.exists("Team", {"user": user})
	if not team_exists:
		frappe.throw("You have no active sites for this product. Please try signing up.")
	site = _get_active_site(product, frappe.db.get_value("Team", {"user": user}, "name"))

	# check if team has 2fa enabled and active
	team = frappe.db.get_value("Team", {"user": user}, ["name", "enforce_2fa", "enabled"], as_dict=True)
	if not team.enabled:
		frappe.throw("Your account is disabled. Please contact support.")
	if team.enforce_2fa:
		frappe.throw("Your account has 2FA enabled. Please go to frappecloud.com to login.")

	# validate code
	code_hash_from_cache = frappe.cache.get_value(f"product_trial_login_verification_code:{email}")
	if not code_hash_from_cache:
		frappe.throw("OTP has expired. Please try again.")
	if frappe.utils.sha256_hash(str(code)) != code_hash_from_cache:
		frappe.throw("Invalid OTP. Please try again.")

	# remove code from cache
	frappe.cache.delete_value(f"product_trial_login_verification_code:{email}")

	# login as user
	frappe.set_user(user)
	frappe.local.login_manager.login_as(user)

	# send the product trial request name
	return frappe.get_value(
		"Product Trial Request",
		{"product_trial": product, "team": team.name, "site": site},
		pluck="name",
	)


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=5, seconds=60)
def get_account_request_for_product_signup():
	if frappe.session.user == "Guest":
		return None
	return frappe.db.get_value("Account Request", {"email": frappe.utils.get_email_address()}, "name")


@frappe.whitelist(allow_guest=True, methods=["POST"])
def setup_account(key: str, country: str | None = None):
	ar = get_account_request_from_key(key)
	if not ar:
		frappe.throw(
			"This link is invalid or has expired. Please start the sign-up again to receive a new link."
		)
	if not ar.product_trial:
		frappe.throw(
			"This sign-up link isn't tied to a product trial. Please start again from the product's trial page."
		)

	if country:
		ar.country = country
		ar.save(ignore_permissions=True)

	if not ar.country:
		frappe.throw("Please provide a valid country name")

	frappe.set_user("Administrator")
	# check if team already exists
	user = get_user_by_email(ar.email)
	if user and frappe.db.exists("Team", {"user": user}):
		# Update first name and last name
		team = frappe.get_doc("Team", {"user": user})
		team.first_name = ar.first_name
		team.last_name = ar.last_name
		team.save(ignore_permissions=True)
	# create team
	else:
		team = Team.create_new(
			account_request=ar,
			first_name=ar.first_name,
			last_name=ar.last_name,
			country=ar.country,
			is_us_eu=ar.is_us_eu,
			user_exists=bool(user),
		)
	# Telemetry: Created account
	capture("completed_signup", "fc_product_trial", ar.email)
	# login
	frappe.set_user(team.user)
	frappe.local.login_manager.login_as(team.user)
	if _get_active_site(ar.product_trial, team.name):
		return {
			"account_request": ar.name,
			"location": f"/dashboard/saas/{ar.product_trial}/login-to-site?account_request={ar.name}",
		}

	return {
		"account_request": ar.name,
		"location": f"/dashboard/saas/{ar.product_trial}/setup?account_request={ar.name}",
	}


def _get_existing_trial_request(product: str, team: str):
	return frappe.get_value(
		"Product Trial Request",
		{"team": team, "status": ["not in", ["Error", "Expired", "Site Created"]], "product_trial": product},
		["name", "site"],
		as_dict=True,
	)


def _get_or_create_site_request(product: str, team_name: str, account_request: str | None):
	if site := _get_active_site(product, team_name):
		return frappe.get_doc(
			"Product Trial Request", {"product_trial": product, "team": team_name, "site": site}
		)
	if request := _get_existing_trial_request(product, team_name):
		return frappe.get_doc("Product Trial Request", request.name)
	return frappe.new_doc(
		"Product Trial Request",
		product_trial=product,
		team=team_name,
		account_request=account_request,
	).insert(ignore_permissions=True)


def _get_cluster_for_request(product_trial: ProductTrial, account_request: str | None) -> str | None:
	from press.utils import get_nearest_cluster

	account_request_data = None

	if product_trial.enable_hybrid_pooling:
		cluster = ""
		fields = list({"country", *(rule.field for rule in product_trial.hybrid_pool_rules)})
		if account_request:
			account_request_data = frappe.db.get_value(
				"Account Request",
				account_request,
				fields,
				as_dict=True,
			)

		for rule in product_trial.hybrid_pool_rules:
			value = account_request_data.get(rule.field) if account_request_data else None
			if not value:
				break
			if rule.value == value:
				cluster = rule.preferred_cluster
				break

		if cluster:
			return cluster

		country = account_request_data.get("country") if account_request_data else None
		return get_nearest_cluster(country)

	if account_request:
		account_request_data = frappe.db.get_value(
			"Account Request", account_request, ["country"], as_dict=True
		)
	country = account_request_data.get("country") if account_request_data else None
	return get_nearest_cluster(country)


@frappe.whitelist(methods=["POST"])
def get_request(product: str, account_request: str | None = None) -> dict:
	from frappe.core.utils import find

	team = frappe.local.team()
	site_request = _get_or_create_site_request(product, team.name, account_request)

	product_trial: ProductTrial = frappe.get_doc("Product Trial", product)
	cluster = _get_cluster_for_request(product_trial, account_request)
	domain = frappe.db.get_value("Product Trial", product, "domain")
	prefilled_subdomain = product_trial.get_prefilled_subdomain(account_request)
	cluster_domains = frappe.db.get_all(
		"Root Domain", {"name": ("like", f"%.{domain}"), "enabled": 1}, ["name", "default_cluster as cluster"]
	)

	cluster_domain = find(
		cluster_domains,
		lambda d: d.cluster == cluster if cluster else False,
	)

	return {
		"name": site_request.name,
		"site": site_request.site,
		"product_trial": site_request.product_trial,
		"domain": cluster_domain["name"] if cluster_domain else domain,
		"status": site_request.status,
		"prefilled_subdomain": prefilled_subdomain,
	}
