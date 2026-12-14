# Copyright (c) 2019, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

import hmac
import json
import re
from typing import TYPE_CHECKING, cast

import frappe
import frappe.utils
import pyotp  # type: ignore[import-not-found]
from frappe import _
from frappe.core.doctype.user.user import update_password
from frappe.core.utils import find
from frappe.exceptions import DoesNotExistError
from frappe.query_builder.custom import ConstantColumn
from frappe.rate_limiter import rate_limit
from frappe.sessions import get_csrf_token
from frappe.utils import cint, get_url
from frappe.utils.data import sha256_hash
from frappe.utils.oauth import get_oauth2_authorize_url, get_oauth_keys
from frappe.utils.password import get_decrypted_password
from frappe.utils.verified_command import get_signed_params
from frappe.website.utils import build_response
from markupsafe import Markup, escape  # type: ignore[import-not-found]

from press.guards import mfa
from press.guards.role_guard import roles_enabled, skip_roles
from press.overrides import login_after_signup
from press.press.doctype.account_request.account_request import filter_ad_click_url_args
from press.press.doctype.team.team import (
	Team,
	get_child_team_members,
	get_team_members,
)
from press.utils import (
	docs,
	get_country_info,
	get_current_team,
	get_disabled_team_of_user,
	is_user_part_of_team,
	log_error,
)
from press.utils import otp as otp_purpose
from press.utils import user as user_utils
from press.utils.central import Central
from press.utils.otp import OneTimePassword
from press.utils.telemetry import capture

if TYPE_CHECKING:
	from datetime import datetime

	from press.press.doctype.account_request.account_request import AccountRequest
	from press.press.doctype.team_deletion_request.team_deletion_request import TeamDeletionRequest
	from press.press.doctype.user_2fa_recovery_code import User2FARecoveryCode

# Product trials whose India signups go to Cloud v2.
V2_SIGNUP_PRODUCTS = ("erpnext", "hrms", "lending")


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=5, seconds=60 * 60)
def signup(
	email: str,
	product: str | None = None,
	referrer: str | None = None,
	aid: str | None = None,
	url_args: str | None = None,
) -> str:
	frappe.utils.validate_email_address(email, True)

	email = email.strip().lower()
	exists, enabled = frappe.db.get_value("Team", {"user": email}, ["name", "enabled"]) or [0, 0]

	account_request = None
	if exists and not enabled:
		frappe.throw(_("Account {0} has been deactivated").format(email))
	elif exists and enabled:
		frappe.throw(_("Account {0} is already registered").format(email))

	account_request = frappe.db.get_value(
		"Account Request",
		{
			"email": email,
			"referrer_id": referrer,
			"product_trial": product,
			"invited_by": ("is", "not set"),
		},
		"name",
	)

	if not account_request:
		account_request_doc = frappe.get_doc(
			{
				"doctype": "Account Request",
				"email": email,
				"referrer_id": referrer,
				"send_email": True,
				"product_trial": product,
				"agreed_to_terms": 1,
				# Pulse: anonymous browser id forwarded from the product website as
				# ?aid=…; aliased onto the account user when the team is created.
				"pulse_anonymous_id": aid,
				"url_args": filter_ad_click_url_args(url_args),
			}
		).insert(ignore_permissions=True)
		account_request = account_request_doc.name
	elif aid:
		# Reusing a prior request (same email/referrer/product) — keep the latest aid
		# so a returning visitor's pre-signup browsing still stitches.
		frappe.db.set_value("Account Request", account_request, "pulse_anonymous_id", aid)

	return account_request


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=5, seconds=60 * 60)
def verify_otp(account_request: str, otp: str) -> str:
	from frappe.auth import get_login_attempt_tracker

	account_request_doc: "AccountRequest" = frappe.get_doc("Account Request", account_request)
	ip_tracker = get_login_attempt_tracker(frappe.local.request_ip)

	# ensure no team has been created with this email
	if (
		frappe.db.exists("Team", {"user": account_request_doc.email})
		and not account_request_doc.product_trial
	):
		ip_tracker and ip_tracker.add_failure_attempt()
		frappe.throw("Invalid OTP. Please try again.")
	if not account_request_doc.signup_otp.consume(otp):
		ip_tracker and ip_tracker.add_failure_attempt()
		frappe.throw("Invalid OTP. Please try again.")

	ip_tracker and ip_tracker.add_success_attempt()

	if account_request_doc.product_trial:
		capture("otp_verified", "fc_product_trial", account_request_doc.name)

	return account_request_doc.ensure_request_key()


def canonical_login_email(email: str) -> str:
	"""The address as signup stored it: stripped and lowercased.

	Signup writes `email.strip().lower()`, so the login path must derive the same
	form or the OTP, keyed by the raw email, lands under a key the verify step
	never reads. Guest callers can send any JSON type, so reject a non-string
	before normalising rather than raising AttributeError on `.strip()`.
	"""
	if not email or not isinstance(email, str):
		frappe.throw(_("Invalid Email"))
	return email.strip().lower()


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=5, seconds=60 * 60)
def verify_otp_and_login(email: str, otp: str):
	from frappe.auth import get_login_attempt_tracker

	email = canonical_login_email(email)
	ip_tracker = get_login_attempt_tracker(frappe.local.request_ip)
	code = OneTimePassword(otp_purpose.LOGIN, email)

	# An address nobody asked for a code for has no code to match, so this also
	# covers the caller who never signed up. Saying so would tell them which
	# addresses have accounts.
	if not code.consume(otp):
		ip_tracker and ip_tracker.add_failure_attempt()
		frappe.throw("Invalid OTP. Please try again.")

	ip_tracker and ip_tracker.add_success_attempt()

	return frappe.local.login_manager.login_as(email)


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=5, seconds=60)
def resend_otp(account_request: str):
	account_request_doc: "AccountRequest" = frappe.get_doc("Account Request", account_request)
	throttle_otp(account_request_doc.signup_otp)

	# ensure no team has been created with this email
	if (
		frappe.db.exists("Team", {"user": account_request_doc.email})
		and not account_request_doc.product_trial
	):
		frappe.throw("Invalid Email")

	send_otp_mail(str(account_request_doc.email), account_request_doc.signup_otp.generate())


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=5, seconds=60)
def send_otp(email: str, for_2fa_keys: bool = False):
	email = canonical_login_email(email)
	purpose = otp_purpose.TWO_FACTOR_RECOVERY if for_2fa_keys else otp_purpose.LOGIN
	code = OneTimePassword(purpose, email)
	throttle_otp(code)

	# Answer an unknown address the same way, throttle included, so the response
	# does not tell a caller which addresses have accounts.
	if not frappe.db.exists("User", email):
		code.hold_resend()
		return

	send_otp_mail(email, code.generate(), for_login=not for_2fa_keys)


def throttle_otp(code: OneTimePassword):
	if code.issued_recently:
		frappe.throw(f"Please wait for {otp_purpose.RESEND_AFTER} seconds before requesting a new OTP")


