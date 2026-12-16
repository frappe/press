# Copyright (c) 2020, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.team.test_team import create_test_team


class TestStripePaymentMethod(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_team()

	def tearDown(self):
		frappe.db.rollback()

	@patch("press.press.doctype.stripe_payment_method.stripe_payment_method.get_stripe")
	def test_set_default_raises_and_leaves_local_state_unchanged_when_stripe_call_fails(self, mock_stripe):
		mock_stripe.return_value.Customer.modify.side_effect = Exception("stripe unavailable")

		payment_method = frappe.get_doc(
			{
				"doctype": "Stripe Payment Method",
				"team": self.team.name,
				"stripe_customer_id": "cus_test123",
				"stripe_payment_method_id": "pm_test123",
			}
		).insert(ignore_permissions=True)

		self.assertRaisesRegex(Exception, "stripe unavailable", payment_method.set_default)

		payment_method.reload()
		self.assertEqual(payment_method.is_default, 0)
		self.assertEqual(frappe.db.get_value("Team", self.team.name, "default_payment_method"), None)

	@patch("press.press.doctype.stripe_payment_method.stripe_payment_method.get_stripe")
	def test_set_default_moves_beginner_team_to_growth_tier_on_first_card_added(self, mock_stripe):
		frappe.db.set_value(
			"Team", self.team.name, {"apply_limits": 1, "tier": "Beginner", "spending_limit": 100}
		)

		payment_method = frappe.get_doc(
			{
				"doctype": "Stripe Payment Method",
				"team": self.team.name,
				"stripe_customer_id": "cus_test123",
				"stripe_payment_method_id": "pm_test123",
			}
		).insert(ignore_permissions=True)

		payment_method.set_default()

		self.assertEqual(frappe.db.get_value("Team", self.team.name, "payment_mode"), "Card")
		self.assertEqual(frappe.db.get_value("Team", self.team.name, "tier"), "Growth")
		self.assertEqual(frappe.db.get_value("Team", self.team.name, "spending_limit"), 250)

	@patch("press.press.doctype.stripe_payment_method.stripe_payment_method.get_stripe")
	def test_set_default_leaves_tier_unchanged_when_limits_not_applied(self, mock_stripe):
		frappe.db.set_value(
			"Team", self.team.name, {"apply_limits": 0, "tier": "Beginner", "spending_limit": 100}
		)

		payment_method = frappe.get_doc(
			{
				"doctype": "Stripe Payment Method",
				"team": self.team.name,
				"stripe_customer_id": "cus_test123",
				"stripe_payment_method_id": "pm_test123",
			}
		).insert(ignore_permissions=True)

		payment_method.set_default()

		self.assertEqual(frappe.db.get_value("Team", self.team.name, "tier"), "Beginner")
		self.assertEqual(frappe.db.get_value("Team", self.team.name, "spending_limit"), 100)

	@patch("press.press.doctype.stripe_payment_method.stripe_payment_method.get_stripe")
	def test_set_default_leaves_a_team_already_past_beginner_tier_unchanged(self, mock_stripe):
		frappe.db.set_value(
			"Team", self.team.name, {"apply_limits": 1, "tier": "Advance", "spending_limit": 2500}
		)

		payment_method = frappe.get_doc(
			{
				"doctype": "Stripe Payment Method",
				"team": self.team.name,
				"stripe_customer_id": "cus_test123",
				"stripe_payment_method_id": "pm_test123",
			}
		).insert(ignore_permissions=True)

		payment_method.set_default()

		self.assertEqual(frappe.db.get_value("Team", self.team.name, "tier"), "Advance")
		self.assertEqual(frappe.db.get_value("Team", self.team.name, "spending_limit"), 2500)

	@patch("press.press.doctype.stripe_payment_method.stripe_payment_method.get_stripe")
	def test_deleting_payment_method_detaches_it_from_stripe(self, mock_stripe):
		payment_method = frappe.get_doc(
			{
				"doctype": "Stripe Payment Method",
				"team": self.team.name,
				"stripe_customer_id": "cus_test123",
				"stripe_payment_method_id": "pm_test123",
			}
		).insert(ignore_permissions=True)

		payment_method.delete()

		mock_stripe.return_value.PaymentMethod.detach.assert_called_once_with("pm_test123")
		self.assertFalse(frappe.db.exists("Stripe Payment Method", payment_method.name))

	@patch("press.press.doctype.stripe_payment_method.stripe_payment_method.get_stripe")
	def test_deleting_payment_method_raises_when_stripe_detach_fails(self, mock_stripe):
		mock_stripe.return_value.PaymentMethod.detach.side_effect = Exception("stripe unavailable")

		payment_method = frappe.get_doc(
			{
				"doctype": "Stripe Payment Method",
				"team": self.team.name,
				"stripe_customer_id": "cus_test123",
				"stripe_payment_method_id": "pm_test123",
			}
		).insert(ignore_permissions=True)

		self.assertRaisesRegex(Exception, "stripe unavailable", payment_method.delete)
		mock_stripe.return_value.PaymentMethod.detach.assert_called_once_with("pm_test123")

	@patch("press.press.doctype.team_deletion_request.payment_erasure.get_stripe")
	@patch("press.press.doctype.stripe_payment_method.stripe_payment_method.get_stripe")
	def test_disabling_the_team_blanks_detaches_and_deletes_every_card_and_clears_the_default(
		self, card_stripe: Mock, erasure_stripe: Mock
	):
		first = insert_payment_method(self.team.name, "pm_first")
		second = insert_payment_method(self.team.name, "pm_second")
		self.team.db_set("default_payment_method", first)

		self.team.disable_account()

		stripe = erasure_stripe.return_value
		self.assertEqual(called_ids(stripe.PaymentMethod.modify), {"pm_first", "pm_second"})
		self.assertEqual(called_ids(stripe.PaymentMethod.detach), {"pm_first", "pm_second"})
		card_stripe.return_value.PaymentMethod.detach.assert_not_called()
		self.assertFalse(frappe.db.exists("Stripe Payment Method", {"name": ("in", [first, second])}))
		self.assertFalse(frappe.db.get_value("Team", self.team.name, "default_payment_method"))
		self.assertEqual(frappe.db.get_value("Team", self.team.name, "enabled"), 0)

	@patch("press.press.doctype.team_deletion_request.payment_erasure.get_stripe")
	def test_disabling_the_team_for_its_deletion_keeps_the_cards_for_the_erasure(self, erasure_stripe: Mock):
		card = insert_payment_method(self.team.name, "pm_kept")

		self.team.disable_account(keep_cards=True)

		erasure_stripe.return_value.PaymentMethod.detach.assert_not_called()
		self.assertTrue(frappe.db.exists("Stripe Payment Method", card))

	@patch("press.press.doctype.stripe_payment_method.stripe_payment_method.get_stripe")
	def test_deleting_a_card_with_a_failed_payment_webhook_log_clears_the_link_of_the_log(self, mock_stripe):
		payment_method = insert_payment_method(self.team.name, "pm_failed")
		log = frappe.get_doc(
			doctype="Stripe Webhook Log",
			name=f"evt_{frappe.generate_hash(length=10)}",
			event_type="payment_intent.payment_failed",
			stripe_payment_method=payment_method,
		)
		log.db_insert()

		frappe.delete_doc("Stripe Payment Method", payment_method, ignore_permissions=True)

		self.assertIsNone(frappe.db.get_value("Stripe Webhook Log", log.name, "stripe_payment_method"))


def insert_payment_method(team: str, payment_method_id: str) -> str:
	payment_method = frappe.get_doc(
		doctype="Stripe Payment Method",
		team=team,
		stripe_customer_id="cus_test123",
		stripe_payment_method_id=payment_method_id,
	).insert(ignore_permissions=True)
	return str(payment_method.name)


def called_ids(method: Mock) -> set[str]:
	return {call.args[0] for call in method.call_args_list}
