"""The site config that some marketplace apps need. Keys come from Press Settings."""

from __future__ import annotations

from typing import TYPE_CHECKING

import frappe

if TYPE_CHECKING:
	from press.press.doctype.site.site import Site

# App, then the site config key and the Press Settings field that has its value.
APP_KEYS = {
	"india_compliance": {"ic_api_secret": "ic_key"},
	"india_payroll": {
		"ip_tds_api_key": "india_payroll_api_key",
		"ip_tds_api_secret": "india_payroll_api_secret",
	},
}
# These replace the keys after an uninstall.
UNUSED_VALUES = {"india_compliance": "test_key", "india_payroll": "test"}
MAIL_APP = "email_delivery_service"
MAIL_KEYS = ["mail_login", "mail_password", "mail_port", "mail_server"]


def add_app_config(app: str, site: Site) -> None:
	if app == MAIL_APP:
		site.update_site_config(get_mail_config(site.name))
	elif app in APP_KEYS and (config := get_keys(app)):
		site.update_site_config(config)


def remove_app_config(app: str, site: Site) -> None:
	if app == MAIL_APP:
		site.delete_multiple_config(MAIL_KEYS)
	elif app in APP_KEYS:
		site.update_site_config(dict.fromkeys(APP_KEYS[app], UNUSED_VALUES[app]))


def get_keys(app: str) -> dict[str, str]:
	"""Return all keys of the app or none, so a site never gets half of a pair."""
	settings = frappe.get_cached_doc("Press Settings")
	keys = {key: settings.get_password(field, raise_exception=False) for key, field in APP_KEYS[app].items()}
	if all(keys.values()):
		return keys

	# The install of the app must not fail for this.
	frappe.log_error(f"Press Settings does not have the keys of {app}")
	return {}


def get_mail_config(site: str) -> dict[str, str | int | None]:
	return {
		f"sk_{MAIL_APP}": frappe.db.get_value(
			"Subscription",
			{"site": site, "document_type": "Marketplace App", "document_name": MAIL_APP},
			"secret_key",
		),
		"mail_login": f"notifications@{site}",
		# The app sends over its own API, so these only fill the fields that Frappe needs.
		"mail_password": "password",
		"mail_port": 587,
		"mail_server": "smtp.gmail.com",
	}
