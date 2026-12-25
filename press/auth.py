# Copyright (c) 2022, Frappe and contributors
# For license information, please see license.txt

import ipaddress
import json
import os
import traceback

import frappe

PRESS_AUTH_KEY = "press-auth-logs"
PRESS_AUTH_MAX_ENTRIES = 1000000

# The v0_8_0 patch merged Press Admin and Press Member into Press User, but many accounts still have them.
# Frappe gives every website user All and Guest.
CUSTOMER_ROLES = {"Press User", "Press Admin", "Press Member", "Partner", "All", "Guest"}
# The realtime server checks a user's rooms with these methods, and its calls skip the staff network
REALTIME_PATH = "/api/method/frappe.realtime."


ALLOWED_PATHS = [
	"/api/method/bridge.api.receive",
	"/api/method/create-site-migration",
	"/api/method/create-version-upgrade",
	"/api/method/migrate-to-private-bench",
	"/api/method/find-my-sites",
	"/api/method/frappe.core.doctype.communication.email.mark_email_as_seen",
	"/api/method/frappe.realtime.get_user_info",
	"/api/method/frappe.realtime.can_subscribe_doc",
	"/api/method/frappe.realtime.can_subscribe_doctype",
	"/api/method/frappe.realtime.has_permission",
	"/api/method/frappe.www.login.login_via_frappe",
	"/api/method/frappe.integrations.oauth2.authorize",
	"/api/method/frappe.integrations.oauth2.approve",
	"/api/method/frappe.integrations.oauth2.get_token",
	"/api/method/frappe.integrations.oauth2.openid_profile",
	"/api/method/frappe.integrations.oauth2_logins.login_via_frappe",
	"/api/method/frappe.website.doctype.web_page_view.web_page_view.make_view_log",
	"/api/method/frappe.desk.form.utils.add_comment",
	"/api/method/get-user-sites-list-for-new-ticket",
	"/api/method/ping",
	"/api/method/login",
	"/api/method/logout",
	"/api/method/press.press.doctype.razorpay_webhook_log.razorpay_webhook_log.razorpay_webhook_handler",
	"/api/method/press.press.doctype.razorpay_webhook_log.razorpay_webhook_log.razorpay_authorized_payment_handler",
	"/api/method/press.press.doctype.razorpay_webhook_log.razorpay_webhook_log.razorpay_emandate_webhook_handler",
	"/api/method/press.press.doctype.stripe_webhook_log.stripe_webhook_log.stripe_webhook_handler",
	"/api/method/press.press.doctype.drip_email.drip_email.unsubscribe",
	"/api/method/press.press.doctype.user_2fa.user_2fa.unsubscribe_from_recovery_code_reminders",
	"/api/method/press.press.doctype.agent_job.agent_job.cancel_job_from_dashboard",
	"/api/method/upload_file",
	"/api/method/frappe.search.web_search",
	"/api/method/frappe.email.queue.unsubscribe",
	"/api/method/validate_plan_change",
	"/api/method/marketplace-apps",
	"/api/method/press.www.dashboard.get_context_for_dev",
	"/api/method/press.partner.doctype.partner_onboarding.partner_onboarding.get_certificate_link_status",
	"/api/method/press.partner.doctype.partner_onboarding.partner_onboarding.get_mrr_status",
	"/api/method/press.partner.doctype.partner_onboarding.partner_onboarding.get_partner_onboarding",
	"/api/method/press.partner.doctype.partner_onboarding.partner_onboarding.resend_certificate_link_request",
	"/api/method/press.partner.doctype.partner_onboarding.partner_onboarding.save_partner_onboarding",
	"/api/method/press.partner.doctype.partner_onboarding.partner_onboarding.send_certificate_link_request",
	"/api/method/press.partner.doctype.partner_onboarding.partner_onboarding.submit_for_approval",
	"/api/method/press.partner.doctype.partner_onboarding.partner_onboarding.unregister",
	"/api/method/frappe.website.doctype.web_form.web_form.accept",
	"/api/method/frappe.core.doctype.user.user.test_password_strength",
	"/api/method/frappe.core.doctype.user.user.update_password",
	"/api/method/get_central_migration_data",
	"/api/method/press.mcp.handler",
	"/api/method/press.security.ip_blocklist.get",
]

ALLOWED_WILDCARD_PATHS = [
	"/api/method/press.api.",
	"/api/method/press.saas.",
	"/api/method/wiki.",
	"/api/method/frappe.integrations.oauth2_logins.",
	"/api/method/press.www.marketplace.index.",
]

DENIED_PATHS = [
	# Added from frappe/wwww/..
	"/printview",
	"/printpreview",
]


DENIED_WILDCARD_PATHS = [
	"/api/",
	# Frappe's account deletion form. Support staff create Account Deletion Requests instead.
	"/request-to-delete-data",
]