def send_otp_mail(email: str, otp: str, for_login: bool = True):
	if frappe.conf.developer_mode and frappe.local.dev_server:
		print(f"Login OTP for {email}:" if for_login else f"OTP to view 2FA recovery codes for {email}:")
		print(otp)
		print()
		return

	if frappe.flags.in_test:
		return

	if for_login:
		template = "login_otp"
		subject = f"{otp} - OTP for Frappe Cloud Login"
	else:
		template = "2fa_recovery_codes_otp"
		subject = f"{otp} - OTP to view 2FA recovery codes for Frappe Cloud"

	send_mail_in_background(recipients=email, subject=subject, template=template, args={"otp": otp})


def send_mail_in_background(**kwargs):
	"""Keep delivery off the request, or how long it takes reveals that the account exists."""
	frappe.enqueue("press.api.account.send_mail_now", queue="short", enqueue_after_commit=True, **kwargs)


def send_mail_now(**kwargs):
	frappe.sendmail(**kwargs, now=True)


@frappe.whitelist(allow_guest=True)
def setup_account(  # noqa: C901
	key,
	first_name=None,
	last_name=None,
	password=None,
	is_invitation=False,
	country=None,
	phone=None,
	user_exists=False,
	invited_by_parent_team=False,
	oauth_signup=False,
	oauth_domain=False,
	site_domain=None,
	share_details_consent=False,
	promotional_emails_consent=False,
):
	account_request: AccountRequest = get_account_request_from_key(key)
	if not account_request:
		frappe.throw("Invalid or Expired Key")

	if not user_exists:
		if not first_name:
			frappe.throw("First Name is required")

		if not is_invitation and not country:
			frappe.throw("Country is required")

		if not is_invitation and country:
			all_countries = frappe.db.get_all("Country", pluck="name")
			country = find(all_countries, lambda x: x.lower() == country.lower())
			if not country:
				frappe.throw("Please provide a valid country name")

	# if the request is authenticated, set the user to Administrator
	frappe.set_user("Administrator")

	# pass lead to local partner if consent given
	account_request.agreed_to_partner_consent = share_details_consent
	account_request.unsubscribed_from_drip_emails = not promotional_emails_consent
	account_request.country = country
	account_request.save()

	if _signs_up_on_v2(account_request.product_trial, country, is_invitation) and (
		login_url := _get_v2_login_url(account_request, first_name, last_name, phone)
	):
		account_request.db_set("request_key", None)
		return {"redirect_url": login_url}

	team = account_request.team
	email = account_request.email
	press_roles = account_request.invite_press_roles

	if is_invitation:
		# if this is a request from an invitation
		# then Team already exists and will be added to that team
		doc = frappe.get_doc("Team", team)
		doc.create_user_for_member(
			first_name,
			last_name,
			email,
			password,
			press_roles,
			skip_validations=True,
			role=account_request.invite_role_label,
		)
	else:
		# Team doesn't exist, create it
		Team.create_new(
			account_request=account_request,
			first_name=first_name,
			last_name=last_name,
			password=password,
			country=country,
			phone=phone,
			user_exists=bool(user_exists),
		)
		if invited_by_parent_team:
			doc = frappe.get_doc("Team", account_request.invited_by)
			doc.append("child_team_members", {"child_team": team})
			doc.save()

	# Telemetry: Created account
	if account_request.product_trial:
		capture("created_account", "fc_product_trial", account_request.name)
	else:
		capture("completed_signup", "fc_signup", account_request.email)
	login_route = login_after_signup(email)
	account_request.db_set("request_key", None)
	if login_route:
		return {"redirect_url": login_route}
	return account_request.name


def _signs_up_on_v2(product_trial: str | None, country: str | None, is_invitation: bool) -> bool:
	"""India signups for these products move to Cloud v2. An invitation joins a v1 team, so it stays."""
	return product_trial in V2_SIGNUP_PRODUCTS and country == "India" and not is_invitation


def _get_v2_login_url(account_request: AccountRequest, first_name, last_name, phone) -> str | None:
	"""Register the signup on v2 and return its login URL, or None when Central is not configured."""
	central = Central()
	if not central.is_configured:
		return None

	# The setup form hides the name fields for an existing user, and Central rejects an empty first name.
	if not first_name:
		first_name, last_name = frappe.db.get_value(
			"User", account_request.email, ["first_name", "last_name"]
		)

	return central.create_signup(
		email=account_request.email,
		first_name=first_name,
		last_name=last_name,
		country=account_request.country,
		product=account_request.product_trial,
		phone=phone,
		anonymous_id=account_request.pulse_anonymous_id,
		agreed_to_partner_consent=bool(account_request.agreed_to_partner_consent),
	)


@frappe.whitelist()
@rate_limit(limit=5, seconds=60 * 60)
def accept_team_invite(key: str):
	account_request = get_account_request_from_key(key)

	if not account_request:
		frappe.throw("Invalid or Expired Key")

	if not account_request.invited_by:
		frappe.throw("You are not invited by any team")

	if frappe.session.user != account_request.email:
		frappe.throw(
			"This invite can't be accepted with the current account. Please sign in with the invited account or request a new invite."
		)

	# Adding the member has side effects that a plain Press User cannot do,
	# such as an Email Group Member subscription.
	with user_utils.as_administrator():
		add_invited_member_to_team(account_request)

	account_request.db_set("request_key", None)


def add_invited_member_to_team(account_request):
	if is_user_part_of_team(account_request.email, account_request.team):
		return

	team_doc = frappe.get_doc("Team", account_request.team, ignore_permissions=True)
	team_doc.create_user_for_member(
		account_request.first_name,
		account_request.last_name,
		account_request.email,
		None,
		account_request.invite_press_roles,
		skip_validations=True,
		role=account_request.invite_role_label,
	)


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=5, seconds=60 * 60)
def send_login_link(email):
	# Silent for an unknown address, so the response does not reveal accounts.
	if not frappe.db.exists("User", email):
		return

	key = frappe.generate_hash("Login Link", 20)
	minutes = 10
	frappe.cache().set_value(f"one_time_login_key:{key}", email, expires_in_sec=minutes * 60)

	link = get_url(f"/api/method/press.api.account.login_using_key?key={key}")

	if frappe.conf.developer_mode:
		print()
		print(f"One time login link for {email}")
		print(link)
		print()

	send_mail_in_background(
		subject="Login to Frappe Cloud",
		recipients=email,
		template="one_time_login_link",
		args={"link": link, "minutes": minutes},
	)


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=5, seconds=60 * 60)
def login_using_key(key):
	cache_key = f"one_time_login_key:{key}"
	email = frappe.cache().get_value(cache_key)

	if email:
		frappe.cache().delete_value(cache_key)
		frappe.local.login_manager.login_as(email)
		frappe.response.type = "redirect"
		frappe.response.location = "/dashboard"
	else:
		frappe.respond_as_web_page(
			_("Not Permitted"),
			_("The link using which you are trying to login is invalid or expired."),
			http_status_code=403,
			indicator_color="red",
		)


@frappe.whitelist()
def get_route_on_login():
	return get_current_team(get_doc=True).get_route_on_login()


