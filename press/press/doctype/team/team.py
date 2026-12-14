# Copyright (c) 2020, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

import os
from hashlib import blake2b
from typing import TYPE_CHECKING

import frappe
import frappe.utils
from frappe import _
from frappe.contacts.address_and_contact import load_address_and_contact
from frappe.core.utils import find
from frappe.model.document import Document
from frappe.query_builder.functions import Count, GroupConcat, Sum
from frappe.rate_limiter import rate_limit
from frappe.utils import add_to_date, get_fullname, get_last_day, get_url_to_form, getdate, random_string

from press.access.staff_roles import safe_for_readers
from press.access.utils import is_outside_employee
from press.api.client import dashboard_whitelist
from press.exceptions import FrappeioServerNotSet
from press.guards import role_guard
from press.guards.team_guard import only_admin
from press.partner.doctype.partner_onboarding.partner_onboarding import has_partner_onboarding
from press.press.doctype.account_request.account_request import AccountRequest
from press.press.doctype.communication_info.communication_info import get_communication_info
from press.press.doctype.telegram_message.telegram_message import TelegramMessage
from press.utils import get_valid_teams_for_user, has_role, log_error
from press.utils import is_admin_user as check_is_admin_user
from press.utils import is_team_owner as check_is_team_owner
from press.utils.billing import (
	get_frappe_io_connection,
	get_razorpay_client,
	get_stripe,
	is_frappe_auth_disabled,
	process_micro_debit_test_charge,
)
from press.utils.jobs import has_job_timeout_exceeded
from press.utils.telemetry import capture, capture_pulse
from press.utils.user import is_desk_user

from .team_members import get_invitations, get_roles

if TYPE_CHECKING:
	from press.press.doctype.account_request.account_request import AccountRequest

# Credits a team has to hold before it may buy a server, unless servers have
# been enabled for it outright. Currencies not listed here are not held to it.
SERVER_CREDIT_THRESHOLD = {"USD": 200, "INR": 16000}


# Team with a Beginner tier upgrades to Growth tier when card is added
# Teams without a card stay on Beginner.
TIER_AFTER_CARD_ADDED = "Growth"


def upgrade_beginner_tier_for_new_card(team_name):
	tier, apply_limits = frappe.db.get_value("Team", team_name, ["tier", "apply_limits"])
	if not apply_limits or tier != "Beginner":
		return
	new_limit = frappe.db.get_value("Team Tier", TIER_AFTER_CARD_ADDED, "amount")
	frappe.db.set_value("Team", team_name, {"tier": TIER_AFTER_CARD_ADDED, "spending_limit": new_limit})