WEB_FORM_ACCEPT = "/api/method/frappe.website.doctype.web_form.web_form.accept"
# Frappe saves a web form that is not published also, so the path alone does not stop it
DENIED_WEB_FORM_DOCTYPES = ("Personal Data Deletion Request",)

ALLOWED_OPTIONS_ENDPOINTS = [
	"/api/method/press.mcp.handler",
]


def hook():
	reject_disabled_user()

	if frappe.form_dict.cmd:
		path = f"/api/method/{frappe.form_dict.cmd}"
	else:
		path = frappe.request.path

	# Allow access to whitelisted options endpoint
	# Because, in OPTIONS request, user auth info doesn't get passed
	if frappe.request.method == "OPTIONS" and path in ALLOWED_OPTIONS_ENDPOINTS:
		return

	validate_staff_network(path)
	validate_path(path)


def validate_staff_network(path: str):
	"""Throw if a staff account calls from outside `staff_networks`. Off until the config sets them."""
	networks = frappe.conf.staff_networks
	user = frappe.session.user
	if not networks or path.startswith(REALTIME_PATH) or not is_staff_account(user):
		return
	if is_on_staff_network(networks):
		return

	log(path, "Staff outside the staff network")
	frappe.throw("Connect to the staff VPN to use this account", frappe.AuthenticationError)


def is_staff_account(user: str) -> bool:
	"""Any user who is not a Website User, or a Website User with a role besides the customer roles."""
	if user == "Guest":
		return False
	if frappe.get_cached_value("User", user, "user_type") != "Website User":
		return True
	return bool(set(frappe.get_roles(user)) - CUSTOMER_ROLES)


def is_on_staff_network(networks: list[str]) -> bool:
	"""Nginx sets X-Forwarded-For to the client address in each location, so the client cannot choose it."""
	address = ipaddress.ip_address(frappe.local.request_ip)
	return any(address in ipaddress.ip_network(network) for network in networks)


def validate_path(path: str):
	"""Throw if the session user may not call `path`."""
	user_type = frappe.get_cached_value("User", frappe.session.user, "user_type")

	# Allow unchecked access to System Users
	if user_type == "System User":
		return

	if path in DENIED_PATHS or (path == WEB_FORM_ACCEPT and is_denied_web_form(frappe.form_dict.web_form)):
		log(path, user_type)
		frappe.throw("Access not allowed for this URL", frappe.AuthenticationError)

	for denied in DENIED_WILDCARD_PATHS:
		if path.startswith(denied):
			if path in ALLOWED_PATHS or is_defined_in_allowed_module(path):
				return

			log(path, user_type)
			frappe.throw("Access not allowed for this URL", frappe.AuthenticationError)

	return


def is_denied_web_form(web_form) -> bool:
	"""By the DocType, because the database finds a web form by its name in any case."""
	if not isinstance(web_form, str):
		return True
	return frappe.db.get_value("Web Form", web_form, "doc_type") in DENIED_WEB_FORM_DOCTYPES


def is_defined_in_allowed_module(path: str) -> bool:
	"""Match a method by the module that defines it."""
	allowed = tuple(ALLOWED_WILDCARD_PATHS)
	if not path.startswith(allowed):
		return False

	try:
		method = frappe.get_attr(path.removeprefix("/api/method/").split("/")[0])
	except Exception:
		return False

	return f"/api/method/{method.__module__}.".startswith(allowed)


def reject_disabled_user():
	"""Reject a disabled or deleted user, whether a session, a token or OAuth authenticated them."""
	user = frappe.session.user
	if not user or user in ("Guest", "Administrator"):
		return

	# Read the database, not the document cache: a concurrent request can refill the cache with a stale row
	if not frappe.db.get_value("User", user, "enabled"):
		frappe.throw(frappe._("Your account is disabled"), frappe.AuthenticationError)


def log(path, user_type):
	data = {
		"ip": frappe.local.request_ip,
		"timestamp": frappe.utils.now(),
		"user_type": user_type,
		"path": path,
		"user": frappe.session.user,
		"referer": frappe.request.headers.get("Referer", ""),
	}

	if frappe.cache().llen(PRESS_AUTH_KEY) > PRESS_AUTH_MAX_ENTRIES:
		frappe.cache().ltrim(PRESS_AUTH_KEY, 1, -1)
	serialized = json.dumps(data, sort_keys=True, default=str)
	frappe.cache().rpush(PRESS_AUTH_KEY, serialized)


def flush():
	log_file = os.path.join(frappe.utils.get_bench_path(), "logs", "press.auth.json.log")
	try:
		# Fetch all entries without removing from cache
		logs = frappe.cache().lrange(PRESS_AUTH_KEY, 0, -1)
		if logs:
			logs = list(map(frappe.safe_decode, logs))
			with open(log_file, "a", os.O_NONBLOCK) as f:
				f.write("\n".join(logs))
				f.write("\n")
			# Remove fetched entries from cache
			frappe.cache().ltrim(PRESS_AUTH_KEY, len(logs) - 1, -1)
	except Exception:
		traceback.print_exc()