@frappe.whitelist()
def active_servers():
	team = get_current_team()
	return frappe.get_all("Server", {"team": team, "status": "Active"}, ["title", "name"])


@frappe.whitelist()
def disable_account(totp_code: str | None):
	user = frappe.session.user
	team = get_current_team(get_doc=True)

	if is_2fa_enabled(user):
		if not totp_code:
			frappe.throw("Please enter the code from your authenticator app to continue.")
		if not verify_2fa(user, totp_code):
			frappe.throw(
				f"The two-factor authentication code is incorrect or has expired. Please enter the current code from your authenticator app. {docs.doc_link(docs.TWO_FACTOR_AUTH)}."
			)

	if user != team.user:
		frappe.throw(
			f"Only the team owner can disable this account. Please ask the team owner to do this. {docs.doc_link(docs.DISABLE_ACCOUNT)}."
		)

	team.disable_account()


@frappe.whitelist()
def has_active_servers(team):
	return frappe.db.exists("Server", {"status": "Active", "team": team})


@frappe.whitelist()
def enable_account():
	team = get_current_team(get_doc=True)
	if frappe.session.user != team.user:
		frappe.throw(
			f"Only the team owner can enable this account. Please ask the team owner to do this. {docs.doc_link(docs.DISABLE_ACCOUNT)}."
		)
	team.enable_account()


@frappe.whitelist()
def reactivate_account():
	"""Enable the account of the logged in user, on their way in from the login page"""
	team_name = get_disabled_team_of_user(frappe.session.user)
	if not team_name:
		frappe.throw(
			"You don't have a disabled account to reactivate. Please log in with the account you disabled."
		)

	# The team is disabled, so every permission check on it fails for this session.
	with user_utils.as_administrator():
		Team("Team", team_name).enable_account()

	return team_name


@frappe.whitelist()
def request_team_deletion():
	team = get_current_team(get_doc=True)
	doc = frappe.get_doc({"doctype": "Team Deletion Request", "team": team.name}).insert()
	return doc.name


# Guest: the signed link is the only credential. This page writes nothing.
@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: guest-whitelisted-method
def delete_team(team: str):
	from frappe.utils.verified_command import verify_request

	if not verify_request():
		return None

	action = "/api/method/press.api.account.confirm_team_deletion?" + frappe.safe_decode(
		frappe.request.query_string
	)
	form = Markup(
		'<p>{message}</p><form method="post" action="{action}">'
		'<input type="hidden" name="csrf_token" value="{csrf}">'
		'<button type="submit" class="btn btn-primary btn-sm btn-block">{button}</button></form>'
	).format(
		message=_("Confirm that you want to delete this team. This cannot be undone."),
		action=action,
		csrf=get_csrf_token(),
		button=_("Confirm deletion"),
	)
	return frappe.respond_as_web_page(_("Confirm team deletion"), form, primary_action="")


# Guest: the owner may be logged out. The signed query string is checked before any change.
@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep: guest-whitelisted-method
def confirm_team_deletion(team: str):
	query = frappe.safe_decode(frappe.request.query_string)
	if not hmac.compare_digest(query.encode(), get_signed_params({"team": team}).encode()):
		return respond_to_team_deletion("invalid", team)

	caller = frappe.session.user
	with user_utils.as_administrator():
		return confirm_team_deletion_as_administrator(team, caller)


def confirm_team_deletion_as_administrator(team: str, caller: str | None):
	requests = cast(
		"list[tuple[str, datetime]]",
		frappe.db.get_values(
			"Team Deletion Request", {"team": team}, ["name", "creation"], order_by="", for_update=True
		),
	)
	if not requests:
		return respond_to_team_deletion("invalid", team)
	name = max(requests, key=lambda request: request[1])[0]
	doc = cast("TeamDeletionRequest", frappe.get_doc("Team Deletion Request", name, for_update=True))

	if doc.status != "Pending Verification":
		return respond_to_team_deletion("expired", team)

	try:
		doc.confirm_deletion()
	except frappe.ValidationError as error:
		frappe.db.rollback()
		return frappe.respond_as_web_page(
			_("Could not delete team"), escape(str(error)), http_status_code=417
		)
	# Commit the access lock before queueing or ending sessions, which also commits.
	frappe.db.commit()  # nosemgrep
	# The scheduler recovers at its next run if the queue is unavailable.
	for action in (doc.enqueue_deletion, doc.clear_user_sessions):
		try:
			action()
		except Exception:
			frappe.log_error(title="Team deletion confirmation", message=frappe.get_traceback())
			frappe.db.commit()  # nosemgrep

	if caller in doc.pending_users:
		# Do not let Frappe's after-response hook restore a deleted session from memory.
		frappe.local.session_obj = None
		if login_manager := getattr(frappe.local, "login_manager", None):
			login_manager.clear_cookies()
	return respond_to_team_deletion("confirmed", team)


def respond_to_team_deletion(key: str, team: str):
	responses = {
		"invalid": [("Link Invalid", "This link is invalid or expired."), {"indicator_color": "red"}],
		"confirmed": [
			(
				"Confirmed",
				f"The process for deletion of your team {team} has been initiated. Sorry to see you go :(",
			),
			{"indicator_color": "green"},
		],
		"expired": [
			("Link Expired", "This link has already been activated for verification."),
			{"indicator_color": "red"},
		],
	}
	frappe.respond_as_web_page(*responses[key][0], **responses[key][1])


@frappe.whitelist(allow_guest=True)
def validate_request_key(key, timezone=None):
	from press.utils.country_timezone import get_country_from_timezone

	account_request = get_account_request_from_key(key)
	if account_request:
		data = get_country_info()
		possible_country = data.get("country") or get_country_from_timezone(timezone)
		if not (account_request.is_saas_signup() or account_request.invited_by_parent_team):
			capture("clicked_verify_link", "fc_signup", account_request.email)
		return {
			"email": account_request.email,
			"first_name": account_request.first_name,
			"last_name": account_request.last_name,
			"country": possible_country,
			"countries": get_countries_with_isd_codes(),
			"user_exists": frappe.db.exists("User", account_request.email),
			"team": account_request.team,
			"is_invitation": frappe.db.get_value("Team", account_request.team, "enabled"),
			"invited_by": account_request.invited_by,
			"invited_by_parent_team": account_request.invited_by_parent_team,
			"oauth_signup": account_request.oauth_signup,
			"oauth_domain": frappe.db.exists(
				"OAuth Domain Mapping", {"email_domain": account_request.email.split("@")[1]}
			),
			"product_trial": frappe.db.get_value(
				"Product Trial", account_request.product_trial, ["logo", "name"], as_dict=1
			),
		}

	return None


@frappe.whitelist()
def get_countries_with_isd_codes():
	return frappe.cache().get_value("countries_with_isd_codes", generator=build_countries_with_isd_codes)


def build_countries_with_isd_codes():
	from press.utils.country import get_isd_code

	countries = frappe.db.get_all("Country", fields=["name", "code"], order_by="name")
	return [
		{
			"name": country.name,
			"code": country.code or "",
			"isd": get_isd_code(country.code),
			"example": get_example_phone_number(country.code),
		}
		for country in countries
	]