class Team(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from press.press.doctype.child_team_member.child_team_member import ChildTeamMember
		from press.press.doctype.communication_info.communication_info import CommunicationInfo
		from press.press.doctype.invoice_discount.invoice_discount import InvoiceDiscount
		from press.press.doctype.team_member.team_member import TeamMember

		account_request: DF.Link | None
		apply_limits: DF.Check
		apply_npo_discount: DF.Check
		banned: DF.Check
		benches_enabled: DF.Check
		billing_address: DF.Link | None
		billing_name: DF.Data | None
		billing_team: DF.Link | None
		child_team_members: DF.Table[ChildTeamMember]
		code_servers_enabled: DF.Check
		communication_infos: DF.Table[CommunicationInfo]
		company_logo: DF.Attach | None
		company_name: DF.Data | None
		country: DF.Link | None
		currency: DF.Link | None
		customers: DF.SmallText | None
		database_access_enabled: DF.Check
		default_payment_method: DF.Link | None
		default_razorpay_mandate: DF.Link | None
		discounts: DF.Table[InvoiceDiscount]
		enable_inplace_updates: DF.Check
		enable_performance_tuning: DF.Check
		enabled: DF.Check
		end_date: DF.Date | None
		enforce_2fa: DF.Check
		erpnext_partner: DF.Check
		extend_payment_due_suspension: DF.Check
		frappe_partnership_date: DF.Date | None
		free_account: DF.Check
		free_credits_allocated: DF.Check
		github_access_token: DF.Data | None
		github_installations_enabled: DF.Check
		hybrid_servers_enabled: DF.Check
		introduction: DF.SmallText | None
		is_code_server_user: DF.Check
		is_developer: DF.Check
		is_frappe_compute_internal_user: DF.Check
		is_saas_user: DF.Check
		is_trusted_team: DF.Check
		is_us_eu: DF.Check
		last_used_team: DF.Link | None
		monthly_alert_threshold: DF.Currency
		mpesa_enabled: DF.Check
		mpesa_phone_number: DF.Data | None
		mpesa_tax_id: DF.Data | None
		parent_team: DF.Link | None
		partner_commission: DF.Percent
		partner_email: DF.Data | None
		partner_manager: DF.Link | None
		partner_referral_code: DF.Data | None
		partner_status: DF.Literal["Active", "Inactive"]
		partner_tier: DF.Link | None
		partnership_date: DF.Date | None
		payment_mode: DF.Literal["", "Card", "Prepaid Credits", "Paid By Partner", "UPI Autopay"]
		phone_number: DF.Phone | None
		razorpay_customer_id: DF.Data | None
		razorpay_enabled: DF.Check
		receive_budget_alerts: DF.Check
		referrer_id: DF.Data | None
		relaxed_permissions: DF.Check
		security_portal_enabled: DF.Check
		self_hosted_servers_enabled: DF.Check
		send_notifications: DF.Check
		servers_enabled: DF.Check
		skip_backups: DF.Check
		skip_onboarding: DF.Check
		spending_limit: DF.Currency
		ssh_access_enabled: DF.Check
		start_date: DF.Date | None
		stripe_customer_id: DF.Data | None
		team_members: DF.Table[TeamMember]
		team_title: DF.Data | None
		tier: DF.Link | None
		troubleshoot_enabled: DF.Check
		upi_autopay_enabled: DF.Check
		user: DF.Link | None
		via_erpnext: DF.Check
		website_link: DF.Data | None
	# end: auto-generated types

	dashboard_fields = (
		"enabled",
		"team_title",
		"user",
		"partner_email",
		"erpnext_partner",
		"enforce_2fa",
		"billing_team",
		"team_members",
		"child_team_members",
		"country",
		"currency",
		"payment_mode",
		"default_payment_method",
		"skip_backups",
		"is_saas_user",
		"billing_name",
		"referrer_id",
		"partner_referral_code",
		"parent_team",
		"is_developer",
		"enable_performance_tuning",
		"enable_inplace_updates",
		"servers_enabled",
		"benches_enabled",
		"mpesa_tax_id",
		"mpesa_phone_number",
		"mpesa_enabled",
		"razorpay_enabled",
		"account_request",
		"partner_status",
		"receive_budget_alerts",
		"monthly_alert_threshold",
		"company_name",
		"company_logo",
		"hybrid_servers_enabled",
		"relaxed_permissions",
		"github_installations_enabled",
		"troubleshoot_enabled",
		"upi_autopay_enabled",
		"default_razorpay_mandate",
		"tier",
	)

	# Everything else about a team moves through billing, onboarding or an
	# explicit action, not through `set_value`.
	dashboard_editable_fields = (
		"benches_enabled",
		"enforce_2fa",
		"is_developer",
		"monthly_alert_threshold",
		"receive_budget_alerts",
		"relaxed_permissions",
		"servers_enabled",
	)

	def get_doc(self, doc):
		if (
			not frappe.local.system_user()
			and self.user != frappe.session.user
			and frappe.session.user not in self.get_user_list()
		):
			frappe.throw("You are not allowed to access this document")  # nosemgrep

		user = frappe.db.get_value(
			"User",
			frappe.session.user,
			["name", "first_name", "last_name", "user_image", "user_type", "email", "api_key"],
			as_dict=True,
		)
		two_fa = (
			frappe.db.get_value(
				"User 2FA",
				{"user": user.name},
				["enabled", "unsubscribed_from_recovery_code_reminders"],
				as_dict=True,
			)
			or frappe._dict()
		)
		user.is_2fa_enabled = two_fa.enabled
		user.unsubscribed_from_recovery_code_reminders = two_fa.unsubscribed_from_recovery_code_reminders
		doc.user_info = user
		doc.balance = self.get_balance()
		doc.is_desk_user = user.user_type == "System User"
		# The dashboard loads the team it works in, so the roles checked are this team's
		doc.can_use_troubleshoot = self.can_use_troubleshoot() and role_guard.allows("allow_troubleshoot")
		doc.is_support_agent = has_role("Press Employee")
		doc.can_request_access = has_role("Press Employee")
		doc.valid_teams = get_valid_teams_for_user(frappe.session.user)
		doc.onboarding = self.get_onboarding()
		doc.billing_info = self.billing_info()
		doc.billing_details = self.billing_details()
		doc.trial_sites = self.get_trial_sites()
		doc.pending_site_request = self.get_pending_saas_site_request()
		doc.payment_method = frappe.db.get_value(
			"Stripe Payment Method",
			{"team": self.name, "name": self.default_payment_method},
			[
				"name",
				"last_4",
				"name_on_card",
				"expiry_month",
				"expiry_year",
				"brand",
				"stripe_mandate_id",
			],
			as_dict=True,
		)
		doc.communication_infos = self.get_communication_infos()
		doc.receive_budget_alerts = self.receive_budget_alerts
		doc.monthly_alert_threshold = self.monthly_alert_threshold
		doc.apply_limits = self.apply_limits
		doc.spending_limit = self.spending_limit
		doc.total_subscribed_amount = self.total_subscribed_amount()
		doc.is_binlog_indexer_enabled = not frappe.db.get_single_value(
			"Press Settings", "disable_binlog_indexer_service", cache=True
		)

		doc.has_partner_onboarding = has_partner_onboarding(self.name)

	def onload(self):
		load_address_and_contact(self)

	@frappe.whitelist()
	@safe_for_readers
	def get_home_data(self):
		return {
			"sites": frappe.db.get_all(
				"Site",
				{"team": self.name, "status": ["!=", "Archived"]},
				["name", "host_name", "status"],
			),
		}

	def before_validate(self):
		self.perm_team_settings()
		self.perm_team_members()

	def perm_team_settings(self):
		"""
		Only the team owner, admins and staff in desk can change the settings
		that the dashboard edits, such as 2FA enforcement and relaxed permissions.
		"""
		if self.flags.ignore_permissions or self.is_new():
			return
		if not any(self.has_value_changed(field) for field in self.dashboard_editable_fields):
			return
		if is_desk_user() or self.is_team_owner() or self.is_admin_user():
			return
		frappe.throw(
			_(
				"Only team owner or admins can change team settings. Please contact your team admin for the same."
			),
			frappe.PermissionError,
		)

	def perm_team_members(self):
		"""
		Prevent unauthorized users from changing team members. Only team owner
		or admins must be able to change team members as it can lead to
		security implications and unauthorized access to team resources.
		"""
		if self.flags.ignore_permissions:
			return
		if self.is_new():
			return
		if not self.has_team_members_changed():
			return
		if "System Manager" in frappe.get_roles() or self.is_team_owner() or self.is_admin_user():
			return
		frappe.throw(
			_(
				"Only team owner or admins can make changes to team members. Please contact your team admin for the same."
			),
			frappe.PermissionError,
		)

	def has_team_members_changed(self) -> bool:
		# has_value_changed compares child rows by identity, so it is true on every save
		previous = self.get_doc_before_save()
		return not previous or get_member_access(previous) != get_member_access(self)

	def validate(self):
		self.validate_duplicate_members()
		self.set_team_currency()
		self.set_default_user()
		self.set_billing_name()
		self.set_partner_email()
		self.unset_saas_team_type_if_required()
		self.validate_disable()
		self.validate_billing_team()
		self.reject_reenabling_team_for_banned_team()
		if self.enabled and self.has_value_changed("enabled"):
			self.validate_not_being_deleted()

	def before_insert(self):
		self.currency = "INR" if self.country == "India" else "USD"

		if not self.referrer_id:
			self.set_referrer_id()

	def set_referrer_id(self):
		h = blake2b(digest_size=4)
		h.update(self.user.encode())
		self.referrer_id = h.hexdigest()

	def set_partner_email(self):
		if self.erpnext_partner and not self.partner_email:
			self.partner_email = self.user

	def validate_disable(self):
		if self.has_value_changed("enabled") and self.enabled == 0 and has_unsettled_invoices(self.name):
			frappe.throw(
				"Cannot disable team with Draft or Unpaid invoices. Please finalize and settle the pending invoices first"
			)

	def validate_billing_team(self):
		if self.billing_team and self.payment_mode != "Paid By Partner":
			self.billing_team = ""

		if not (self.billing_team and self.payment_mode == "Paid By Partner"):
			return

		if self.payment_mode == "Paid By Partner" and not self.billing_team:
			frappe.throw(
				"<b>Billing Team is mandatory</b> for Paid By Partner payment mode. Please add a billing team from the Billing Dashboard."
			)

		if self.payment_mode == "Paid By Partner" and has_unsettled_invoices(self.name):
			frappe.throw(
				"Cannot set payment mode to Paid By Partner. Please finalize and settle the pending invoices first"
			)

	def reject_reenabling_team_for_banned_team(self):
		if self.has_value_changed("enabled") and self.enabled == 1 and self.banned:
			frappe.throw(f"{self.user} is banned. Please signup with a different email or contact support.")

	def delete(self, force=False, workflow=False):
		if not (force or workflow):
			frappe.throw(
				f"You are only deleting the Team Document for {self.name}. To continue to"
				" do so, pass force=True with this call. Else, pass workflow=True to raise"
				" a Team Deletion Request to trigger complete team deletion process."
			)

		if force:
			return super().delete()

		if workflow:
			return frappe.get_doc({"doctype": "Team Deletion Request", "team": self.name}).insert()

		frappe.throw(
			f"You are only deleting the Team Document for {self.name}. To continue to"
			" do so, pass force=True with this call. Else, pass workflow=True to raise"
			" a Team Deletion Request to trigger complete team deletion process."
		)
		return None

	def disable_account(self):
		self.suspend_sites("Account disabled")
		self.cancel_razorpay_mandates()
		self.enabled = False
		self.save()
		self.add_comment("Info", "disabled account")

	def cancel_razorpay_mandates(self):
		mandates = frappe.get_all(
			"Razorpay Mandate",
			filters={"team": self.name, "status": ("in", ["Active", "Pending"])},
			pluck="name",
		)
		for mandate_name in mandates:
			mandate = frappe.get_doc("Razorpay Mandate", mandate_name)
			mandate.cancel("Team account disabled")

	def validate_not_being_deleted(self):
		from press.press.doctype.team_deletion_request.access import is_team_marked_for_deletion

		if is_team_marked_for_deletion(str(self.name)):
			frappe.throw(_("Cannot enable a team marked for deletion"))

	def validate_accepts_new_members(self):
		"""An invitation sent before the deletion was confirmed must not add a member after it."""
		from press.press.doctype.team_deletion_request.access import is_team_marked_for_deletion

		if is_team_marked_for_deletion(str(self.name)):
			frappe.throw(_("Cannot add members to a team marked for deletion"))

	def enable_account(self):
		self.validate_not_being_deleted()
		self.unsuspend_sites("Account enabled")
		self.enabled = True
		self.save()
		self.add_comment("Info", "enabled account")

	@classmethod
	def create_new(
		cls,
		account_request: AccountRequest,
		first_name: str,
		last_name: str,
		password: str | None = None,
		country: str | None = None,
		phone: str | None = None,
		is_us_eu: bool = False,
		via_erpnext: bool = False,
		user_exists: bool = False,
	):
		"""Create new team along with user (user created first)."""
		full_phone = phone or None

		team: "Team" = frappe.get_doc(
			{
				"doctype": "Team",
				"user": account_request.email,
				"country": country,
				"phone_number": full_phone,
				"enabled": 1,
				"via_erpnext": via_erpnext,
				"is_us_eu": is_us_eu,
				"account_request": account_request.name,
			}
		)

		if not user_exists:
			user = team.create_user(first_name, last_name, account_request.email, password)
		else:
			user = frappe.get_doc("User", account_request.email)

		if frappe.db.exists("Team", {"user": user.name}):
			frappe.throw("You have already an account with same email. Please login using the same email.")

		team.team_title = "Parent Team"
		team.apply_limits = 1
		team.spending_limit = 100  # default spending limit for new teams, can be updated later by team admin
		team.tier = "Beginner"
		team.insert(ignore_permissions=True, ignore_links=True)
		team.append("team_members", {"user": user.name})
		if account_request.invited_by_parent_team:
			team.parent_team = account_request.invited_by

		if account_request.product_trial:
			team.is_saas_user = 1

		team.save(ignore_permissions=True)

		team.create_stripe_customer()

		if account_request.referrer_id:
			team.create_referral_bonus(account_request.referrer_id)

		if not team.via_erpnext and not account_request.invited_by_parent_team:
			team.create_upcoming_invoice()

		account_request.stitch_pulse_identity(team.name)
		return team

	@staticmethod
	def create_user(first_name=None, last_name=None, email=None, password=None):
		# These roles are basic and necessary for every user.
		basic_roles = ("Press User",)
		user = frappe.new_doc("User")
		user.first_name = first_name
		user.last_name = last_name
		user.email = email
		user.owner = email
		user.new_password = password
		user.append_roles(*basic_roles)
		user.flags.no_welcome_mail = True
		user.save(ignore_permissions=True)
		return user

	def create_user_for_member(
		self,
		first_name=None,
		last_name=None,
		email=None,
		password=None,
		press_roles=None,
		skip_validations=False,
		role=None,
	):
		self.validate_accepts_new_members()
		user = frappe.db.get_value("User", email, ["name"], as_dict=True)
		if not user:
			user = self.create_user(first_name, last_name, email, password)

		self.append("team_members", {"user": user.name, "role": role})
		self.save(ignore_permissions=True)

		for press_role in press_roles or []:
			frappe.get_doc("Press Role", press_role).add_user(
				user.name,
				skip_validations=skip_validations,
			)

	@dashboard_whitelist()
	@only_admin(
		team=lambda document, _: str(document.name),
		# Members may remove themselves (the leave_team flow).
		skip=lambda _, arguments: arguments["member"] == frappe.session.user,
	)
	def remove_team_member(self, member):
		member_to_remove = find(self.team_members, lambda x: x.user == member)
		if member_to_remove:
			self.remove(member_to_remove)

			PressRole = frappe.qb.DocType("Press Role")
			PressRoleUser = frappe.qb.DocType("Press Role User")
			roles = (
				frappe.qb.from_(PressRole)
				.join(PressRoleUser)
				.on((PressRoleUser.parent == PressRole.name) & (PressRoleUser.user == member))
				.where(PressRole.team == self.name)
				.select(PressRole.name)
				.run(as_dict=True, pluck="name")
			)

			for role in roles:
				frappe.get_doc("Press Role", role).remove_user(member)
		else:
			frappe.throw(f"Team member {frappe.bold(member)} does not exists")

		self.save(ignore_permissions=True)

	def set_billing_name(self):
		if not self.billing_name:
			self.billing_name = frappe.utils.get_fullname(self.user)

	def unset_saas_team_type_if_required(self):
		if (self.servers_enabled or self.benches_enabled) and self.is_saas_user:
			self.is_saas_user = 0

	def set_default_user(self):
		if not self.user and self.team_members:
			self.user = self.team_members[0].user

	def set_team_currency(self):
		if not self.currency and self.country:
			self.currency = "INR" if self.country == "India" else "USD"

	def get_user_list(self):
		return [row.user for row in self.team_members]

	def get_users_only_in_this_team(self):
		return [
			user
			for user in self.get_user_list()
			if not frappe.db.exists("Team Member", {"user": user, "parent": ("!=", self.name)})
		]

	def validate_duplicate_members(self):
		team_users = self.get_user_list()
		duplicate_members = [m for m in team_users if team_users.count(m) > 1]
		duplicate_members = list(set(duplicate_members))
		if duplicate_members:
			frappe.throw(
				_("Duplicate Team Members: {0}").format(", ".join(duplicate_members)),
				frappe.DuplicateEntryError,
			)

	def has_recent_pending_payment(self) -> bool:
		"""Returns True if there's a Razorpay payment authorized in the last 5 minutes
		but not yet captured (webhook is still in processing state)."""
		return bool(
			frappe.db.exists(
				"Razorpay Payment Record",
				{
					"team": self.name,
					"status": "Pending",
					"creation": (">", frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-5)),
				},
			)
		)

	def validate_payment_mode(self):  # noqa: C901
		if not self.payment_mode and self.get_balance() > 0:
			self.payment_mode = "Prepaid Credits"

		if self.has_value_changed("payment_mode"):
			if self.payment_mode == "Card":
				if frappe.db.count("Stripe Payment Method", {"team": self.name}) == 0:
					frappe.throw("No card added. Please add a card to your account.")
				upgrade_beginner_tier_for_new_card(self.name)
			# This check to verify recent pending payment is added to avoid validation issue when updating team doctype with payment mode as credits without balance as transaction is on going
			if (
				self.payment_mode == "Prepaid Credits"
				and self.get_balance() <= 0
				and not self.has_recent_pending_payment()
			):
				frappe.throw(
					"Currently, account does not have sufficient balance. Please make sure you have sufficient balance in your account."
				)

		if not self.is_new() and not self.default_payment_method:
			# Keep the cards in step with the team, also when staff without billing access save it
			frappe.db.set_value(
				"Stripe Payment Method", {"team": self.name, "is_default": 1}, "is_default", 0
			)

		# Telemetry: Payment Mode Changed Event (Only for teams which have came through FC Signup and not via invite)
		if self.has_value_changed("payment_mode") and self.payment_mode and self.account_request:
			old_doc = self.get_doc_before_save()
			# Validate that the team has no payment method set previously
			if (not old_doc) or (not old_doc.payment_mode):
				ar: "AccountRequest" = frappe.get_doc("Account Request", self.account_request)
				# Only capture if it's not a saas signup or invited by parent team
				if not (ar.is_saas_signup() or ar.invited_by_parent_team):
					capture("added_card_or_prepaid_credits", "fc_signup", self.user)

	def on_update(self):
		if not self.enabled:
			return

		self.validate_payment_mode()
		self.update_draft_invoice_payment_mode()
		self.check_budget_alert_threshold()
		self.update_tier_limit()

		if (
			not self.is_new()
			and self.billing_name
			and not frappe.conf.allow_tests
			and self.has_value_changed("billing_name")
		):
			self.update_billing_details_on_frappeio()

		if self.has_value_changed("is_trusted_team"):
			frappe.cache().hdel("setup_intent", self.name)

	def update_draft_invoice_payment_mode(self):
		if self.has_value_changed("payment_mode"):
			draft_invoices = frappe.get_all(
				"Invoice", filters={"docstatus": 0, "team": self.name}, pluck="name"
			)

			for invoice in draft_invoices:
				frappe.db.set_value("Invoice", invoice, "payment_mode", self.payment_mode)

	def check_budget_alert_threshold(self):
		if self.receive_budget_alerts and self.has_value_changed("monthly_alert_threshold"):
			frappe.db.set_value(
				"Invoice",
				{"team": self.name, "docstatus": 0, "due_date": get_last_day(getdate())},
				"budget_alert_sent",
				0,
			)

	def total_subscribed_amount(self):
		from frappe.utils import flt

		subscriptions = frappe.get_all(
			"Subscription",
			{"team": self.name, "enabled": 1},
			["name", "plan_type", "plan", "additional_storage"],
		)
		total = 0
		for sub in subscriptions:
			if not sub.plan_type or not sub.plan:
				continue
			if sub.plan_type == "S3 Storage Plan":
				# Metered per GB stored, so there is no fixed amount subscribed to. Adding
				# the per-GB price here would read as a monthly commitment.
				continue
			if sub.plan_type == "Server Storage Plan":
				total += (frappe.db.get_value(sub.plan_type, sub.plan, "price_usd") or 0) * flt(
					sub.additional_storage
				)
			else:
				total += frappe.db.get_value(sub.plan_type, sub.plan, "price_usd") or 0
		return total

	def update_tier_limit(self):
		if self.is_new() or not self.apply_limits:
			return

		doc_before_save = self.get_doc_before_save()
		if self.tier and doc_before_save and self.tier != doc_before_save.tier:
			new_limit = frappe.db.get_value("Team Tier", self.tier, "amount") or 100
			frappe.db.set_value("Team", self.name, "spending_limit", new_limit)

	@frappe.whitelist()
	def impersonate(self, member, reason):
		frappe.only_for("System Manager")
		member_team = frappe.db.get_value("Team Member", member, "parent")
		if member_team != self.name:
			frappe.throw("Member does not belong to this team", frappe.PermissionError)
		user = frappe.db.get_value("Team Member", member, "user")
		impersonation = frappe.get_doc(
			{
				"doctype": "Team Member Impersonation",
				"user": user,
				"impersonator": frappe.session.user,
				"team": self.name,
				"member": member,
				"reason": reason,
			}
		)
		impersonation.save()
		frappe.local.login_manager.login_as(user)

	@frappe.whitelist()
	def ban(self):
		frappe.only_for(["System Manager", "Press Support Engineer"])
		self.banned = 1
		self.enabled = 0
		linked_user = frappe.get_doc("User", self.user)
		linked_user.enabled = 0
		linked_user.save(ignore_permissions=True)
		self.save(ignore_permissions=True)
		self.suspend_sites(reason="Team banned")

	@frappe.whitelist()
	def enable_erpnext_partner_privileges(self):
		frappe.only_for(["Partner Manager", "System Manager"], message=True)
		self.erpnext_partner = 1
		if not self.partner_email:
			self.partner_email = self.user
		self.frappe_partnership_date = self.get_partnership_start_date()
		self.servers_enabled = 1
		self.partner_status = "Active"
		self.save(ignore_permissions=True)
		self.create_partner_referral_code()
		user = frappe.get_doc("User", self.user)
		user.append_roles("Partner")
		user.save(ignore_permissions=True)

	@frappe.whitelist()
	def disable_erpnext_partner_privileges(self):
		self.partner_status = "Inactive"
		self.save(ignore_permissions=True)
		frappe.get_doc("User", self.user).remove_roles("Partner")

	def create_partner_referral_code(self):
		if not self.partner_referral_code:
			self.partner_referral_code = random_string(10).upper()
			self.save(ignore_permissions=True)

	def get_partnership_start_date(self):
		if frappe.flags.in_test:
			return frappe.utils.getdate()

		if is_frappe_auth_disabled():
			return frappe.utils.getdate()

		client = get_frappe_io_connection()
		data = client.get_api(
			"frappe.client.get_value",
			{
				"doctype": "Partner",
				"fieldname": "start_date",
				"filters": frappe.as_json({"email": self.partner_email}),
			},
		)
		if not data:
			return frappe.utils.getdate()
		return frappe.utils.getdate(data.get("start_date"))

	def create_referral_bonus(self, referrer_id):
		# Get team name with this this referrer id
		referrer_team = frappe.db.get_value("Team", {"referrer_id": referrer_id})
		frappe.get_doc(
			{"doctype": "Referral Bonus", "for_team": self.name, "referred_by": referrer_team}
		).insert(ignore_permissions=True)

	def has_member(self, user):
		return user in self.get_user_list()

	def is_defaulter(self):
		if self.free_account:
			return False

		try:
			unpaid_invoices = frappe.get_all(
				"Invoice",
				{
					"status": "Unpaid",
					"team": self.name,
					"docstatus": ("<", 2),
					"type": "Subscription",
				},
				pluck="name",
			)
		except frappe.DoesNotExistError:
			return False

		return unpaid_invoices

	def has_unpaid_invoices(self):
		"""Two or more unpaid subscription invoices blocks new sites and servers, matching the New Site and New Server forms."""
		return (
			frappe.db.count("Invoice", {"team": self.name, "status": "Unpaid", "type": "Subscription"}) >= 2
		)

	def owes_subscription_invoices(self) -> bool:
		"""Any unpaid subscription invoice, the rule the suspension jobs use."""
		return bool(
			frappe.db.exists(
				"Invoice",
				{"team": self.name, "status": "Unpaid", "type": "Subscription", "docstatus": ("<", 2)},
			)
		)

	def create_stripe_customer(self):
		if not self.stripe_customer_id:
			stripe = get_stripe()
			customer = stripe.Customer.create(email=self.user, name=get_fullname(self.user))
			self.stripe_customer_id = customer.id
			self.save()

	def create_razorpay_customer(self):
		if not self.razorpay_customer_id:
			client = get_razorpay_client()
			customer = client.customer.create(
				{
					"name": self.billing_name or get_fullname(self.user),
					"email": self.user,
					"fail_existing": "0",  # Don't fail if customer already exists
					"notes": {"team": self.name},
				}
			)
			self.razorpay_customer_id = customer.get("id")
			# self.save()
			self.db_set("razorpay_customer_id", self.razorpay_customer_id, commit=True)
		return self.razorpay_customer_id

	@dashboard_whitelist()
	@safe_for_readers
	def get_communication_infos(self):
		return (
			[{"channel": c.channel, "type": c.type, "value": c.value} for c in self.communication_infos]
			if hasattr(self, "communication_infos")
			else []
		)

	@dashboard_whitelist()
	def update_communication_infos(self, values: list[dict]):
		from press.press.doctype.communication_info.communication_info import (
			update_communication_infos as update_infos,
		)

		update_infos("Team", self.name, values)

	@frappe.whitelist()
	def update_billing_details(self, billing_details):
		if self.billing_address:
			address_doc = frappe.get_doc("Address", self.billing_address)
			if (address_doc.country != billing_details.country) and (
				address_doc.country == "India" or billing_details.country == "India"
			):
				frappe.throw("Cannot change country of billing address")
		else:
			if self.account_request:
				ar: "AccountRequest" = frappe.get_doc("Account Request", self.account_request)
				if not (ar.is_saas_signup() or ar.invited_by_parent_team):
					capture("added_billing_address", "fc_signup", self.user)
			address_doc = frappe.new_doc("Address")
			address_doc.address_title = billing_details.billing_name or self.billing_name
			address_doc.append(
				"links",
				{"link_doctype": self.doctype, "link_name": self.name, "link_title": self.name},
			)

		address_doc.update(
			{
				"address_line1": billing_details.address,
				"city": billing_details.city,
				"state": billing_details.state,
				"pincode": billing_details.get("postal_code", "").strip().replace(" ", ""),
				"country": billing_details.country,
				"gstin": billing_details.gstin,
			}
		)
		address_doc.save()
		address_doc.reload()

		self.billing_name = billing_details.billing_name or self.billing_name
		self.billing_address = address_doc.name
		self.save()
		self.reload()

		self.update_billing_details_on_stripe(address_doc)
		self.update_billing_details_on_frappeio()
		self.update_billing_details_on_draft_invoices()

	def update_billing_details_on_draft_invoices(self):
		draft_invoices = frappe.get_all("Invoice", {"team": self.name, "docstatus": 0}, pluck="name")
		for draft_invoice in draft_invoices:
			# Invoice.customer_name set by Invoice.validate()
			frappe.get_doc("Invoice", draft_invoice).save()

	def update_billing_details_on_frappeio(self):
		if frappe.flags.in_install:
			return

		if is_frappe_auth_disabled():
			return

		try:
			frappeio_client = get_frappe_io_connection()
		except FrappeioServerNotSet as e:
			if frappe.conf.developer_mode or os.environ.get("CI"):
				return
			raise e

		previous_version = self.get_doc_before_save()

		if not previous_version:
			self.load_doc_before_save()
			previous_version = self.get_doc_before_save()

		previous_billing_name = previous_version.billing_name

		if previous_billing_name and previous_billing_name != self.billing_name:
			try:
				frappeio_client.rename_doc("Customer", previous_billing_name, self.billing_name)
				frappe.msgprint(f"Renamed customer from {previous_billing_name} to {self.billing_name}")
			except Exception:
				log_error("Failed to rename customer on frappe.io", traceback=frappe.get_traceback())

	def update_billing_details_on_stripe(self, address=None):
		stripe = get_stripe()
		if not address:
			address = frappe.get_doc("Address", self.billing_address)

		country_code = frappe.db.get_value("Country", address.country, "code")
		try:
			stripe.Customer.modify(
				self.stripe_customer_id,
				address={
					"line1": address.address_line1,
					"postal_code": address.pincode,
					"city": address.city,
					"state": address.state,
					"country": country_code.upper(),
				},
			)
		except Exception:
			log_error("Failed to update billing details on Stripe")

	def create_payment_method(
		self,
		payment_method_id,
		setup_intent_id,
		mandate_id,
		mandate_reference,
		set_default=False,
		verified_with_micro_charge=False,
	):
		stripe = get_stripe()
		try:
			payment_method = stripe.PaymentMethod.retrieve(payment_method_id)
		except Exception:
			log_error("Failed to retrieve Stripe payment method", traceback=frappe.get_traceback())
			frappe.throw("Could not add this card. Please try again or contact support.")

		try:
			doc = frappe.get_doc(
				{
					"doctype": "Stripe Payment Method",
					"stripe_payment_method_id": payment_method["id"],
					"last_4": payment_method["card"]["last4"],
					"name_on_card": payment_method["billing_details"]["name"],
					"expiry_month": payment_method["card"]["exp_month"],
					"expiry_year": payment_method["card"]["exp_year"],
					"brand": payment_method["card"]["brand"] or "",
					"team": self.name,
					"stripe_setup_intent_id": setup_intent_id,
					"stripe_mandate_id": mandate_id if mandate_id else None,
					"stripe_mandate_reference": mandate_reference if mandate_reference else None,
					"is_verified_with_micro_charge": verified_with_micro_charge,
				}
			)
			doc.insert()
		except Exception:
			frappe.log_error("Failed to create new Stripe Payment Method")

		# unsuspend sites on payment method added
		self.unsuspend_sites(reason="Payment method added")
		if set_default:
			doc.set_default()
			self.reload()

		self.remove_subscription_config_in_trial_sites()

		return doc

	def get_payment_methods(self):
		return frappe.db.get_all(
			"Stripe Payment Method",
			{"team": self.name},
			[
				"name",
				"last_4",
				"name_on_card",
				"expiry_month",
				"expiry_year",
				"brand",
				"is_default",
				"creation",
			],
			order_by="creation desc",
		)

	def get_past_invoices(self):
		invoices = frappe.db.get_all(
			"Invoice",
			filters={
				"team": self.name,
				"status": ("not in", ("Draft", "Refunded")),
				"docstatus": ("!=", 2),
			},
			fields=[
				"name",
				"total",
				"amount_due",
				"status",
				"type",
				"stripe_invoice_url",
				"period_start",
				"period_end",
				"due_date",
				"payment_date",
				"currency",
				"invoice_pdf",
				"due_date as date",
			],
			order_by="due_date desc",
		)

		for invoice in invoices:
			invoice.formatted_total = frappe.utils.fmt_money(invoice.total, 2, invoice.currency)
			invoice.stripe_link_expired = False
			if invoice.status == "Unpaid":
				invoice.formatted_amount_due = frappe.utils.fmt_money(invoice.amount_due, 2, invoice.currency)
				days_diff = frappe.utils.date_diff(frappe.utils.now(), invoice.due_date)
				if days_diff > 30:
					invoice.stripe_link_expired = True
		return invoices

	def allocate_credit_amount(self, amount, source, remark=None, type="Adjustment"):
		doc = frappe.get_doc(
			doctype="Balance Transaction",
			team=self.name,
			type=type,
			source=source,
			amount=amount,
			description=remark,
		)
		doc.insert(ignore_permissions=True)
		doc.submit()

		self.reload()
		if not self.payment_mode:
			self.validate_payment_mode()
			self.save(ignore_permissions=True)
		return doc

	def get_available_credits(self):
		def get_stripe_balance():
			return self.get_stripe_balance()

		return frappe.cache().hget("customer_available_credits", self.name, generator=get_stripe_balance)

	def get_stripe_balance(self):
		stripe = get_stripe()
		customer_object = stripe.Customer.retrieve(self.stripe_customer_id)
		return (customer_object["balance"] * -1) / 100

	def is_team_owner(self) -> bool:
		"""
		Checks if the current user is the owner of the team.
		"""
		return check_is_team_owner(self.name)

	def is_admin_user(self) -> bool:
		"""
		Checks if the current user has admin access in the team via roles.
		"""
		return check_is_admin_user(self.name)

	@dashboard_whitelist()
	@safe_for_readers
	def get_team_members(self):
		return get_team_members(self.name)

	@dashboard_whitelist()
	@safe_for_readers
	def members(self):
		users = [member.user for member in self.team_members]

		user_info = {
			u.name: u
			for u in frappe.db.get_all(
				"User",
				filters={"name": ["in", users]},
				fields=["name", "full_name", "user_image", "email"],
			)
		}

		PressRole = frappe.qb.DocType("Press Role")
		PressRoleUser = frappe.qb.DocType("Press Role User")
		role_rows = (
			frappe.qb.from_(PressRoleUser)
			.join(PressRole)
			.on(PressRoleUser.parent == PressRole.name)
			.where(PressRole.team == self.name)
			.select(PressRoleUser.user, PressRole.title, PressRole.name, PressRole.admin_access)
			.run(as_dict=True)
		)
		user_roles = {}
		for row in role_rows:
			user_roles.setdefault(row.user, []).append(
				{
					"name": row.name,
					"title": row.title,
					"admin_access": row.admin_access,
				}
			)

		r = []
		for member in self.team_members:
			m = member.as_dict()
			m.user = member.user
			u = user_info.get(m.user, {})
			m.user_name = u.get("full_name")
			m.user_image = u.get("user_image")
			m.email = u.get("email")
			m.roles = user_roles.get(m.user, [])
			m.has_admin_access = any(r.get("admin_access") for r in m.roles)
			r.append(m)

		for inv in get_invitations(str(self.name)):
			if inv.press_role_name:
				roles = [
					{
						"name": inv.press_role_name,
						"title": inv.press_role,
						"admin_access": inv.press_role_admin_access,
					}
				]
				has_admin_access = bool(inv.press_role_admin_access)
			else:
				roles = []
				has_admin_access = True
			r.append(
				{
					"user": inv.email,
					"email": inv.email,
					"user_name": inv.full_name or inv.email,
					"user_image": inv.user_image,
					"roles": roles,
					"has_admin_access": has_admin_access,
					"status": "Pending",
				}
			)

		return r

	def _validate_role(self, role: str, all_roles=None):
		all_roles = all_roles or get_roles(str(self.name))
		# Accept both the role title and the Press Role document name, since
		# the invite dialog sends the document name while other callers may use the title.
		valid_roles = {r["value"] for r in all_roles} | {r["name"] for r in all_roles}
		if role not in valid_roles:
			frappe.throw(
				_('Invalid role "{0}". Must be one of: {1}').format(
					role, ", ".join(r["value"] for r in all_roles)
				),
				frappe.ValidationError,
			)

	def _set_invitation_role(self, account_request: AccountRequest, role: str, all_roles=None):
		if all_roles is None:
			all_roles = get_roles(str(self.name))
		matched = [r for r in all_roles if r["value"] == role or r.get("name") == role]
		if matched and matched[0].get("name"):
			account_request.press_role = matched[0]["name"]

	def _get_invitation_role(self, roles) -> str | None:
		if isinstance(roles, str):
			try:
				roles = frappe.parse_json(roles)
			except ValueError:
				return roles

		if isinstance(roles, str):
			return roles

		if isinstance(roles, (list, tuple)):
			return roles[0] if roles else None

		if not roles:
			return None

		raise frappe.ValidationError(_("Invalid role"))

	@dashboard_whitelist()
	@rate_limit(limit=10, seconds=60 * 60)
	def invite_team_member(self, email, roles=None):
		from frappe.utils.user import is_system_user

		PressRole = frappe.qb.DocType("Press Role")
		PressRoleUser = frappe.qb.DocType("Press Role User")

		has_admin_access = (
			frappe.qb.from_(PressRole)
			.select(PressRole.name)
			.join(PressRoleUser)
			.on((PressRole.name == PressRoleUser.parent) & (PressRoleUser.user == frappe.session.user))
			.where(PressRole.team == self.name)
			.where(PressRole.admin_access == 1)
		)

		if not is_system_user() and frappe.session.user != self.user and not has_admin_access.run():
			frappe.throw(_("Only team owner or admins can invite team members"))

		if is_outside_employee(self.name):
			frappe.throw(
				_("Employees cannot invite members to a team they do not belong to"), frappe.PermissionError
			)

		frappe.utils.validate_email_address(email, True)

		if frappe.db.exists("Team Member", {"user": email, "parent": self.name, "parenttype": "Team"}):
			frappe.throw(_("Team member already exists"))

		if frappe.db.exists(
			"Account Request",
			{
				"email": email,
				"team": self.name,
				"invited_by": ("is", "set"),
				"request_key": ("is", "set"),
				# The expiry scheduler blanks request_key only after the fact; check the
				# expiration time too so a lapsed invite doesn't block re-inviting.
				"request_key_expiration_time": (">", frappe.utils.now_datetime()),
			},
		):
			frappe.throw("User has already been invited recently. Please try again later.")

		account_request = frappe.get_doc(
			{
				"doctype": "Account Request",
				"team": self.name,
				"email": email,
				"invited_by": self.user,
				"send_email": True,
			}
		)

		selected_role = self._get_invitation_role(roles)
		if selected_role:
			self._validate_role(selected_role)
			self._set_invitation_role(account_request, selected_role)
			account_request.flags.ignore_links = True

		account_request.insert()

	@dashboard_whitelist()
	@only_admin(team=lambda document, _: str(document.name))
	def cancel_invitation(self, email):
		pending_invitation_filters = {
			"email": email,
			"team": self.name,
			"invited_by": ("is", "set"),
			"request_key": ("is", "set"),
			# A re-invite after expiry can leave an older, lapsed Account Request
			# with its key still set; only the active invitation may be targeted.
			"request_key_expiration_time": (">", frappe.utils.now_datetime()),
		}
		if not frappe.db.exists("Account Request", pending_invitation_filters):
			frappe.throw(_("No pending invitation found for {0}").format(email))

		# Expire rather than delete, mirroring expire_request_key: the Account
		# Request stays for audit and get_invitations already ignores blanked keys.
		frappe.db.set_value(
			"Account Request",
			pending_invitation_filters,
			{
				"request_key": "",
				"request_key_expiration_time": None,
			},
			update_modified=False,
		)

	@frappe.whitelist()
	@safe_for_readers
	def get_balance(self):
		res = frappe.get_all(
			"Balance Transaction",
			filters={"team": self.name, "docstatus": 1, "type": ("!=", "Partnership Fee")},
			order_by="creation desc",
			limit=1,
			pluck="ending_balance",
		)
		if not res:
			return 0
		return res[0]

	def can_create_site(self):  # noqa: C901
		why = ""
		allow = (True, "")

		if not self.enabled:
			why = "You cannot create a new site as your account is disabled"
			return (False, why)

		if self.has_unpaid_invoices():
			why = "Please settle your outstanding invoices to create new sites"
			return (False, why)

		if self.apply_limits and self.spending_limit <= self.total_subscribed_amount():
			why = "You have exceeded your spending limit. Please contact support to increase your limits."
			return (False, why)

		if self.free_account or self.parent_team or self.billing_team:
			return allow

		if not self.payment_mode:
			why = "You cannot create a new site without setting a valid payment method."
			return (False, why)

		if self.payment_mode == "Prepaid Credits":
			# if balance is greater than 0 or have atleast 2 paid invoices, then allow to create site
			if (
				self.get_balance() > 0
				or frappe.db.exists(
					"Invoice",
					{
						"team": self.name,
						"type": "Prepaid Credits",
						"status": "Paid",
						"amount_paid": ("!=", 0),
					},
				)
				or frappe.db.count(
					"Invoice",
					{
						"team": self.name,
						"status": "Paid",
						"amount_paid": ("!=", 0),
					},
				)
				> 2
			):
				return allow
			why = "Cannot create site due to insufficient balance"

		if self.payment_mode == "Card":
			if self.default_payment_method:
				return allow
			why = "Cannot create site without adding a card"

		if self.payment_mode == "UPI Autopay":
			if frappe.db.exists(
				"Razorpay Mandate",
				{"team": self.name, "status": "Active", "is_default": 1},
			):
				return allow
			why = "Cannot create site without an active UPI Autopay mandate"

		return (False, why)

	def validate_can_create_server(self):
		"""Refuse a server the team is not entitled to buy.

		These are the rules the New Server form checks before it submits, and
		the form was the only thing checking them — a request sent past it
		provisioned real machines for a team with no billing address and no
		credits. Kept identical to the form so nobody who can create a server
		today is turned away.
		"""
		if not self.enabled:
			frappe.throw("You cannot create a new server because your account is disabled")

		if self.has_unpaid_invoices():
			frappe.throw("Please settle your outstanding invoices to create a new server")

		if not self.billing_address:
			frappe.throw(
				"You don't have billing details added. Please add billing details from settings to continue."
			)

		if self.servers_enabled:
			return

		threshold = SERVER_CREDIT_THRESHOLD.get(self.currency)
		if threshold and self.get_balance() < threshold:
			frappe.throw(f"You need to have {threshold} {self.currency} worth of credits to create a server.")

	def can_install_paid_apps(self):
		if self.free_account or self.billing_team or self.payment_mode:
			return True

		return self.has_paid_invoice()

	def can_skip_ssh_wait(self):
		return self.has_paid_invoice() or (self.is_payment_mode_set() and self.has_paid_subscription())

	def has_paid_invoice(self):
		return bool(
			frappe.db.exists("Invoice", {"team": self.name, "amount_paid": (">", 0), "status": "Paid"})
		)

	def can_use_troubleshoot(self) -> bool:
		"""The assistant spends LLM credits, so it's for flagged teams that pay for a site or server."""
		return bool(self.troubleshoot_enabled) and self.has_paid_subscription()

	def has_paid_subscription(self):
		paid_plan_filters = {
			"Site Plan": {"price_usd": (">", 0), "is_trial_plan": 0},
			"Server Plan": {"price_usd": (">", 0)},
		}
		for plan_type, filters in paid_plan_filters.items():
			plans = frappe.get_all(
				"Subscription", {"team": self.name, "enabled": 1, "plan_type": plan_type}, pluck="plan"
			)
			if plans and frappe.db.exists(plan_type, {"name": ("in", plans), **filters}):
				return True
		return False

	def billing_info(self):
		micro_debit_charge_field = (
			"micro_debit_charge_usd" if self.currency == "USD" else "micro_debit_charge_inr"
		)
		amount = frappe.db.get_single_value("Press Settings", micro_debit_charge_field)

		return {
			"gst_percentage": frappe.db.get_single_value("Press Settings", "gst_percentage"),
			"micro_debit_charge_amount": amount,
			"balance": self.get_balance(),
			"verified_micro_charge": bool(
				frappe.db.exists(
					"Stripe Payment Method", {"team": self.name, "is_verified_with_micro_charge": 1}
				)
			),
			"has_paid_before": bool(
				frappe.db.exists("Invoice", {"team": self.name, "amount_paid": (">", 0), "status": "Paid"})
			),
			"has_unpaid_invoices": bool(
				frappe.db.exists("Invoice", {"team": self.name, "status": "Unpaid", "type": "Subscription"})
			),
		}

	def billing_details(self, timezone=None):
		billing_details = frappe._dict()
		if self.billing_address:
			billing_details = frappe.get_doc("Address", self.billing_address).as_dict()
			billing_details.billing_name = self.billing_name

		if not billing_details.country and timezone:
			from press.utils.country_timezone import get_country_from_timezone

			billing_details.country = get_country_from_timezone(timezone)

		return billing_details

	def get_partner_level(self):
		# fetch partner level from frappe.io
		if frappe.flags.in_install:
			return None

		if is_frappe_auth_disabled():
			return None

		client = get_frappe_io_connection()
		response = client.session.get(
			f"{client.url}/api/method/get_partner_level",
			headers=client.headers,
			params={"email": self.partner_email},
		)

		if response.ok:
			res = response.json()
			partner_level = res.get("message")
			certificate_count = res.get("certificates")
			if partner_level:
				return [partner_level, certificate_count]
			return None

		self.add_comment(text="Failed to fetch partner level" + "<br><br>" + response.text)
		return None

	def is_payment_mode_set(self):
		if (
			self.payment_mode in ("Prepaid Credits", "Paid By Partner")
			or (self.payment_mode == "Card" and self.default_payment_method and self.billing_address)
			or (self.payment_mode == "UPI Autopay" and self.default_razorpay_mandate)
		):
			return True
		return False

	def get_onboarding(self):
		site_created = frappe.db.count("Site", {"team": self.name}) > 0
		saas_site_request = self.get_pending_saas_site_request()
		is_payment_mode_set = self.is_payment_mode_set()
		if not is_payment_mode_set and self.parent_team:
			parent_team = frappe.get_cached_doc("Team", self.parent_team)
			is_payment_mode_set = parent_team.is_payment_mode_set()

		complete = False
		if (
			self.skip_onboarding
			or is_payment_mode_set
			or frappe.db.get_value("User", self.user, "user_type") == "System User"
		):
			complete = True
		elif saas_site_request:
			complete = False

		return frappe._dict(
			{
				"site_created": site_created,
				"is_saas_user": bool(self.via_erpnext or self.is_saas_user),
				"saas_site_request": saas_site_request,
				"complete": complete,
				"is_payment_mode_set": is_payment_mode_set,
			}
		)

	def get_route_on_login(self):
		if self.payment_mode or self.skip_onboarding:
			site_count = frappe.db.count("Site", {"team": self.name, "status": ("!=", "Archived")})
			if 0 < site_count <= 3:
				return "/quickstart"
			return "/sites"

		if self.is_saas_user:
			pending_site_request = self.get_pending_saas_site_request()
			if pending_site_request:
				return f"/create-site/{pending_site_request.product_trial}/setup?account_request={pending_site_request.account_request}"

		return "/welcome"

	def get_pending_saas_site_request(self):
		if frappe.db.exists("Product Trial Request", {"team": self.name, "status": "Site Created"}):
			return None

		return frappe.db.get_value(
			"Product Trial Request",
			{
				"team": self.name,
				"status": ("in", ["Pending", "Wait for Site", "Completing Setup Wizard", "Error"]),
			},
			["name", "product_trial", "product_trial.title", "status", "account_request"],
			order_by="creation desc",
			as_dict=True,
		)

	def get_trial_sites(self):
		return frappe.db.get_all(
			"Site",
			{
				"team": self.name,
				"is_standby": False,
				"trial_end_date": ("is", "set"),
				"status": ("!=", "Archived"),
			},
			["name", "trial_end_date", "standby_for_product.title as product_title", "host_name"],
			order_by="`tabSite`.`modified` desc",
		)

	@frappe.whitelist()
	def suspend_sites(self, reason=None):
		from press.press.doctype.site.site import Site

		sites_to_suspend = self.get_sites_to_suspend()
		for site in sites_to_suspend:
			try:
				Site("Site", site).suspend(reason)
			except Exception:
				log_error("Failed to Suspend Sites", traceback=frappe.get_traceback())
		return sites_to_suspend

	def get_sites_to_suspend(self):
		plan = frappe.qb.DocType("Site Plan")
		query = (
			frappe.qb.from_(plan)
			.select(plan.name)
			.where((plan.enabled == 1) & ((plan.is_frappe_plan == 1) | (plan.is_trial_plan == 1)))
		).run(as_dict=True)
		frappe_plans = [d.name for d in query]

		return frappe.db.get_all(
			"Site",
			{
				"team": self.name,
				"status": ("not in", ("Archived", "Suspended")),
				"free": 0,
				"plan": ("not in", frappe_plans),
			},
			pluck="name",
		)

	def reallocate_workers_if_needed(
		self, workloads_before: list[tuple[str, float, str]], workloads_after: list[tuple[str, float, str]]
	):
		for before, after in zip(workloads_before, workloads_after, strict=False):
			if after[1] - before[1] >= 8:  # 100 USD equivalent
				frappe.enqueue_doc(
					"Server",
					before[2],
					method="auto_scale_workers",
					job_id=f"auto_scale_workers:{before[2]}",
					deduplicate=True,
					enqueue_after_commit=True,
				)

	@frappe.whitelist()
	def unsuspend_sites(self, reason=None):
		from press.press.doctype.bench.bench import Bench
		from press.press.doctype.site.site import Site

		suspended_sites = [
			d.name for d in frappe.db.get_all("Site", {"team": self.name, "status": "Suspended"})
		]
		workloads_before = list(Bench.get_workloads(suspended_sites))
		for site in suspended_sites:
			Site("Site", site).unsuspend(reason)
		workloads_after = list(Bench.get_workloads(suspended_sites))
		self.reallocate_workers_if_needed(workloads_before, workloads_after)

		return suspended_sites

	def remove_subscription_config_in_trial_sites(self):
		for site in frappe.db.get_all(
			"Site",
			{"team": self.name, "status": ("!=", "Archived"), "trial_end_date": ("is", "set")},
			pluck="name",
		):
			try:
				frappe.get_doc("Site", site).update_site_config(
					{
						"subscription": {"status": "Subscribed"},
					}
				)
			except Exception:
				log_error("Failed to remove subscription config in trial sites")

	def get_upcoming_invoice(self, date=None, for_update=False):
		# only Draft counts - a finalized invoice may already have a Stripe/Razorpay
		# invoice created against it and must never be mutated further
		date = date or frappe.utils.today()
		result = frappe.db.get_all(
			"Invoice",
			filters={
				"status": "Draft",
				"team": self.name,
				"type": "Subscription",
				"period_start": ("<=", date),
				"period_end": (">=", date),
			},
			order_by="creation desc",
			limit=1,
			pluck="name",
		)
		if result:
			return frappe.get_doc("Invoice", result[0], for_update=for_update)
		return None

	def create_upcoming_invoice(self, date=None):
		date = date or frappe.utils.today()
		try:
			return frappe.get_doc(
				doctype="Invoice", team=self.name, period_start=date, type="Subscription"
			).insert()
		except frappe.DuplicateEntryError:
			# another process created the invoice for this period first
			invoice = self.get_upcoming_invoice(date)
			if not invoice:
				# the period is already owned by a finalized (no longer Draft) invoice
				frappe.throw(
					f"Cannot create an invoice for {self.name} on {date}: a finalized invoice "
					"already covers this period",
					frappe.ValidationError,
				)
			return invoice

	@frappe.whitelist()
	def send_telegram_alert_for_failed_payment(self, invoice):
		team_url = get_url_to_form("Team", self.name)
		invoice_url = get_url_to_form("Invoice", invoice)
		message = f"Failed Invoice Payment [{invoice}]({invoice_url}) of Partner: [{self.name}]({team_url})"
		TelegramMessage.enqueue(message=message)

	def send_email_for_failed_upi_payment(self, invoice=None, error_reason=None, upi_vpa=None):
		if isinstance(invoice, str):
			invoice = frappe.get_doc("Invoice", invoice)

		email = get_communication_info("Email", "Billing", "Team", self.name) or [self.user]
		subject = "UPI Autopay Payment Failed for Frappe Cloud Subscription"

		frappe.sendmail(
			recipients=email,
			subject=subject,
			template="payment_failed_upi_autopay",
			args={
				"subject": subject,
				"amount": invoice.get_formatted("amount_due_with_tax") if invoice else None,
				"upi_vpa": upi_vpa,
				"error_reason": error_reason,
				"upi_autopay_link": frappe.utils.get_url("/dashboard/billing/upi-autopay"),
				"billing_link": frappe.utils.get_url("/dashboard/billing"),
			},
		)

	def send_email_for_mandate_amount_capped(self, requested_amount, confirmed_amount):
		email = get_communication_info("Email", "Billing", "Team", self.name) or [self.user]
		subject = "Your UPI Autopay limit was adjusted by your bank"
		frappe.sendmail(
			recipients=email,
			subject=subject,
			template="mandate_amount_capped",
			args={
				"subject": subject,
				"requested_amount": f"{requested_amount:,.0f}",
				"confirmed_amount": f"{confirmed_amount:,.0f}",
				"upi_autopay_link": frappe.utils.get_url("/dashboard/billing/upi-autopay"),
			},
		)

	def send_email_for_invalid_payment_method(self, invoice):
		if isinstance(invoice, str):
			invoice = frappe.get_doc("Invoice", invoice)

		email = get_communication_info("Email", "Billing", "Team", self.name) or [self.user]
		subject = "Card on Frappe Cloud could not be charged"

		frappe.sendmail(
			recipients=email,
			subject=subject,
			template="payment_method_invalid",
			args={
				"subject": subject,
				"amount": invoice.get_formatted("amount_due_with_tax"),
				"billing_link": frappe.utils.get_url("/dashboard/billing"),
			},
		)

	@frappe.whitelist()
	def send_email_for_failed_payment(self, invoice, sites=None):
		invoice = frappe.get_doc("Invoice", invoice)
		email = get_communication_info("Email", "Billing", "Team", self.name)
		payment_method = self.default_payment_method
		last_4 = frappe.db.get_value("Stripe Payment Method", payment_method, "last_4")
		account_update_link = frappe.utils.get_url("/dashboard")
		subject = "Invoice Payment Failed for Frappe Cloud Subscription"

		frappe.sendmail(
			recipients=email,
			subject=subject,
			template="payment_failed_partner" if self.erpnext_partner else "payment_failed",
			args={
				"subject": subject,
				"payment_link": invoice.stripe_invoice_url,
				"amount": invoice.get_formatted("amount_due"),
				"account_update_link": account_update_link,
				"last_4": last_4 or "",
				"card_not_added": not payment_method,
				"sites": sites,
				"team": self,
			},
		)


