# Copyright (c) 2024, Frappe and Contributors
# See license.txt
from __future__ import annotations

import frappe
from frappe.core.doctype.log_settings.log_settings import LogType
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, now_datetime

from press.press.doctype.sql_playground_log.sql_playground_log import SQLPlaygroundLog


def insert_sql_playground_log(age_in_days: int) -> str:
	log = frappe.new_doc("SQL Playground Log")
	log.name = frappe.generate_hash()
	log.query = "select email from tabUser"
	log.source = "Dashboard"
	log.creation = add_days(now_datetime(), -age_in_days)
	log.db_insert()
	return log.name


class TestSQLPlaygroundLog(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_log_settings_can_clear_sql_playground_logs(self):
		self.assertTrue(issubclass(SQLPlaygroundLog, LogType))

	def test_clear_old_logs_deletes_logs_older_than_retention_and_keeps_newer_logs(self):
		old = insert_sql_playground_log(366)
		recent = insert_sql_playground_log(364)

		SQLPlaygroundLog.clear_old_logs(365)

		self.assertFalse(frappe.db.exists("SQL Playground Log", old))
		self.assertTrue(frappe.db.exists("SQL Playground Log", recent))