def get_example_phone_number(country_code: str | None) -> str:
	"""An example mobile number for a country, shown as the phone input's placeholder."""
	import phonenumbers

	if not country_code:
		return ""

	try:
		number = phonenumbers.example_number_for_type(
			country_code.upper(), phonenumbers.PhoneNumberType.MOBILE
		)
		return phonenumbers.national_significant_number(number)
	except Exception:
		return ""


@frappe.whitelist(allow_guest=True)
def country_list():
	def get_country_list():
		return frappe.db.get_all("Country", fields=["name", "code"])

	return frappe.cache().get_value("country_list", generator=get_country_list)


def clear_country_list_cache(doc=None, method=None):
	"""Also runs as a `Country` doc event, hence the unused arguments."""
	frappe.cache().delete_value("country_list")
	frappe.cache().delete_value("countries_with_isd_codes")


@frappe.whitelist()
def set_country(country):
	team_doc = get_current_team(get_doc=True)
	team_doc.country = country
	team_doc.save()
	team_doc.create_stripe_customer()


def get_account_request_from_key(key: str):
	"""Find Account Request using `key`"""

	if not key or not isinstance(key, str):
		frappe.throw(_("Invalid Key"))

	# Invite/verification links are long enough that email transport wraps them
	# at 76 chars with a quoted-printable soft break ("=" + newline). If the
	# recipient copies the link (instead of clicking) or their client renders it
	# as plain text, that "=" can leak into the URL path. Request keys are always
	# alphanumeric (random_string), so any whitespace or "=" is an artifact and
	# safe to drop before lookup.
	key = re.sub(r"[\s=]", "", key)

	if not key:
		frappe.throw(_("Invalid Key"))

	try:
		return frappe.get_doc("Account Request", {"request_key": key})
	except frappe.DoesNotExistError:
		return None


@frappe.whitelist()
def get():
	cached = frappe.cache.get_value("cached-account.get", user=frappe.session.user)
	if cached:
		return cached
	value = _get()
	frappe.cache.set_value("cached-account.get", value, user=frappe.session.user, expires_in_sec=60)
	return value


def _get():
	user = frappe.session.user
	if not frappe.db.exists("User", user):
		frappe.throw(_("Account does not exist"))

	team_doc = get_current_team(get_doc=True)

	parent_teams = [d.parent for d in frappe.db.get_all("Team Member", {"user": user}, ["parent"])]

	teams = []
	if parent_teams:
		Team = frappe.qb.DocType("Team")
		teams = (
			frappe.qb.from_(Team)
			.select(Team.name, Team.team_title, Team.user)
			.where((Team.enabled == 1) & (Team.name.isin(parent_teams)))
			.run(as_dict=True)
		)

	partner_billing_name = ""
	if team_doc.partner_email:
		partner_billing_name = frappe.db.get_value(
			"Team",
			{"erpnext_partner": 1, "partner_email": team_doc.partner_email},
			"billing_name",
		)
	number_of_sites = frappe.db.count("Site", {"team": team_doc.name, "status": ("!=", "Archived")})

	return {
		"user": frappe.get_doc("User", user),
		"ssh_key": get_ssh_key(user),
		"team": team_doc,
		"team_members": get_team_members(team_doc.name),
		"child_team_members": get_child_team_members(team_doc.name),
		"teams": list(teams if teams else parent_teams),
		"onboarding": team_doc.get_onboarding(),
		"balance": team_doc.get_balance(),
		"parent_team": team_doc.parent_team or "",
		"saas_site_request": team_doc.get_pending_saas_site_request(),
		"feature_flags": {
			"verify_cards_with_micro_charge": frappe.db.get_single_value(
				"Press Settings", "verify_cards_with_micro_charge"
			)
		},
		"partner_email": team_doc.partner_email or "",
		"partner_billing_name": partner_billing_name,
		"number_of_sites": number_of_sites,
		"billing_info": team_doc.billing_info(),
	}


@frappe.whitelist()
def current_team():
	user = frappe.session.user
	if not frappe.db.exists("User", user):
		frappe.throw(_("Account does not exist"))

	from press.api.client import get

	return get("Team", frappe.local.team().name)


@frappe.whitelist(allow_guest=True)
def signup_settings(product=None, fetch_countries=False, timezone=None):
	from press.utils.country_timezone import get_country_from_timezone

	settings = frappe.get_single("Press Settings")

	product = frappe.utils.cstr(product)
	product_trial = None
	if product:
		product_trial = frappe.db.get_value(
			"Product Trial",
			{"name": product, "published": 1},
			["title", "logo"],
			as_dict=1,
		)

	data = {
		"enable_google_oauth": settings.enable_google_oauth,
		"product_trial": product_trial,
		"oauth_domains": frappe.get_all(
			"OAuth Domain Mapping", ["email_domain", "social_login_key", "provider_name"]
		),
	}

	if fetch_countries:
		data["countries"] = frappe.db.get_all("Country", pluck="name")
		data["country"] = get_country_info().get("country") or get_country_from_timezone(timezone)

	return data


@frappe.whitelist(allow_guest=True)
def guest_feature_flags():
	return {
		"enable_google_oauth": frappe.db.get_single_value("Press Settings", "enable_google_oauth"),
	}


@frappe.whitelist()
def create_child_team(title):
	team = title.strip()

	current_team = get_current_team(True)
	if title in [
		d.team_title for d in frappe.get_all("Team", {"parent_team": current_team.name}, ["team_title"])
	]:
		frappe.throw(f"Child Team {title} already exists.")
	elif title == "Parent Team":
		frappe.throw(
			f"Please choose a different name for the child team — it can't be the same as the parent team. {docs.doc_link(docs.CHILD_TEAMS)}."
		)

	doc = frappe.get_doc(
		{
			"doctype": "Team",
			"team_title": team,
			"user": current_team.user,
			"parent_team": current_team.name,
			"enabled": 1,
		}
	)
	doc.insert(ignore_permissions=True, ignore_links=True)
	doc.append("team_members", {"user": current_team.user})
	doc.save()

	current_team.append("child_team_members", {"child_team": doc.name})
	current_team.save()

	return "created"


def new_team(email, current_team):
	frappe.utils.validate_email_address(email, True)

	frappe.get_doc(
		{
			"doctype": "Account Request",
			"email": email,
			"send_email": True,
			"team": email,
			"invited_by": current_team,
			"invited_by_parent_team": 1,
		}
	).insert()

	return "new_team"


def get_ssh_key(user):
	ssh_keys = frappe.get_all(
		"User SSH Key", {"user": user, "is_default": True}, order_by="creation desc", limit=1
	)
	if ssh_keys:
		return frappe.get_doc("User SSH Key", ssh_keys[0])

	return None


@frappe.whitelist()
def update_profile(first_name=None, last_name=None, email=None):
	if email:
		frappe.utils.validate_email_address(email, True)
	STR_FORMAT = re.compile("^[a-zA-Z']+$")
	if (first_name and not STR_FORMAT.match(first_name)) or (last_name and not STR_FORMAT.match(last_name)):
		frappe.throw(
			"Names can only contain letters and apostrophes. Please remove any numbers or special characters."
		)
	user = frappe.session.user
	doc = frappe.get_doc("User", user)
	doc.first_name = first_name
	doc.last_name = last_name
	doc.email = email
	doc.save(ignore_permissions=True)
	return doc