def get_member_access(team: Team) -> list[tuple]:
	return sorted(
		(
			member.user or "",
			member.role or "",
			frappe.utils.cint(member.all_servers),
			frappe.utils.cint(member.all_release_groups),
			frappe.utils.cint(member.all_sites),
		)
		for member in team.team_members
	)


def get_team_members(team):
	if not frappe.db.exists("Team", team):
		return []

	r = frappe.db.get_all("Team Member", filters={"parent": team}, fields=["user"])
	member_emails = [d.user for d in r]

	users = []
	if member_emails:
		User = frappe.qb.DocType("User")
		HasRole = frappe.qb.DocType("Has Role")
		users = (
			frappe.qb.from_(User)
			.left_join(HasRole)
			.on(HasRole.parent == User.name)
			.select(
				User.name,
				User.first_name,
				User.last_name,
				User.full_name,
				User.user_image,
				User.name.as_("email"),
				GroupConcat(HasRole.role).as_("roles"),
			)
			.where(User.name.isin(member_emails))
			.groupby(User.name)
			.run(as_dict=True)
		)
		for user in users:
			user.roles = (user.roles or "").split(",")

	return users


def get_child_team_members(team):
	if not frappe.db.exists("Team", team):
		return []

	# a child team cannot be parent to another child team
	if frappe.get_value("Team", team, "parent_team"):
		return []

	child_team_members = [d.name for d in frappe.db.get_all("Team", {"parent_team": team}, ["name"])]

	child_teams = []
	if child_team_members:
		Team = frappe.qb.DocType("Team")
		child_teams = (
			frappe.qb.from_(Team)
			.select(Team.name, Team.team_title, Team.parent_team, Team.user)
			.where(Team.name.isin(child_team_members))
			.where(Team.enabled == 1)
			.run(as_dict=True)
		)

	return child_teams


