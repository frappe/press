# Copyright (c) 2023, Frappe and Contributors
# See license.txt

import frappe
from frappe.core.doctype.log_settings.log_settings import LogType
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, now_datetime

from press.press.doctype.ansible_console_log.ansible_console_log import AnsibleConsoleLog


def insert_ansible_console_log(age_in_days: int) -> str:
	log = frappe.get_doc(
		doctype="Ansible Console Log",
		name=frappe.generate_hash(),
		command="cat /etc/hostname",
		output=[{"host": "f1.example.com", "status": "Success", "output": "f1"}],
		creation=add_to_date(now_datetime(), days=-age_in_days),
	)
	log.db_insert()
	for row in log.get("output"):
		row.db_insert()
	return log.name


def output_exists(log: str) -> bool:
	return bool(frappe.db.exists("Ansible Console Output", {"parent": log}))


class TestAnsibleConsoleLog(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_log_settings_can_clear_ansible_console_logs(self):
		self.assertTrue(issubclass(AnsibleConsoleLog, LogType))

	def test_clear_old_logs_deletes_old_logs_with_their_output_and_keeps_newer_logs(self):
		old = insert_ansible_console_log(366)
		recent = insert_ansible_console_log(364)

		AnsibleConsoleLog.clear_old_logs(365)

		self.assertFalse(frappe.db.exists("Ansible Console Log", old))
		self.assertFalse(output_exists(old))
		self.assertTrue(frappe.db.exists("Ansible Console Log", recent))
		self.assertTrue(output_exists(recent))