@frappe.whitelist()
def update_profile_picture():
	user = frappe.session.user
	_file = frappe.get_doc(
		{
			"doctype": "File",
			"attached_to_doctype": "User",
			"attached_to_name": user,
			"attached_to_field": "user_image",
			"folder": "Home/Attachments",
			"file_name": frappe.local.uploaded_filename,
			"is_private": 0,
			"content": frappe.local.uploaded_file,
		}
	)
	_file.save(ignore_permissions=True)
	frappe.db.set_value("User", user, "user_image", _file.file_url)


@frappe.whitelist()
def update_feature_flags(values=None):
	team = get_current_team(get_doc=True)
	values = frappe.parse_json(values)
	fields = [
		"benches_enabled",
		"servers_enabled",
		"self_hosted_servers_enabled",
		"security_portal_enabled",
	]
	for field in fields:
		if field in values:
			team.set(field, values[field])
	team.save()


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=5, seconds=60 * 60)
@mfa.verify(user_key="email", raise_error=True)
def send_reset_password_email(email: str):
	"""
	Sends reset password email to the user.
	"""
	frappe.utils.validate_email_address(email, throw=True)

	# Abort if user does not exist.
	if not frappe.db.exists("User", email):
		return

	key = frappe.generate_hash()
	url = get_url("/dashboard/reset-password/" + key)
	frappe.db.set_value("User", email, "reset_password_key", sha256_hash(key))
	frappe.db.set_value("User", email, "last_reset_password_key_generated_on", frappe.utils.now_datetime())

	frappe.sendmail(
		recipients=email,
		subject="Reset Password",
		template="reset_password",
		args={
			"link": url,
		},
		now=True,
	)


@frappe.whitelist(allow_guest=True)
def reset_password(key, password):
	return update_password(new_password=password, key=key)


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=10, seconds=60 * 60)
def get_user_for_reset_password_key(key):
	if not key or not isinstance(key, str):
		frappe.throw(_("Invalid Key"))

	hashed_key = sha256_hash(key)
	user_doc = frappe.db.get_value(
		"User",
		{"reset_password_key": hashed_key},
		["name", "last_reset_password_key_generated_on"],
		as_dict=True,
	)
	if not user_doc:
		frappe.throw(_("Invalid Key"))

	from datetime import timedelta

	if user_doc.last_reset_password_key_generated_on:
		expiry_time = user_doc.last_reset_password_key_generated_on + timedelta(minutes=10)
		if frappe.utils.now_datetime() > expiry_time:
			frappe.throw(_("Key has expired. Please retry resetting your password."))

	return user_doc.name


@frappe.whitelist()
def remove_team_member(user_email):
	team = get_current_team(True)
	team.remove_team_member(user_email)


@frappe.whitelist()
def can_switch_to_team(team):
	if not frappe.db.exists("Team", team):
		return False
	if frappe.local.system_user():
		return True
	if is_user_part_of_team(frappe.session.user, team):
		return True
	return False


@frappe.whitelist()
def switch_team(team):
	user_is_part_of_team = frappe.db.exists("Team Member", {"parent": team, "user": frappe.session.user})
	user_is_system_user = frappe.session.data.user_type == "System User"
	if user_is_part_of_team or user_is_system_user:
		frappe.db.set_value("Team", {"user": frappe.session.user}, "last_used_team", team)
		frappe.cache.delete_value("cached-account.get", user=frappe.session.user)
		return {
			"team": frappe.get_doc("Team", team),
			"team_members": get_team_members(team),
		}
	return None


@frappe.whitelist()
def leave_team(team):
	team_to_leave = frappe.get_doc("Team", team)
	cur_team = frappe.session.user

	if team_to_leave.user == cur_team:
		frappe.throw(
			"You can't leave a team that you own. Please transfer ownership to another member first, or delete the team."
		)

	team_to_leave.remove_team_member(cur_team)


@frappe.whitelist()
def get_billing_information(timezone=None):
	from press.utils.country_timezone import get_country_from_timezone

	team = get_current_team(True)

	billing_details = frappe._dict()
	if team.billing_address:
		billing_details = frappe.get_doc("Address", team.billing_address).as_dict()
		billing_details.billing_name = team.billing_name

	if not billing_details.country and timezone:
		billing_details.country = get_country_from_timezone(timezone)

	return billing_details


@frappe.whitelist()
def update_billing_information(billing_details):
	billing_details = frappe._dict(billing_details)
	team = get_current_team(get_doc=True)
	validate_pincode(billing_details)
	if (team.country != billing_details.country) and (
		team.country == "India" or billing_details.country == "India"
	):
		frappe.throw("Cannot change country after registration")
	team.update_billing_details(billing_details)


def validate_pincode(billing_details):
	# Taken from https://github.com/resilient-tech/india-compliance
	if not billing_details or billing_details.country != "India" or not billing_details.postal_code:
		return
	PINCODE_FORMAT = re.compile(r"^[1-9][0-9]{5}$")
	if not PINCODE_FORMAT.match(billing_details.postal_code):
		frappe.throw("Please enter a valid 6-digit PIN code (it cannot start with 0).")

	if billing_details.state not in STATE_PINCODE_MAPPING:
		return

	first_three_digits = cint(billing_details.postal_code[:3])
	postal_code_range = STATE_PINCODE_MAPPING[billing_details.state]

	if isinstance(postal_code_range[0], int):
		postal_code_range = (postal_code_range,)

	for lower_limit, upper_limit in postal_code_range:
		if lower_limit <= int(first_three_digits) <= upper_limit:
			return

	frappe.throw(f"Postal Code {billing_details.postal_code} is not associated with {billing_details.state}")


@frappe.whitelist(allow_guest=True)
def feedback(team, message, note, rating, route=None):
	feedback = frappe.new_doc("Press Feedback")
	team_doc = frappe.get_doc("Team", team)
	feedback.team = team
	feedback.message = message
	feedback.note = note
	feedback.route = route
	feedback.rating = rating / 5
	feedback.team_created_on = frappe.utils.getdate(team_doc.creation)
	feedback.currency = team_doc.currency
	invs = frappe.get_all(
		"Invoice",
		{"team": team, "status": "Paid", "type": "Subscription"},
		pluck="total",
		order_by="creation desc",
		limit=1,
	)
	feedback.last_paid_invoice = 0 if not invs else invs[0]
	feedback.insert(ignore_permissions=True)


@frappe.whitelist()
def get_site_count():
	team = get_current_team()
	return frappe.db.count("Site", {"team": team, "status": ("=", "Active")})


@frappe.whitelist()
def is_limits_exceeded(plan_price=0):
	team = get_current_team(get_doc=True)
	subscribed_amount = team.total_subscribed_amount() + plan_price
	if team.apply_limits and (team.spending_limit <= subscribed_amount):
		return True
	return False


