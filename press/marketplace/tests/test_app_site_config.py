# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.marketplace.app_site_config import MAIL_APP
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.marketplace_app.marketplace_app import marketplace_app_hook
from press.press.doctype.marketplace_app.test_marketplace_app import create_test_marketplace_app


class TestAppSiteConfig(FrappeTestCase):
	def setUp(self):
		self.site = Mock()
		self.site.name = "site.example"

	def tearDown(self):
		frappe.db.rollback()

	def set_keys(self, **keys: str) -> None:
		settings = frappe.get_single("Press Settings")
		settings.update(keys)
		settings.flags.ignore_mandatory = True
		settings.flags.ignore_validate = True
		settings.save()

	def test_install_writes_the_keys_from_press_settings(self):
		self.set_keys(ic_key="compliance", india_payroll_api_key="id", india_payroll_api_secret="hidden")

		marketplace_app_hook("india_compliance", self.site)
		self.site.update_site_config.assert_called_once_with({"ic_api_secret": "compliance"})

		marketplace_app_hook("india_payroll", self.site)
		self.site.update_site_config.assert_called_with(
			{"ip_tds_api_key": "id", "ip_tds_api_secret": "hidden"}
		)

	def test_a_missing_key_does_not_stop_the_install_or_write_half_a_pair(self):
		self.set_keys(india_payroll_api_key="id", india_payroll_api_secret="")
		with patch("press.marketplace.app_site_config.frappe.log_error") as log_error:
			marketplace_app_hook("india_payroll", self.site)

		self.site.update_site_config.assert_not_called()
		log_error.assert_called_once()

	def test_uninstall_removes_the_keys(self):
		marketplace_app_hook("india_payroll", self.site, "uninstall")
		self.site.update_site_config.assert_called_once_with(
			{"ip_tds_api_key": "test", "ip_tds_api_secret": "test"}
		)

		marketplace_app_hook(MAIL_APP, self.site, "uninstall")
		self.site.delete_multiple_config.assert_called_once()

	def test_mail_app_gets_the_secret_of_its_own_site(self):
		with patch("press.marketplace.app_site_config.frappe.db.get_value", return_value="own") as get_value:
			from press.marketplace.app_site_config import add_app_config

			add_app_config(MAIL_APP, self.site)

		self.assertEqual(get_value.call_args.args[1]["site"], "site.example")
		config = self.site.update_site_config.call_args.args[0]
		self.assertEqual(
			(config["sk_email_delivery_service"], config["mail_login"]), ("own", "notifications@site.example")
		)

	def test_other_apps_change_nothing(self):
		for operation in ("install", "uninstall"):
			marketplace_app_hook("erpnext", self.site, operation)
		self.assertEqual(self.site.method_calls, [])

	def test_a_script_that_is_on_runs_instead(self):
		create_test_app("india_compliance", "India Compliance")
		app = create_test_marketplace_app("india_compliance")
		app.db_set({"run_after_install_script": 1, "after_install_script": "pass"})
		with patch("press.press.doctype.marketplace_app.marketplace_app.safe_exec") as safe_exec:
			marketplace_app_hook("india_compliance", self.site)

		safe_exec.assert_called_once()
		self.site.update_site_config.assert_not_called()
