# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

import frappe
import requests

TIMEOUT_SECONDS = 15


class Central:
	"""Client for Central, the Frappe Cloud v2 control plane. Credentials live in Press Settings."""

	def __init__(self):
		settings = frappe.get_cached_doc("Press Settings")
		self.url = (settings.cloud_v2_base_url or "").rstrip("/")
		self.token = settings.get_password("cloud_v2_auth_token", raise_exception=False) or ""

	@property
	def is_configured(self) -> bool:
		return bool(self.url and self.token)

	def create_signup(
		self,
		email: str,
		first_name: str,
		last_name: str | None,
		country: str,
		product: str,
		phone: str | None,
		anonymous_id: str | None,
		agreed_to_partner_consent: bool = False,
	) -> str:
		"""Make the user and team on v2. Return a one-time login URL that expires after 2 minutes."""
		response = requests.post(
			f"{self.url}/api/method/central.api.signups.create_press_signup",
			headers={"X-Press-Token": self.token},
			json={
				"email": email,
				"first_name": first_name,
				"last_name": last_name,
				"country": country,
				"product": product,
				"phone": phone,
				"aid": anonymous_id,
				"agreed_to_partner_consent": agreed_to_partner_consent,
			},
			timeout=TIMEOUT_SECONDS,
		)
		response.raise_for_status()
		return response.json()["message"]["login_url"]