@frappe.whitelist()
def user_prompts():
	if frappe.local.dev_server:
		return None

	team = get_current_team(True)
	doc = frappe.get_doc("Team", team.name)

	onboarding = doc.get_onboarding()
	if not onboarding["complete"]:
		return None

	if not doc.billing_address:
		return [
			"UpdateBillingDetails",
			"Update your billing details so that we can show it in your monthly invoice.",
		]

	gstin, country = frappe.db.get_value("Address", doc.billing_address, ["gstin", "country"])
	if country == "India" and not gstin:
		return [
			"UpdateBillingDetails",
			"If you have a registered GSTIN number, you are required to update it, so that we can generate a GST Invoice.",
		]
	return None


def redirect_to(location):
	return build_response(
		frappe.local.request.path,
		"",
		301,
		{"Location": location, "Cache-Control": "no-store, no-cache, must-revalidate"},
	)


@frappe.whitelist(allow_guest=True, methods=["GET"])
@rate_limit(limit=30, seconds=60)
def login_with_frappe_io():
	"""Send the browser to the frappe.io login page, or to the home page."""
	frappe.local.response.type = "redirect"
	frappe.local.response.location = get_frappe_io_auth_url() or "/"


def get_frappe_io_auth_url() -> str | None:
	"""Get auth url for oauth login with frappe.io."""

	try:
		provider = frappe.get_last_doc(
			"Social Login Key", filters={"enable_social_login": 1, "provider_name": "Frappe"}
		)
	except DoesNotExistError:
		return None

	if (
		provider.base_url
		and provider.client_id
		and get_oauth_keys(provider.name)
		and provider.get_password("client_secret")
	):
		return get_oauth2_authorize_url(provider.name, redirect_to="/dashboard")
	return None


@frappe.whitelist()
def get_emails():
	team = get_current_team(get_doc=False)
	return frappe.get_all(
		"Communication Info",
		filters={
			"parent": team,
			"parenttype": "Team",
			"parentfield": "emails",
		},
		fields=["channel", "type", "value"],
	)


@frappe.whitelist()
def update_emails(data):
	from frappe.utils import validate_email_address

	data = {x["type"]: x["value"] for x in json.loads(data)}
	for _key, value in data.items():
		validate_email_address(value, throw=True)

	team_doc = get_current_team(get_doc=True)

	team_doc.save()


@frappe.whitelist()
def add_key(key):
	frappe.get_doc({"doctype": "User SSH Key", "user": frappe.session.user, "ssh_public_key": key}).insert()


@frappe.whitelist()
def mark_key_as_default(key_name):
	key = frappe.get_doc("User SSH Key", key_name)
	key.is_default = True
	key.save()


@frappe.whitelist(methods=["POST"])
def create_api_secret():
	user = frappe.get_doc("User", frappe.session.user)
	user.api_key = user.api_key or frappe.generate_hash()
	api_secret = frappe.generate_hash()
	user.api_secret = api_secret
	user.save(ignore_permissions=True)
	return {
		"api_key": user.api_key,
		"api_secret": api_secret,
	}


@frappe.whitelist()
def me():
	return {"user": frappe.session.user, "team": get_current_team()}


@frappe.whitelist()
def fuse_list():
	team = get_current_team(get_doc=True)
	Site = frappe.qb.DocType("Site")
	ReleaseGroup = frappe.qb.DocType("Release Group")
	Server = frappe.qb.DocType("Server")
	sites = (
		frappe.qb.from_(Site)
		.select(ConstantColumn("Site").as_("doctype"), Site.name.as_("title"), Site.name.as_("route"))
		.where((Site.team == team.name) & (Site.status != "Archived"))
	)
	benches = (
		frappe.qb.from_(ReleaseGroup)
		.select(
			ConstantColumn("Bench").as_("doctype"),
			ReleaseGroup.title.as_("title"),
			ReleaseGroup.name.as_("route"),
		)
		.where((ReleaseGroup.team == team.name) & (ReleaseGroup.enabled == 1))
	)
	servers = (
		frappe.qb.from_(Server)
		.select(ConstantColumn("Server").as_("doctype"), Server.name.as_("title"), Server.name.as_("route"))
		.where((Server.team == team.name) & (Server.status == "Active"))
	)
	return sites.union_all(benches).union_all(servers).run(as_dict=True)


@frappe.whitelist()
def user_permissions():
	team = get_current_team(get_doc=True)
	cache_key = ".".join(("user_permissions", str(team.name), str(frappe.session.user)))
	if frappe.cache.exists(cache_key):
		return frappe.cache.get_value(cache_key)
	PressRole = frappe.qb.DocType("Press Role")
	PressRoleUser = frappe.qb.DocType("Press Role User")
	permission_fields = [
		"admin_access",
		"allow_billing",
		"allow_webhook_configuration",
		"allow_troubleshoot",
		"allow_apps",
		"allow_partner",
		"allow_dashboard",
		"allow_leads",
		"allow_customer",
		"allow_contribution",
		"allow_local_payment",
		"allow_site_creation",
		"allow_bench_creation",
		"allow_server_creation",
		"allow_creation_on_servers",
	]
	select_fields = [PressRole.name] + [PressRole[field] for field in permission_fields]
	result = (
		frappe.qb.from_(PressRole)
		.inner_join(PressRoleUser)
		.on(PressRoleUser.parent == PressRole.name)
		.select(*select_fields)
		.where(PressRole.team == team.name)
		.where(PressRoleUser.user == frappe.session.user)
		.run(as_dict=True)
	)
	permissions = {field: 0 for field in permission_fields}
	for row in result:
		for field in permission_fields:
			permissions[field] = permissions[field] or row.get(field, 0)
	is_owner = team.user == frappe.session.user
	is_admin = (
		is_owner
		or (not roles_enabled())
		or skip_roles()
		or permissions["admin_access"]
		or user_utils.is_system_manager()
	)
	result = {
		"owner": is_owner,
		"admin": is_admin,
		"billing": is_admin or permissions["allow_billing"],
		"webhook": is_admin or permissions["allow_webhook_configuration"],
		"troubleshoot": is_admin or permissions["allow_troubleshoot"],
		"apps": is_admin or permissions["allow_apps"],
		"partner": is_admin or permissions["allow_partner"],
		"partner_dashboard": is_admin or permissions["allow_dashboard"],
		"partner_leads": is_admin or permissions["allow_leads"],
		"partner_customer": is_admin or permissions["allow_customer"],
		"partner_contribution": is_admin or permissions["allow_contribution"],
		"partner_local_payment": is_admin or permissions["allow_local_payment"],
		"site_creation": is_admin
		or permissions["allow_site_creation"]
		or permissions["allow_creation_on_servers"],
		"bench_creation": is_admin
		or permissions["allow_bench_creation"]
		or permissions["allow_creation_on_servers"],
		"server_creation": is_admin or permissions["allow_server_creation"],
	}
	frappe.cache.set_value(cache_key, result, expires_in_sec=60 * 5)
	return result