def get_default_team(user):
	if frappe.db.exists("Team", user):
		return user
	return None


def process_stripe_webhook(doc, method):
	"""This method runs after a Stripe Webhook Log is created"""

	if doc.event_type not in ["payment_intent.succeeded"]:
		return

	event = frappe.parse_json(doc.payload)
	payment_intent = event["data"]["object"]
	if payment_intent.get("invoice"):
		# ignore payment for invoice
		return

	metadata = payment_intent.get("metadata")
	payment_for = metadata.get("payment_for")

	if payment_for and payment_for == "micro_debit_test_charge":
		process_micro_debit_test_charge(event)
		return

	handle_payment_intent_succeeded(payment_intent)


def handle_payment_intent_succeeded(payment_intent):  # noqa: C901
	from datetime import datetime

	if isinstance(payment_intent, str):
		stripe = get_stripe()
		payment_intent = stripe.PaymentIntent.retrieve(payment_intent)

	metadata = payment_intent.get("metadata")
	if frappe.db.exists("Invoice", {"stripe_payment_intent_id": payment_intent["id"], "status": "Paid"}):
		# ignore creating if already allocated
		return

	if not frappe.db.exists("Team", {"stripe_customer_id": payment_intent["customer"]}):
		# might be checkout session payment
		# log the stripe webhook log
		# TODO: handle checkout session payment
		return
	team: Team = frappe.get_doc("Team", {"stripe_customer_id": payment_intent["customer"]})
	amount_with_tax = payment_intent["amount"] / 100
	gst = float(metadata.get("gst", 0))
	amount = amount_with_tax - gst
	balance_transaction = team.allocate_credit_amount(
		amount, source="Prepaid Credits", remark=payment_intent["id"]
	)

	team.remove_subscription_config_in_trial_sites()
	invoice = frappe.get_doc(
		doctype="Invoice",
		team=team.name,
		type="Prepaid Credits",
		status="Paid",
		due_date=datetime.fromtimestamp(payment_intent["created"]),
		total=amount,
		amount_due=amount,
		gst=gst or 0,
		amount_due_with_tax=amount_with_tax,
		amount_paid=amount_with_tax,
		stripe_payment_intent_id=payment_intent["id"],
	)
	invoice.append(
		"items",
		{
			"description": "Prepaid Credits",
			"document_type": "Balance Transaction",
			"document_name": balance_transaction.name,
			"quantity": 1,
			"rate": amount,
		},
	)
	invoice.insert()
	invoice.reload()

	if not team.payment_mode:
		frappe.db.set_value("Team", team.name, "payment_mode", "Prepaid Credits")
		if team.account_request:
			ar: "AccountRequest" = frappe.get_doc("Account Request", team.account_request)
			if not (ar.is_saas_signup() or ar.invited_by_parent_team):
				capture("added_card_or_prepaid_credits", "fc_signup", team.user)

	# latest stripe API sets charge id in latest_charge
	charge = payment_intent.get("latest_charge")
	if not charge:
		# older stripe API sets charge id in charges.data
		charges = payment_intent.get("charges", {}).get("data", [])
		charge = charges[0]["id"] if charges else None
	if charge:
		# update transaction amount, fee and exchange rate
		invoice.update_transaction_details(charge)
		invoice.submit()

	capture_pulse(
		"stripe_payment_succeeded",
		{"team": team.name, "amount": amount, "currency": team.currency, "intent_id": payment_intent["id"]},
	)

	_enqueue_finalize_unpaid_invoices_for_team(team.name)


