# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

from typing import Literal

import frappe
from frappe.rate_limiter import rate_limit

from press.guards import role_guard
from press.press.doctype.enterprise_contract.card_payment import (
	card_label,
	close_card_payment,
	record_paid_intent,
	saved_card,
	start_card_payment,
)
from press.press.doctype.enterprise_contract.enterprise_contract import (
	ALREADY_PAID,
	VISIBLE_STATUSES,
	EnterpriseContract,
	bank_transfer_details,
	create_contract,
	lock_team_orders,
	open_contract_name,
	purchased_credit,
	team_contracts,
)
from press.press.doctype.enterprise_contract.sales_enquiry import send_enquiry
from press.press.doctype.enterprise_warranty_plan.enterprise_warranty_plan import enabled_plans, gst_split
from press.utils import get_current_team, is_partner_user, is_user_part_of_team
from press.utils.billing import get_publishable_key

PARTNER_ORDER_BLOCKED = "Partners can't place Enterprise orders. Please ask the customer to place the order from their own account."
PARTNER_PAYMENT_BLOCKED = (
	"Partners can't pay for Enterprise contracts. Please ask the customer to pay from their own account."
)
CARD_CUSTOMER_ONLY = (
	"Only a member of this team can pay by card. Please ask the team owner to pay from their account."
)
NO_CONTRACT = "This team has no Enterprise contract to pay. Please place an order from the Contracts page."


@frappe.whitelist()
@role_guard.api("billing")
def get():
	team = get_current_team(get_doc=True)
	return {
		"plans": enabled_plans(team.currency),
		"open_contract": open_contract_name(team.name),
		"gst_split": gst_split(team.billing_address),
		"contracts": team_contracts(team.name),
		"order_blocked": PARTNER_ORDER_BLOCKED if acts_as_partner(team) else None,
		"premium_servers": premium_servers(team.name),
	}


# Enterprise support comes with these servers' plans, so the page tells the team before it sells the warranty.
def premium_servers(team: str) -> list[dict]:
	server = frappe.qb.DocType("Server")
	plan = frappe.qb.DocType("Server Plan")
	return (
		frappe.qb.from_(server)
		.join(plan)
		.on(server.plan == plan.name)
		.select(server.name, server.title)
		.where(server.team == team)
		.where(server.status == "Active")
		.where(plan.premium == 1)
		.orderby(server.creation)
	).run(as_dict=True)


# "Talk to our team" on the Enterprise page. Limited, since each request reaches the sales team.
@frappe.whitelist()
@role_guard.api("billing")
@rate_limit(limit=5, seconds=60 * 60)
def contact_sales(details: dict | str):
	send_enquiry(get_current_team(get_doc=True), frappe.parse_json(details))


@frappe.whitelist()
@role_guard.api("billing")
def get_contract(name: str):
	team = get_current_team(get_doc=True)
	if not frappe.db.exists("Enterprise Contract", {"name": name, "team": team.name}):
		frappe.throw("We could not find this contract. Please open it from the Contracts list.")
	contract = EnterpriseContract("Enterprise Contract", name)
	return {"contract": contract.as_dashboard(), **payment_options(team, contract)}


# What the dashboard can offer to pay with, for an order or a renewal.
def payment_options(team, contract: EnterpriseContract) -> dict:
	inr = team.currency == "INR"
	card = None if inr else saved_card(team.name)
	credit_balance = purchased_credit(team.name)
	return {
		"bank_transfer": bank_transfer_details() if inr else None,
		"saved_card": {"label": card_label(card["brand"], card["last_4"])} if card else None,
		"credit_balance": credit_balance,
		"payment_blocked": PARTNER_PAYMENT_BLOCKED if acts_as_partner(team) else None,
		"card_blocked": None if inr or is_customer(team) else CARD_CUSTOMER_ONLY,
		"publishable_key": None if inr else get_publishable_key(),
		"payment_methods": payment_methods(team, contract, bool(card), credit_balance),
	}


# The methods the Pay dialog offers, in its order. A bank transfer is paid from the overview.
def payment_methods(
	team, contract: EnterpriseContract, has_saved_card: bool, credit_balance: float
) -> list[str]:
	if not contract.payment_due() or contract.pending_transfer_reference() or acts_as_partner(team):
		return []
	methods = []
	if contract.payment_gateway == "Stripe" and is_customer(team):
		methods = ["saved_card", "save_card", "new_card"] if has_saved_card else ["save_card", "new_card"]
	if credit_balance >= contract.amount_due(with_gst=False)["total"]:
		methods.append("credits")
	return methods


