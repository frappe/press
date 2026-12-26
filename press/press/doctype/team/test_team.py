# Copyright (c) 2020, Frappe and Contributors
# See license.txt
from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import Mock, patch

import frappe
from frappe.frappeclient import FrappeClient
from frappe.tests.ui_test_helpers import create_test_user
from frappe.tests.utils import FrappeTestCase
from frappe.utils import getdate

from press.api.billing import get_unpaid_invoices
from press.press.doctype.account_request.test_account_request import (
	create_test_account_request,
)
from press.press.doctype.communication_info.communication_info import get_communication_info
from press.press.doctype.team.team import Team, check_budget_alerts, has_unsettled_invoices


def allow_server_creation(team: Team):
	"""Give a team the billing address and entitlement a server purchase needs."""
	address = frappe.get_doc(
		{
			"doctype": "Address",
			"address_title": team.name,
			"address_type": "Billing",
			"address_line1": "1 Test Street",
			"city": "Mumbai",
			"state": "Maharashtra",
			"gstin": "Not Applicable",
			"country": team.country,
		}
	).insert(ignore_permissions=True)

	team.db_set({"billing_address": address.name, "servers_enabled": 1})
	team.reload()


@contextmanager
def as_member(user: str, team: str):
	"""Act as a dashboard user of `team`, the way a request with the team header does."""
	frappe.set_user(user)
	frappe.local.request = frappe._dict(method="POST", headers={"X-Press-Team": team})
	try:
		yield
	finally:
		del frappe.local.request
		frappe.set_user("Administrator")


def create_test_press_admin_team(
	email: str | None = None, skip_onboarding: bool | None = 0, free_account: bool | None = None
) -> Team:
	"""Create test press admin user."""
	if not email:
		email = frappe.mock("email")
	create_test_user(email)
	user = frappe.get_doc("User", {"email": email})
	user.remove_roles(*frappe.get_all("Role", pluck="name"))
	user.add_roles("Press User")
	return create_test_team(email, skip_onboarding=skip_onboarding, free_account=free_account)


@patch.object(Team, "update_billing_details_on_frappeio", new=Mock())
@patch.object(Team, "create_stripe_customer", new=Mock())
def create_test_team(
	email: str | None = None,
	country="India",
	free_account: bool | None = None,
	skip_onboarding: bool | None = None,
) -> Team:
	"""Create test team doc."""
	if not email:
		email = frappe.mock("email")
	create_test_user(email)  # ignores if user already exists
	user = frappe.get_value("User", {"email": email}, "name")
	team = frappe.get_doc(
		{
			"doctype": "Team",
			"user": user,
			"enabled": 1,
			"country": country,
			"free_account": free_account,
			"skip_onboarding": skip_onboarding,
		}
	).insert(ignore_if_duplicate=True)
	team.reload()
	# Create a fake account request
	create_test_account_request(frappe.mock("name"), email=email)
	return team


def create_paid_invoice(team: Team):
	invoice = frappe.get_doc({"doctype": "Invoice", "team": team.name, "type": "Prepaid Credits"}).insert(
		ignore_permissions=True
	)
	invoice.db_set({"status": "Paid", "amount_paid": 100})
	return invoice


def add_card(team: Team):
	team.db_set({"payment_mode": "Card", "default_payment_method": "pm-test", "billing_address": "addr-test"})


def subscribe_to_server_plan(team: Team, price_usd: float):
	from press.press.doctype.server.test_server import create_test_server
	from press.press.doctype.server_plan.test_server_plan import create_test_server_plan
	from press.press.doctype.subscription.test_subscription import create_test_subscription

	plan = create_test_server_plan()
	plan.db_set("price_usd", price_usd)
	server = create_test_server(team=team.name)
	create_test_subscription(server.name, plan.name, team.name, "Server", "Server Plan")