def _enqueue_finalize_unpaid_invoices_for_team(team: str):
	# Enqueue a background job to call finalize_draft_invoice for unpaid invoices
	frappe.enqueue(
		"press.press.doctype.team.team.enqueue_finalize_unpaid_for_team",
		team=team,
		enqueue_after_commit=True,
	)


def enqueue_finalize_unpaid_for_team(team: str):
	# get a list of unpaid invoices for the team
	invoices = frappe.get_all(
		"Invoice",
		filters={"team": team, "status": "Unpaid", "type": "Subscription"},
		pluck="name",
	)

	# Enqueue a background job to call finalize_invoice
	for invoice in invoices:
		doc = frappe.get_doc("Invoice", invoice)
		doc.finalize_invoice()


def get_permission_query_conditions(user):
	from press.utils import get_current_team

	if not user:
		user = frappe.session.user

	user_type = frappe.db.get_value("User", user, "user_type", cache=True)
	if user_type == "System User":
		return ""

	team = get_current_team()

	return f"(`tabTeam`.`name` = {frappe.db.escape(team)})"


def has_permission(doc, ptype, user):
	from press.utils import get_current_team

	if not user:
		user = frappe.session.user

	user_type = frappe.db.get_value("User", user, "user_type", cache=True)
	if user_type == "System User":
		return True

	team = get_current_team(True)
	child_team_members = [d.name for d in frappe.db.get_all("Team", {"parent_team": team.name}, ["name"])]
	if doc.name == team.name or doc.name in child_team_members:
		return True

	return False


