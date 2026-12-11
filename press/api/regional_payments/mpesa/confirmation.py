"""Credit success callbacks that Mpesa had not confirmed when they arrived."""

import json

import frappe
from frappe.utils import add_to_date, now_datetime

from press.api.billing import create_mpesa_payment_record
from press.api.regional_payments.mpesa.utils import PAID, PENDING, stk_push_payment_state
from press.utils import log_error

CONFIRMATION_WINDOW_HOURS = 24


def confirm_authorized_callbacks():
	for log_name in authorized_callbacks():
		frappe.db.savepoint("mpesa_confirmation")
		try:
			confirm_authorized_callback(log_name)
		except Exception:
			# One bad callback must not block the others from being credited
			frappe.db.rollback(save_point="mpesa_confirmation")
			log_error("Mpesa: Could not confirm authorized callback", request_log=log_name)


def authorized_callbacks():
	return frappe.get_all(
		"Mpesa Request Log",
		filters={
			"status": "Authorized",
			"integration_request_service": "Mpesa Express",
			"creation": (">", add_to_date(now_datetime(), hours=-CONFIRMATION_WINDOW_HOURS)),
		},
		pluck="name",
	)


def confirm_authorized_callback(log_name):
	request_log = frappe.get_doc("Mpesa Request Log", log_name)
	state, query_response = stk_push_payment_state(request_log.request_id)
	if state == PENDING:
		return

	if state == PAID:
		create_mpesa_payment_record(frappe._dict(json.loads(request_log.data)))
	request_log.db_set(
		{
			"status": "Completed" if state == PAID else "Failed",
			"output": frappe.as_json(query_response, indent=1),
		}
	)