@frappe.whitelist()
def get_user_ssh_keys():
	return frappe.db.get_list(
		"User SSH Key",
		{"is_removed": 0, "user": frappe.session.user},
		["name", "ssh_fingerprint", "creation", "is_default"],
		order_by="creation desc",
	)


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=20, seconds=60 * 60)
def is_2fa_enabled(user: str) -> bool:
	return bool(frappe.db.get_value("User 2FA", user, "enabled"))


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=5, seconds=60 * 60)
def verify_2fa(user, totp_code):
	user_totp_secret = get_decrypted_password("User 2FA", user, "totp_secret")
	verified = pyotp.TOTP(user_totp_secret).verify(totp_code)

	if verified:
		frappe.db.set_value("User 2FA", user, "last_verified_at", frappe.utils.now())
	else:
		frappe.throw("Invalid 2FA code", frappe.AuthenticationError)

	return verified


@frappe.whitelist()
def get_2fa_qr_code_url():
	"""Get the QR code URL for 2FA provisioning"""

	if frappe.db.exists("User 2FA", frappe.session.user):
		user_totp_secret = get_decrypted_password("User 2FA", frappe.session.user, "totp_secret")
	else:
		user_totp_secret = pyotp.random_base32()
		frappe.get_doc(
			{
				"doctype": "User 2FA",
				"user": frappe.session.user,
				"totp_secret": user_totp_secret,
			}
		).insert()

	return pyotp.totp.TOTP(user_totp_secret).provisioning_uri(
		name=frappe.session.user, issuer_name="Frappe Cloud"
	)


@frappe.whitelist()
def enable_2fa(totp_code):
	"""Enable 2FA for the user after verifying the TOTP code"""

	two_fa = frappe.get_doc("User 2FA", frappe.session.user)

	user_totp_secret = get_decrypted_password("User 2FA", frappe.session.user, "totp_secret")

	if not pyotp.totp.TOTP(user_totp_secret).verify(totp_code):
		frappe.throw(
			f"The code is incorrect or has expired. Please enter the current 6-digit code from your authenticator app. {docs.doc_link(docs.TWO_FACTOR_AUTH)}."
		)

	two_fa.enabled = 1

	if not two_fa.recovery_codes:
		for recovery_code in two_fa.generate_recovery_codes():
			two_fa.append(
				"recovery_codes",
				{"code": recovery_code},
			)

	two_fa.mark_recovery_codes_viewed()
	two_fa.save()

	try:
		from frappe.sessions import clear_sessions

		clear_sessions(keep_current=True)
	except Exception as e:
		log_error(
			"2FA Enable: Failed clearing other sessions",
			data=e,
			reference_doctype="User 2FA",
			reference_name=two_fa.name,
		)

	return [
		get_decrypted_password("User 2FA Recovery Code", recovery_code.name, "code")
		for recovery_code in two_fa.recovery_codes
		if not recovery_code.used_at
	]


@frappe.whitelist()
def disable_2fa(totp_code):
	"""Disable 2FA for the user after verifying the TOTP code"""

	if frappe.db.exists("User 2FA", frappe.session.user):
		user_totp_secret = get_decrypted_password("User 2FA", frappe.session.user, "totp_secret")
	else:
		frappe.throw(f"2FA is not enabled for {frappe.session.user}")

	if pyotp.totp.TOTP(user_totp_secret).verify(totp_code):
		# Save the doc, not set_value, so the version log records it
		two_fa = frappe.get_doc("User 2FA", frappe.session.user)
		two_fa.enabled = 0
		two_fa.save()
	else:
		frappe.throw(
			f"The code is incorrect or has expired. Please enter the current 6-digit code from your authenticator app. {docs.doc_link(docs.TWO_FACTOR_AUTH)}."
		)


@frappe.whitelist()
def set_2fa_recovery_code_reminders(enabled: bool | str):
	"""Turn the reminders to review 2FA recovery codes on or off.

	The switch sends "true" / "false" as strings. This module postpones
	annotations, so frappe skips its own type casting and we cast here.
	"""

	if not frappe.db.exists("User 2FA", frappe.session.user):
		frappe.throw(f"2FA is not enabled for {frappe.session.user}")

	frappe.db.set_value(
		"User 2FA",
		frappe.session.user,
		"unsubscribed_from_recovery_code_reminders",
		not frappe.utils.sbool(enabled),
	)


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=5, seconds=60 * 60)
def recover_2fa(user: str, recovery_code: str):
	"""Recover 2FA using a recovery code."""
	# Get the User 2FA document.
	two_fa = frappe.get_doc("User 2FA", user)

	# Check if the user has 2FA enabled.
	if not two_fa.enabled:
		frappe.throw(f"2FA is not enabled for {user}")

	# Get valid recovery code doc.
	code: "User2FARecoveryCode" | None = None
	for code_doc in two_fa.recovery_codes:
		decrypted_code = get_decrypted_password("User 2FA Recovery Code", code_doc.name, "code")
		if decrypted_code == recovery_code and not code_doc.used_at:
			code = code_doc
			break

	# If no valid recovery code found, throw an error.
	if not code:
		frappe.throw("Invalid or used recovery code")
	assert code is not None
	# Mark the recovery code as used.
	code.used_at = frappe.utils.now_datetime()

	# Disable 2FA and save the document.
	two_fa.enabled = 0
	two_fa.save(ignore_permissions=True)


@frappe.whitelist()
def get_2fa_recovery_codes(verification_code: int):
	"""Get the recovery codes for the user."""

	if not frappe.db.exists("User 2FA", {"user": frappe.session.user, "enabled": 1}):
		frappe.throw("2FA is not enabled for this user")

	code = OneTimePassword(otp_purpose.TWO_FACTOR_RECOVERY, frappe.session.user)
	if not code.consume(verification_code):
		frappe.throw("Invalid OTP. Please try again.")

	# Get the User 2FA document.
	two_fa = frappe.get_doc("User 2FA", frappe.session.user)

	# Decrypt recovery codes for the user.
	recovery_codes = [
		get_decrypted_password("User 2FA Recovery Code", recovery_code.name, "code")
		for recovery_code in two_fa.recovery_codes
		if not recovery_code.used_at
	]

	# Add a timestamp for when the recovery codes were last viewed.
	two_fa.mark_recovery_codes_viewed()
	two_fa.save()

	# Return the recovery codes.
	return recovery_codes


@frappe.whitelist()
def reset_2fa_recovery_codes():
	"""Reset the recovery codes for the user."""

	# Check if the user has 2FA enabled.
	if not frappe.db.exists("User 2FA", frappe.session.user):
		frappe.throw("2FA is not enabled for this user")

	# Get the User 2FA document.
	two_fa = frappe.get_doc("User 2FA", frappe.session.user)

	# Clear existing recovery codes.
	two_fa.recovery_codes = []
	recovery_codes = list(two_fa.generate_recovery_codes())

	# Add new recovery codes.
	for recovery_code in recovery_codes:
		two_fa.append(
			"recovery_codes",
			{"code": recovery_code},
		)

	# Update time and save the document.
	two_fa.mark_recovery_codes_viewed()
	two_fa.save()

	# Return the new recovery codes.
	return recovery_codes