def validate_site_creation(doc, method):
	if frappe.session.user == "Administrator":
		return
	if not doc.team:
		return
	# allow product signups
	if doc.standby_for_product:
		return

	# validate site creation for team
	team = frappe.get_doc("Team", doc.team)
	[allow_creation, why] = team.can_create_site()
	if not allow_creation:
		frappe.throw(why)


def has_unsettled_invoices(team):
	if not frappe.db.exists(
		"Invoice", {"team": team, "status": ("in", ("Unpaid", "Draft")), "type": "Subscription"}
	):
		return False

	currency = frappe.db.get_value("Team", team, "currency")
	minimum_amount = 5
	if currency == "INR":
		minimum_amount = 450

	invoice = frappe.qb.DocType("Invoice")
	query = (
		frappe.qb.from_(invoice)
		.select(Sum(invoice.amount_due))
		.where(invoice.team == team)
		.where(invoice.status.isin(("Unpaid", "Draft")))
		.where(invoice.type == "Subscription")
	)
	amount_due = query.run()[0][0] or 0
	return amount_due > minimum_amount


def is_us_eu():
	"""Is the customer from U.S. or European Union"""
	from press.utils import get_current_team

	countrygroup = [
		"United States",
		"United Kingdom",
		"Austria",
		"Belgium",
		"Bulgaria",
		"Croatia",
		"Republic of Cyprus",
		"Czech Republic",
		"Denmark",
		"Estonia",
		"Finland",
		"France",
		"Germany",
		"Greece",
		"Hungary",
		"Ireland",
		"Italy",
		"Latvia",
		"Lithuania",
		"Luxembourg",
		"Malta",
		"Netherlands",
		"Poland",
		"Portugal",
		"Romania",
		"Slovakia",
		"Slovenia",
		"Spain",
		"Sweden",
		"Switzerland",
		"Australia",
		"New Zealand",
		"Canada",
		"Mexico",
	]
	return frappe.db.get_value("Team", get_current_team(), "country") in countrygroup


