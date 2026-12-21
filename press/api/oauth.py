import frappe
from frappe.utils.oauth import get_oauth2_authorize_url


@frappe.whitelist(allow_guest=True)
def oauth_authorize_url(provider):
	return get_oauth2_authorize_url(provider, None)