class TestTeam(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_disabling_a_team_with_upi_autopay_cancels_its_mandate(self):
		team = create_test_team()
		mandate = frappe.get_doc(
			{"doctype": "Razorpay Mandate", "team": team.name, "status": "Active", "is_default": 1}
		)
		mandate.db_insert()
		team.db_set({"payment_mode": "UPI Autopay", "default_razorpay_mandate": mandate.name})
		team.reload()

		# Cancelling the default mandate sends a mail, and test sites have no outgoing mail account
		with patch.object(Team, "send_email_for_failed_upi_payment"):
			team.disable_account(keep_cards=True)

		values = frappe.db.get_value(
			"Team", team.name, ["enabled", "payment_mode", "default_razorpay_mandate"]
		)
		self.assertEqual(values, (0, "", None))
		self.assertEqual(frappe.db.get_value("Razorpay Mandate", mandate.name, "status"), "Cancelled")

	def test_new_team_cannot_skip_ssh_wait_with_card_and_paid_trial_site_plan(self):
		from press.press.doctype.site.test_site import create_test_site
		from press.press.doctype.site_plan.test_site_plan import create_test_plan
		from press.press.doctype.subscription.test_subscription import create_test_subscription

		team = create_test_team()
		add_card(team)
		plan = create_test_plan("Site", price_usd=10, is_trial_plan=True)
		site = create_test_site(team=team.name)
		create_test_subscription(site.name, plan.name, team.name)
		self.assertFalse(team.can_skip_ssh_wait())

	def test_new_team_can_skip_ssh_wait_after_buying_credits(self):
		team = create_test_team()
		create_paid_invoice(team)
		self.assertTrue(team.can_skip_ssh_wait())

	def test_new_team_can_skip_ssh_wait_with_card_and_paid_server_plan(self):
		team = create_test_team()
		add_card(team)
		subscribe_to_server_plan(team, price_usd=200)
		self.assertTrue(team.can_skip_ssh_wait())

	def test_new_team_cannot_skip_ssh_wait_with_card_but_only_free_plan(self):
		team = create_test_team()
		add_card(team)
		subscribe_to_server_plan(team, price_usd=0)
		self.assertFalse(team.can_skip_ssh_wait())

	def test_new_team_cannot_skip_ssh_wait_with_paid_plan_but_no_payment_method(self):
		team = create_test_team()
		subscribe_to_server_plan(team, price_usd=200)
		self.assertFalse(team.can_skip_ssh_wait())

	def test_switching_to_card_payment_mode_moves_beginner_team_to_growth_tier(self):
		team = create_test_team()
		frappe.db.set_value(
			"Team",
			team.name,
			{"apply_limits": 1, "tier": "Beginner", "spending_limit": 100, "payment_mode": "Prepaid Credits"},
		)
		frappe.get_doc(
			{
				"doctype": "Stripe Payment Method",
				"team": team.name,
				"stripe_customer_id": "cus_test123",
				"stripe_payment_method_id": "pm_test123",
			}
		).insert(ignore_permissions=True)

		team.reload()
		team.payment_mode = "Card"
		team.save()

		self.assertEqual(frappe.db.get_value("Team", team.name, "tier"), "Growth")
		self.assertEqual(frappe.db.get_value("Team", team.name, "spending_limit"), 250)

	def test_create_new_method_works(self):
		account_request = create_test_account_request("testsubdomain")
		team_count_before = frappe.db.count("Team")
		with patch.object(Team, "create_stripe_customer"):
			Team.create_new(account_request, "first name", "last name", "test@email.com", country="India")
		team_count_after = frappe.db.count("Team")
		self.assertGreater(team_count_after, team_count_before)

	def test_new_team_has_correct_billing_name(self):
		account_request = create_test_account_request("testsubdomain")
		with patch.object(Team, "create_stripe_customer"):
			team = Team.create_new(
				account_request, "first name", "last name", "test@email.com", country="India"
			)
		self.assertEqual(team.billing_name, "first name last name")

	def test_member_without_admin_access_cannot_turn_off_2fa_enforcement(self):
		team = create_test_team()
		team.db_set("enforce_2fa", 1)
		member = frappe.mock("email")
		team.create_user_for_member("Jane", "Doe", member)
		team = Team("Team", team.name)
		team.enforce_2fa = 0
		with (
			as_member(member, str(team.name)),
			self.assertRaisesRegex(
				frappe.PermissionError, "Only team owner or admins can change team settings"
			),
		):
			team.save()

	def test_member_without_admin_access_can_save_the_team_without_changing_settings(self):
		team = create_test_team()
		member = frappe.mock("email")
		team.create_user_for_member("Jane", "Doe", member)
		team = Team("Team", team.name)
		team.team_title = "Renamed"
		with as_member(member, str(team.name)):
			team.save()
		self.assertEqual(frappe.db.get_value("Team", team.name, "team_title"), "Renamed")

	def test_create_user_for_member_adds_team_member(self):
		Team.create_user("sys_mgr", email="testuser1@gmail.com")
		team = create_test_team()
		email = "testuser@frappe.cloud"
		team.create_user_for_member("test", "user", "testuser@frappe.cloud")
		self.assertTrue(team.has_member(email))  # kinda dumb because we assume has_member method is correct

	def test_new_team_has_correct_currency_set(self):
		account_request1 = create_test_account_request("testsubdomain")
		with patch.object(Team, "create_stripe_customer"):
			team1 = Team.create_new(account_request1, "Jon", "Doe", "test@gmail.com", country="India")
		self.assertEqual(team1.currency, "INR")

		account_request2 = create_test_account_request("testsubdomain2")
		with patch.object(Team, "create_stripe_customer"):
			team2 = Team.create_new(
				account_request2, "John", "Meyer", "jonmeyer@gmail.com", country="Pakistan"
			)
		self.assertEqual(team2.currency, "USD")

	def test_has_unsettled_invoices_sums_draft_and_unpaid_invoices_above_the_minimum(self):
		team = create_test_team()
		invoice = frappe.get_doc(
			{"doctype": "Invoice", "team": team.name, "type": "Subscription", "status": "Unpaid"}
		).insert(ignore_permissions=True)

		minimum = 450 if team.currency == "INR" else 5

		invoice.db_set("amount_due", minimum)
		self.assertFalse(has_unsettled_invoices(team.name))

		invoice.db_set("amount_due", minimum + 1)
		self.assertTrue(has_unsettled_invoices(team.name))

	def test_can_create_site_blocks_team_with_two_or_more_unpaid_subscription_invoices(self):
		team = create_test_team()
		for _ in range(2):
			frappe.get_doc(
				{"doctype": "Invoice", "team": team.name, "type": "Subscription", "status": "Unpaid"}
			).insert(ignore_permissions=True)

		allow, why = team.can_create_site()

		self.assertFalse(allow)
		self.assertEqual(why, "Please settle your outstanding invoices to create new sites")

	def test_cancelled_invoices_with_unpaid_status_do_not_count_as_unpaid(self):
		team = create_test_team()
		for _ in range(2):
			invoice = frappe.get_doc(
				{"doctype": "Invoice", "team": team.name, "type": "Subscription", "status": "Unpaid"}
			).insert(ignore_permissions=True)
			invoice.db_set("docstatus", 2)

		self.assertFalse(team.has_unpaid_invoices())
		with as_member(team.user, team.name):
			self.assertEqual(get_unpaid_invoices(), [])

	def test_validate_can_create_server_blocks_team_with_two_or_more_unpaid_subscription_invoices(self):
		team = create_test_team()
		allow_server_creation(team)
		for _ in range(2):
			frappe.get_doc(
				{"doctype": "Invoice", "team": team.name, "type": "Subscription", "status": "Unpaid"}
			).insert(ignore_permissions=True)

		with self.assertRaisesRegex(frappe.ValidationError, "Please settle your outstanding invoices"):
			team.validate_can_create_server()

	def test_can_create_site_blocks_team_that_has_exceeded_its_spending_limit(self):
		team = create_test_team()
		team.db_set({"apply_limits": 1, "spending_limit": 100})
		with patch.object(Team, "total_subscribed_amount", return_value=100):
			allow, why = team.can_create_site()

		self.assertFalse(allow)
		self.assertEqual(
			why, "You have exceeded your spending limit. Please contact support to increase your limits."
		)

	def test_total_subscribed_amount_skips_legacy_subscriptions_with_null_plan_fields(self):
		team = create_test_team()
		plan = frappe.get_doc(
			{
				"doctype": "Site Plan",
				"name": "Test-Plan-USD-50",
				"document_type": "Site",
				"interval": "Daily",
				"price_usd": 50,
				"price_inr": 3000,
			}
		).insert()

		def make_sub(todo_desc):
			todo = frappe.get_doc(doctype="ToDo", description=todo_desc).insert()
			return frappe.get_doc(
				{
					"doctype": "Subscription",
					"document_type": "ToDo",
					"document_name": todo.name,
					"team": team.name,
					"plan_type": "Site Plan",
					"plan": plan.name,
					"enabled": 1,
				}
			).insert()

		make_sub("valid")

		null_plan_type_sub = make_sub("null plan_type")
		frappe.db.set_value("Subscription", null_plan_type_sub.name, "plan_type", None)

		null_plan_sub = make_sub("null plan")
		frappe.db.set_value("Subscription", null_plan_sub.name, "plan", None)

		total = team.total_subscribed_amount()
		self.assertEqual(total, 50)

	def test_get_upcoming_invoice_ignores_invoice_already_finalized_to_unpaid(self):
		"""Once an invoice is finalized to Unpaid it may already have a Stripe/Razorpay
		invoice created against it - get_upcoming_invoice must never return it for further
		mutation, even though it's still docstatus=0 (not yet submitted)."""
		team = create_test_team()
		invoice = frappe.get_doc(
			doctype="Invoice",
			team=team.name,
			period_start=frappe.utils.add_days(frappe.utils.today(), -10),
			period_end=frappe.utils.add_days(frappe.utils.today(), 10),
		).insert()
		invoice.db_set("status", "Unpaid")

		self.assertIsNone(team.get_upcoming_invoice())

	def test_get_upcoming_invoice_matches_invoice_for_given_date_not_only_today(self):
		team = create_test_team()
		last_months_invoice = frappe.get_doc(
			doctype="Invoice",
			team=team.name,
			period_start=frappe.utils.add_days(frappe.utils.today(), -40),
			period_end=frappe.utils.add_days(frappe.utils.today(), -10),
		).insert()

		backfilled_date = frappe.utils.add_days(frappe.utils.today(), -20)

		self.assertEqual(team.get_upcoming_invoice(backfilled_date).name, last_months_invoice.name)
		self.assertIsNone(team.get_upcoming_invoice())

	def test_create_upcoming_invoice_uses_given_date_as_period_start(self):
		team = create_test_team()
		backfilled_date = frappe.utils.add_days(frappe.utils.today(), -20)

		invoice = team.create_upcoming_invoice(backfilled_date)

		self.assertEqual(frappe.utils.getdate(invoice.period_start), frappe.utils.getdate(backfilled_date))

	def test_create_upcoming_invoice_returns_existing_invoice_on_race_duplicate(self):
		"""If two callers race to create the invoice for the same date, the loser must get
		back the winner's invoice instead of raising a DuplicateEntryError."""
		team = create_test_team()
		date = frappe.utils.today()
		first = team.create_upcoming_invoice(date)

		second = team.create_upcoming_invoice(date)

		self.assertEqual(second.name, first.name)


BILLING_EMAIL = "billing-contact@example.com"


class TestBudgetAlerts(FrappeTestCase):
	def setUp(self):
		# Recipients are cached, and teams reuse emails across tests
		get_communication_info.clear_cache()
		self.team = create_test_team()
		self.team.db_set({"receive_budget_alerts": 1, "monthly_alert_threshold": 10})
		self.create_invoice_over_threshold()

	def tearDown(self):
		frappe.db.rollback()
		get_communication_info.clear_cache()

	def create_invoice_over_threshold(self):
		invoice = frappe.get_doc(
			doctype="Invoice",
			team=self.team.name,
			period_start=frappe.utils.get_first_day(frappe.utils.getdate()),
			period_end=frappe.utils.get_last_day(frappe.utils.getdate()),
		).insert()
		invoice.db_set("total", 100)

	def add_billing_email(self):
		self.team.append(
			"communication_infos", {"channel": "Email", "type": "Billing", "value": BILLING_EMAIL}
		)
		self.team.save()
		get_communication_info.clear_cache()

	def alert(self) -> list[str]:
		with patch.object(frappe, "sendmail") as sendmail:
			check_budget_alerts()
		return sendmail.call_args.kwargs["recipients"]

	def test_budget_alert_goes_to_the_billing_contact_when_one_is_set(self):
		self.add_billing_email()

		self.assertEqual(self.alert(), [BILLING_EMAIL])

	def test_budget_alert_goes_to_the_team_owner_without_a_billing_contact(self):
		self.assertEqual(self.alert(), [self.team.user])


def get_frappe_io_client_that_serves_only_api_method(response: dict) -> FrappeClient:
	"""frappe.io answers `cmd` calls on the site root with HTTP 410, so the fake serves `/api/method/` only."""

	def respond(url, **kwargs):
		if "/api/method/" not in url:
			return Mock(json=Mock(side_effect=ValueError("410 Gone")), text="Gone")
		return Mock(json=Mock(return_value=response))

	client = FrappeClient("https://frappe.io", api_key="key", api_secret="secret")
	client.session = Mock(get=Mock(side_effect=respond), post=Mock(side_effect=respond))
	return client


class TestTeamFrappeIoCalls(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_partnership_start_date_is_read_from_frappe_io_through_api_method(self):
		team = create_test_team()
		team.partner_email = "partner@example.com"
		client = get_frappe_io_client_that_serves_only_api_method({"message": {"start_date": "2024-05-01"}})

		with (
			patch.dict(frappe.flags, {"in_test": False}),
			patch("press.press.doctype.team.team.is_frappe_auth_disabled", return_value=False),
			patch("press.press.doctype.team.team.get_frappe_io_connection", return_value=client),
		):
			start_date = team.get_partnership_start_date()

		self.assertEqual(start_date, getdate("2024-05-01"))
		self.assertEqual(
			client.session.get.call_args.args[0], "https://frappe.io/api/method/frappe.client.get_value"
		)