def check_budget_alerts():
	"""
	Daily background job to check if teams have exceeded their monthly budget alert limits.
	Sends email notifications for invoices that have crossed the set limit.
	"""
	teams_with_budget_alert_enabled = frappe.get_all(
		"Team",
		filters={"receive_budget_alerts": 1, "monthly_alert_threshold": (">", 0), "enabled": 1},
		fields=["name", "monthly_alert_threshold", "currency", "user"],
	)

	if not teams_with_budget_alert_enabled:
		return

	team_names = [team["name"] for team in teams_with_budget_alert_enabled]
	team_dict = {team["name"]: team for team in teams_with_budget_alert_enabled}

	current_month_end = get_last_day(getdate())

	# Fetch current month invoices for all teams, filter out invoices that have already sent alerts
	current_invoices = frappe.get_all(
		"Invoice",
		filters={
			"team": ("in", team_names),
			"due_date": current_month_end,
			"status": "Draft",
			"budget_alert_sent": 0,
		},
		fields=[
			"name",
			"team",
			"total",
			"period_start",
			"period_end",
		],
		order_by="creation desc",
	)

	invoices_to_update = []  # To keep track of invoices that need budget_alert_sent field update
	for invoice in current_invoices:
		team_name = invoice["team"]
		monthly_limit = team_dict[team_name]["monthly_alert_threshold"]
		if invoice["total"] > monthly_limit:
			email_sent = send_budget_alert_email(team_dict[team_name], invoice)
			if email_sent:
				invoices_to_update.append(invoice["name"])

	if invoices_to_update:
		Invoice = frappe.qb.DocType("Invoice")
		(
			frappe.qb.update(Invoice)
			.set(Invoice.budget_alert_sent, 1)
			.where(Invoice.name.isin(invoices_to_update))
		).run()


