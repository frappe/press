# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
import stripe
from frappe.tests import IntegrationTestCase

from press.press.doctype.team.test_team import create_paid_invoice, create_test_team
from press.press.doctype.team_deletion_request.personal_data_erasure import FAILURE_COMMENT, erase

PAYMENT_ERASURE = "press.press.doctype.team_deletion_request.payment_erasure"


@patch("frappe.db.commit", new=Mock())
@patch(f"{PAYMENT_ERASURE}.get_razorpay_client")
@patch(f"{PAYMENT_ERASURE}.get_stripe")
class TestOwnedTeamBillingErasure(IntegrationTestCase):
	"""An owner deletes their account. Their teams stay, without the payment and billing data."""

	def setUp(self):
		super().setUp()
		self.email = f"{frappe.generate_hash(length=10)}@example.com"
		self.team = create_test_team(email=self.email)
		with patch("frappe.sendmail"):
			request = {"doctype": "Personal Data Deletion Request", "email": self.email}
			self.request = frappe.get_doc(request).insert(ignore_permissions=True)
		self.request.db_set("status", "Pending Approval")

	def tearDown(self):
		frappe.db.rollback()

	def add_payment_data(self, get_stripe: Mock, get_razorpay_client: Mock):
		self.team.db_set(
			{"stripe_customer_id": "cus_owner", "razorpay_customer_id": "cust_owner", "billing_name": "Jane"}
		)
		card = {"doctype": "Stripe Payment Method", "name": frappe.generate_hash(), "team": self.team.name}
		card |= {"stripe_payment_method_id": "pm_owner", "stripe_customer_id": "cus_owner"}
		frappe.get_doc({**card, "name_on_card": "Jane Doe"}).db_insert()
		get_stripe.return_value.error.InvalidRequestError = stripe.error.InvalidRequestError
		get_stripe.return_value.PaymentMethod.retrieve.return_value = Mock(customer="cus_owner")
		get_razorpay_client.return_value.token.all.return_value = {"items": [{"id": "token_owner"}]}
		return card["name"]

	def erase(self):
		with patch("frappe.sendmail"):
			erase(str(self.request.name))

	def status(self) -> str:
		return frappe.db.get_value(self.request.doctype, self.request.name, "status")

	def test_owner_deletion_erases_the_payment_and_billing_data_of_the_team(
		self, get_stripe: Mock, get_razorpay_client: Mock
	):
		card = self.add_payment_data(get_stripe, get_razorpay_client)
		invoice = create_paid_invoice(self.team)
		member = create_test_team().user
		self.team.append("team_members", {"user": member})
		self.team.save(ignore_permissions=True)

		self.erase()

		self.assertEqual(self.status(), "Deleted")
		get_stripe.return_value.PaymentMethod.detach.assert_called_once_with("pm_owner")
		get_stripe.return_value.Customer.delete.assert_called_once_with("cus_owner")
		razorpay = get_razorpay_client.return_value
		razorpay.token.delete.assert_called_once_with("cust_owner", "token_owner")
		razorpay.customer.edit.assert_called_once()
		fields = ["enabled", "stripe_customer_id", "razorpay_customer_id", "billing_name"]
		self.assertEqual(frappe.db.get_value("Team", self.team.name, fields), (0, None, None, None))
		self.assertFalse(frappe.db.exists("Stripe Payment Method", card))
		self.assertTrue(frappe.db.exists("Invoice", invoice.name))
		self.assertTrue(frappe.db.exists("Team Member", {"parent": self.team.name, "user": member}))

	def test_owner_deletion_blanks_the_card_without_the_country_that_stripe_cannot_unset(
		self, get_stripe: Mock, get_razorpay_client: Mock
	):
		self.add_payment_data(get_stripe, get_razorpay_client)

		self.erase()

		self.assertEqual(self.status(), "Deleted")
		details = get_stripe.return_value.PaymentMethod.modify.call_args.kwargs["billing_details"]
		self.assertEqual(details["name"], "")
		self.assertEqual(details["address"]["line1"], "")
		self.assertNotIn("country", details["address"])

	@patch("frappe.log_error", new=Mock())
	def test_owner_deletion_detaches_a_declined_card_that_stripe_refuses_to_blank(
		self, get_stripe: Mock, get_razorpay_client: Mock
	):
		card = self.add_payment_data(get_stripe, get_razorpay_client)
		get_stripe.return_value.error.CardError = stripe.error.CardError
		declined = stripe.error.CardError("Your card was declined.", None, "card_declined")
		get_stripe.return_value.PaymentMethod.modify.side_effect = declined

		self.erase()

		self.assertEqual(self.status(), "Deleted")
		get_stripe.return_value.PaymentMethod.detach.assert_called_once_with("pm_owner")
		get_stripe.return_value.Customer.delete.assert_called_once_with("cus_owner")
		self.assertFalse(frappe.db.exists("Stripe Payment Method", card))

	@patch("frappe.log_error", new=Mock())
	@patch("frappe.db.rollback", new=Mock())
	def test_stripe_failure_keeps_the_account_until_a_retry(
		self, get_stripe: Mock, get_razorpay_client: Mock
	):
		self.add_payment_data(get_stripe, get_razorpay_client)
		get_stripe.return_value.Customer.delete.side_effect = RuntimeError("stripe is down")

		self.erase()

		self.assertEqual(self.status(), "Pending Approval")
		filters = {"reference_doctype": self.request.doctype, "reference_name": self.request.name}
		self.assertEqual(frappe.get_last_doc("Comment", filters=filters).content, FAILURE_COMMENT)
		self.assertTrue(frappe.db.exists("User", self.email))
		self.assertEqual(frappe.db.get_value("Team", self.team.name, "stripe_customer_id"), "cus_owner")

		get_stripe.return_value.Customer.delete.side_effect = None
		self.erase()

		self.assertEqual(self.status(), "Deleted")
		self.assertFalse(frappe.db.exists("User", self.email))
		self.assertIsNone(frappe.db.get_value("Team", self.team.name, "stripe_customer_id"))

	@patch("frappe.log_error", new=Mock())
	@patch("frappe.db.rollback", new=Mock())
	def test_retry_after_a_failure_in_another_team_skips_the_erased_team(
		self, get_stripe: Mock, get_razorpay_client: Mock
	):
		second = create_test_team()
		second.db_set("user", self.email)
		self.team.db_set("stripe_customer_id", "cus_first")
		second.db_set("stripe_customer_id", "cus_failing")
		get_stripe.return_value.error.InvalidRequestError = stripe.error.InvalidRequestError
		failures = [RuntimeError("stripe is down")]

		def delete_customer(customer: str):
			if customer == "cus_failing" and failures:
				raise failures.pop()

		delete = get_stripe.return_value.Customer.delete
		delete.side_effect = delete_customer

		self.erase()
		self.assertEqual(self.status(), "Pending Approval")
		self.assertTrue(frappe.db.exists("User", self.email))

		self.erase()

		self.assertEqual(self.status(), "Deleted")
		deleted = [call.args[0] for call in delete.call_args_list]
		self.assertEqual((deleted.count("cus_first"), deleted.count("cus_failing")), (1, 2))

	def test_member_deletion_keeps_the_billing_data_of_the_team(
		self, get_stripe: Mock, get_razorpay_client: Mock
	):
		self.team.db_set("user", "Administrator")
		self.team.db_set({"stripe_customer_id": "cus_team", "billing_name": "Team Corp"})

		self.erase()

		self.assertEqual(self.status(), "Deleted")
		get_stripe.assert_not_called()
		get_razorpay_client.assert_not_called()
		values = frappe.db.get_value("Team", self.team.name, ["stripe_customer_id", "billing_name"])
		self.assertEqual(values, ("cus_team", "Team Corp"))