@frappe.whitelist()
def get_user_banners():
	team = get_current_team()

	Site = frappe.qb.DocType("Site")
	Server = frappe.qb.DocType("Server")

	user_sites = (
		frappe.qb.from_(Site)
		.select(Site.name, Site.server, Site.cluster)
		.where((Site.team == team) & Site.status.notin(["Archived", "Suspended"]))
	).run(as_dict=True)

	user_servers = (
		frappe.qb.from_(Server)
		.select(Server.name, Server.cluster)
		.where(
			Server.status.notin(["Archived"])
			& (
				(Server.team == team)
				| (
					Server.name.isin(
						[site.get("server") for site in user_sites if site.get("server")] or [""]
					)
				)
			)
		)
	).run(as_dict=True)

	user_clusters = [
		resource.get("cluster") for resource in [*user_sites, *user_servers] if resource.get("cluster")
	]

	# flatten for easy access
	user_sites = [site.get("name") for site in user_sites]
	user_servers = [server.get("name") for server in user_servers]

	DashboardBanner = frappe.qb.DocType("Dashboard Banner")
	DashboardBannerTeam = frappe.qb.DocType("Dashboard Banner Team")
	DashboardBannerSite = frappe.qb.DocType("Dashboard Banner Site")
	DashboardBannerServer = frappe.qb.DocType("Dashboard Banner Server")
	DashboardBannerCluster = frappe.qb.DocType("Dashboard Banner Cluster")
	now = frappe.utils.now()

	# fetch all enabled banners for this user
	all_enabled_banners = (
		frappe.qb.from_(DashboardBanner)
		.left_join(DashboardBannerTeam)
		.on(DashboardBannerTeam.parent == DashboardBanner.name)
		.left_join(DashboardBannerSite)
		.on(DashboardBannerSite.parent == DashboardBanner.name)
		.left_join(DashboardBannerServer)
		.on(DashboardBannerServer.parent == DashboardBanner.name)
		.left_join(DashboardBannerCluster)
		.on(DashboardBannerCluster.parent == DashboardBanner.name)
		.select(
			DashboardBanner.star,
			DashboardBannerServer.server,
			DashboardBannerSite.site,
			DashboardBannerCluster.cluster,
		)
		.where(
			((DashboardBanner.enabled == 1) & (DashboardBanner.is_scheduled == 0))
			| (
				(DashboardBanner.enabled == 1)
				& (DashboardBanner.is_scheduled == 1)
				& (DashboardBanner.scheduled_start_time <= now)
				& (DashboardBanner.scheduled_end_time >= now)
			)
		)
		.where(
			(DashboardBanner.is_global == 1)
			| (
				(DashboardBanner.type_of_scope == "Site")
				& (DashboardBannerSite.site.isin(user_sites or [""]))
			)
			| (
				(DashboardBanner.type_of_scope == "Server")
				& (DashboardBannerServer.server.isin(user_servers or [""]))
			)
			| (
				(DashboardBanner.type_of_scope == "Cluster")
				& (DashboardBannerCluster.cluster.isin(user_clusters or [""]))
			)
			| ((DashboardBanner.type_of_scope == "Team") & (DashboardBannerTeam.team == team))
		)
		.run(as_dict=True)
	)

	banners = {}
	for row in all_enabled_banners:
		name = row["name"]

		if name not in banners:
			banners[name] = {
				"name": name,
				"type": row.get("type"),
				"title": row.get("title"),
				"message": row.get("message"),
				"help_url": row.get("help_url"),
				"has_action": row.get("has_action"),
				"action_label": row.get("action_label"),
				"action_script": row.get("action_script"),
				"type_of_scope": row.get("type_of_scope"),
				"is_dismissible": row.get("is_dismissible"),
				"is_global": row.get("is_global"),
				"cluster": [],
				"server": [],
				"site": [],
			}

		if row.get("server") and row["server"] not in banners[name]["server"]:
			banners[name]["server"].append(row["server"])

		if row.get("site") and row["site"] not in banners[name]["site"]:
			banners[name]["site"].append(row["site"])

		if row.get("cluster") and row["cluster"] not in banners[name]["cluster"]:
			banners[name]["cluster"].append(row["cluster"])

	all_enabled_banners = list(banners.values())

	# [privacy] remove from payload: sites or private servers not owned by user
	def remove_sensitive_info(banner: dict):
		banner.update(
			{
				"site": list(set(user_sites) & set(banner.get("site", []) or [])),
				"server": list(set(user_servers) & set(banner.get("server", []) or [])),
				"cluster": list(set(user_clusters) & set(banner.get("cluster", []) or [])),
			}
		)
		return banner

	all_enabled_banners = [remove_sensitive_info(b) for b in all_enabled_banners]

	# filter out dismissed banners
	banner_dismissals_by_user = frappe.get_all(
		"Dashboard Banner Dismissal",
		filters={"user": frappe.session.user, "parent": ["in", [b["name"] for b in all_enabled_banners]]},
		fields=["parent"],
		pluck=True,
	)

	# visible banners
	return [banner for banner in all_enabled_banners if banner["name"] not in banner_dismissals_by_user]


@frappe.whitelist()
def dismiss_banner(banner_name):
	user = frappe.session.user
	banner = frappe.get_doc("Dashboard Banner", banner_name)
	if banner and banner.is_dismissible and not banner.is_global:
		banner.append(
			"user_dismissals",
			{
				"user": user,
				"dismissed_at": frappe.utils.now(),
				"parent": banner_name,
			},
		)
		banner.save()
		return True
	return False


# Not available for Telangana, Ladakh, and Other Territory
STATE_PINCODE_MAPPING = {
	"Jammu and Kashmir": (180, 194),
	"Himachal Pradesh": (171, 177),
	"Punjab": (140, 160),
	"Chandigarh": ((140, 140), (160, 160)),
	"Uttarakhand": (244, 263),
	"Haryana": (121, 136),
	"Delhi": (110, 110),
	"Rajasthan": (301, 345),
	"Uttar Pradesh": (201, 285),
	"Bihar": (800, 855),
	"Sikkim": (737, 737),
	"Arunachal Pradesh": (790, 792),
	"Nagaland": (797, 798),
	"Manipur": (795, 795),
	"Mizoram": (796, 796),
	"Tripura": (799, 799),
	"Meghalaya": (793, 794),
	"Assam": (781, 788),
	"West Bengal": (700, 743),
	"Jharkhand": (813, 835),
	"Odisha": (751, 770),
	"Chhattisgarh": (490, 497),
	"Madhya Pradesh": (450, 488),
	"Gujarat": (360, 396),
	"Dadra and Nagar Haveli and Daman and Diu": ((362, 362), (396, 396)),
	"Maharashtra": (400, 445),
	"Karnataka": (560, 591),
	"Goa": (403, 403),
	"Lakshadweep Islands": (682, 682),
	"Kerala": (670, 695),
	"Tamil Nadu": (600, 643),
	"Puducherry": ((533, 533), (605, 605), (607, 607), (609, 609), (673, 673)),
	"Andaman and Nicobar Islands": (744, 744),
	"Andhra Pradesh": (500, 535),
}