def send_budget_alert_email(team_info, invoice):
	"""
	Args:
		team_info (dict)
		invoice (dict): Invoice that exceeded the budget alert threshold
	"""
	try:
		team_user = team_info["user"]
		currency = "₹" if team_info["currency"] == "INR" else "$"

		invoice_amount = f"{currency}{invoice['total']}"
		alert_threshold = f"{currency}{team_info['monthly_alert_threshold']}"
		excess_amount = f"{currency}{round(invoice['total'] - team_info['monthly_alert_threshold'], 2)}"

		subject = f"Frappe Cloud Budget Alert for {team_user}"

		frappe.sendmail(
			recipients=get_communication_info("Email", "Billing", "Team", team_info["name"]),
			subject=subject,
			template="budget_alert",
			args={
				"team_user": team_user,
				"invoice_amount": invoice_amount,
				"alert_threshold": alert_threshold,
				"excess_amount": excess_amount,
				"period_start": invoice["period_start"],
				"period_end": invoice["period_end"],
			},
			reference_doctype="Invoice",
			reference_name=invoice["name"],
		)
		return True
	except Exception as e:
		frappe.log_error(f"Failed to send budget alert email: {team_info['user']}", {e})
		return False


def auto_trust_teams_with_consecutive_paid_invoices():
	"""Mark teams as trusted if their last 3 subscription invoices are all Paid."""
	Invoice = frappe.qb.DocType("Invoice")
	Team = frappe.qb.DocType("Team")

	# Only consider non-trusted teams with at least 3 paid subscription invoices
	teams_with_paid_invoices = (
		frappe.qb.from_(Invoice)
		.join(Team)
		.on(Invoice.team == Team.name)
		.select(Invoice.team)
		.where(Invoice.type == "Subscription")
		.where(Invoice.status == "Paid")
		.where(Team.is_trusted_team == 0)
		.where(Team.enabled == 1)
		.groupby(Invoice.team)
		.having(Count("*") >= 3)
	).run(as_dict=True)

	team_names = [t.team for t in teams_with_paid_invoices]
	if not team_names:
		return

	trusted_teams = []
	for team_name in team_names:
		if has_job_timeout_exceeded():
			return

		# Fetch last 3 subscription invoices ordered by period_end desc
		last_3 = frappe.db.get_all(
			"Invoice",
			filters={"team": team_name, "type": "Subscription"},
			fields=["status"],
			order_by="period_end desc",
			limit=3,
		)
		if len(last_3) == 3 and all(inv.status == "Paid" for inv in last_3):
			trusted_teams.append(team_name)

	if trusted_teams:
		frappe.db.set_value("Team", {"name": ("in", trusted_teams)}, "is_trusted_team", 1)


def auto_enable_ssh_access_for_7_days_older_teams():
	frappe.db.set_value(
		"Team",
		{
			"enabled": 1,
			"ssh_access_enabled": 0,
			"creation": ("<", add_to_date(None, days=-7)),
		},
		"ssh_access_enabled",
		1,
	)
