import frappe
from frappe.core.doctype.log_settings.log_settings import LogType
from frappe.model.base_document import get_controller
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, now_datetime

from press.access.console_log import PressConsoleLog


def insert_console_log(age_in_days: int) -> str:
	log = frappe.get_doc(
		doctype="Console Log",
		name=frappe.generate_hash(),
		script="select email from tabUser",
		type="SQL",
		creation=add_to_date(now_datetime(), days=-age_in_days),
	)
	log.db_insert()
	return log.name


class TestConsoleLog(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_console_log_uses_the_press_controller_that_log_settings_can_clear(self):
		self.assertIs(get_controller("Console Log"), PressConsoleLog)
		self.assertTrue(issubclass(PressConsoleLog, LogType))

	def test_clear_old_logs_deletes_console_logs_older_than_retention_and_keeps_newer_logs(self):
		old = insert_console_log(366)
		recent = insert_console_log(364)

		PressConsoleLog.clear_old_logs(365)

		self.assertFalse(frappe.db.exists("Console Log", old))
		self.assertTrue(frappe.db.exists("Console Log", recent))