# Places the order only. The dashboard then pays it on the contract page.
@frappe.whitelist()
@role_guard.api("billing")
def submit(order: dict | str):
	team = get_current_team(get_doc=True)
	if acts_as_partner(team):
		frappe.throw(PARTNER_ORDER_BLOCKED)
	# Taken first, so that an order placed at the same time cannot start a payment we then miss.
	lock_team_orders(team.name)
	if close_awaiting_card_payment():
		return {"contract": open_contract_name(team.name), "message": ALREADY_PAID}
	contract = create_contract(team, frappe.parse_json(order))
	return {"contract": contract.name, "message": None}


@frappe.whitelist()
@role_guard.api("billing")
def pay(method: Literal["saved_card", "new_card", "credits"]):
	team = get_current_team(get_doc=True)
	if acts_as_partner(team):
		frappe.throw(PARTNER_PAYMENT_BLOCKED)
	# Locked so that a double click pays once.
	contract = payable_contract()
	# Checked first, so that a refused card payment does not cancel the customer's open intent.
	if method != "credits":
		validate_card_payment(team, contract)
	if close_card_payment(contract):
		return {"payment": None, "message": ALREADY_PAID}
	if method == "credits":
		contract.pay_with_credits()
		return {"payment": None, "message": None}
	return {"payment": start_card_payment(contract, use_saved_card=method == "saved_card"), "message": None}


# Called after the dashboard confirms a card payment, in case the webhook is late.
@frappe.whitelist()
@role_guard.api("billing")
def confirm_card_payment():
	name = open_contract_name(get_current_team())
	if not name:
		frappe.throw("No Enterprise contract found")
	# Locked so that the webhook and this record the payment once.
	contract = EnterpriseContract("Enterprise Contract", name, for_update=True)
	record_paid_intent(contract)
	return contract.as_dashboard()


@frappe.whitelist()
@role_guard.api("billing")
def submit_transfer_reference(reference: str):
	if acts_as_partner(get_current_team(get_doc=True)):
		frappe.throw(PARTNER_PAYMENT_BLOCKED)
	contract = payable_contract()
	contract.submit_transfer_reference(reference)
	return contract.as_dashboard()


@frappe.whitelist()
@role_guard.api("billing")
def cancel_order():
	name = awaiting_contract_name()
	if not name:
		frappe.throw("No Enterprise order is waiting for payment")
	contract = EnterpriseContract("Enterprise Contract", name, for_update=True)
	if close_card_payment(contract):
		return {"message": ALREADY_PAID}
	contract.cancel_order()
	return {"message": None}


# A partner team, or a partner's owner or member acting in a customer's team.
def acts_as_partner(team) -> bool:
	return bool(team.erpnext_partner) or is_partner_user(frappe.session.user)


# The team's owner or a member, not staff or a partner acting in it.
def is_customer(team) -> bool:
	return is_user_part_of_team(frappe.session.user, team.name)


def validate_card_payment(team, contract: EnterpriseContract):
	if contract.payment_gateway != "Stripe":
		frappe.throw(
			"This contract is paid by bank transfer. Please use the bank details on the contract page."
		)
	if not is_customer(team):
		frappe.throw(CARD_CUSTOMER_ONLY)


# The team's order, or its contract with the renewal open. A locking read, so that a
# request which waited sees the payment another one just made.
def payable_contract() -> EnterpriseContract:
	name = frappe.db.get_value(
		"Enterprise Contract",
		{"team": get_current_team(), "status": ("in", VISIBLE_STATUSES)},
		"name",
		for_update=True,
	)
	if not name:
		frappe.throw(NO_CONTRACT)
	contract = EnterpriseContract("Enterprise Contract", name, for_update=True)
	contract.validate_payment_due()
	return contract


# Recorded instead of raised, because an error rolls the recorded payment back.
def close_awaiting_card_payment() -> bool:
	name = awaiting_contract_name()
	return bool(name) and close_card_payment(EnterpriseContract("Enterprise Contract", name, for_update=True))


def awaiting_contract_name() -> str | None:
	return frappe.db.get_value(
		"Enterprise Contract",
		{"team": get_current_team(), "status": "Awaiting Payment"},
		"name",
		for_update=True,
	)
