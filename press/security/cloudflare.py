import frappe
import requests

from press.security import ip_blocklist

API_URL = "https://api.cloudflare.com/client/v4"


def sync_ip_blocklist():
	"""Replace the items of the Cloudflare IP list with the last Network Blocklist, without the proxies."""
	settings = frappe.get_cached_doc("Press Settings")
	account, ip_list = settings.cloudflare_account_id, settings.cloudflare_ip_list_id
	response = requests.put(
		f"{API_URL}/accounts/{account}/rules/lists/{ip_list}/items",
		json=[{"ip": network} for network in ip_blocklist.cloudflare_networks()],
		headers={"Authorization": f"Bearer {settings.get_password('cloudflare_api_token')}"},
		timeout=30,
	)
	response.raise_for_status()
