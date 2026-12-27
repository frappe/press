# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

from urllib.parse import urlparse

import frappe
from frappe import _
from frappe.utils import now_datetime

from .people import get_team_users
from .step import Step, count

SUPPORT_SCOPES = {
	"login_as_administrator": "Login as Administrator",
	"site_domains": "Domains",
	"site_release_group": "Bench group",
	"bench_ssh": "Bench SSH",
	"server_ssh": "Server SSH",
}


class Access:
	"""Everything besides a password that opens the team's resources. Never the keys themselves."""

	def __init__(self, team: str):
		self.team = team
		users = get_team_users(team)
		self.data: dict = {
			"support": self.get_support_access(),
			"ssh_keys": frappe.get_all(
				"User SSH Key",
				{"user": ("in", users), "is_removed": 0},
				["user", "ssh_fingerprint", "creation"],
				order_by="user, creation",
			),
			"api_users": frappe.get_all(
				"User", {"name": ("in", users), "api_key": ("is", "set")}, pluck="name", order_by="name"
			),
			"webhooks": self.get_webhooks(),
		}

	def get_support_access(self) -> list[dict]:
		filters = {
			"target_team": self.team,
			"status": "Accepted",
			"access_allowed_till": (">", now_datetime()),
		}
		fields = ["name", "requested_by", "access_allowed_till", *SUPPORT_SCOPES]
		return [
			{
				"name": row.name,
				"requested_by": row.requested_by,
				"ends_on": row.access_allowed_till,
				"scopes": [label for field, label in SUPPORT_SCOPES.items() if row[field]],
				"resources": frappe.get_all(
					"Support Access Resource", {"parent": row.name}, pluck="document_name"
				),
			}
			for row in frappe.get_all("Support Access", filters, fields, order_by="access_allowed_till")
		]

	def get_webhooks(self) -> list[dict]:
		webhooks = frappe.get_all("Press Webhook", {"team": self.team, "enabled": 1}, ["endpoint"])
		urls = [urlparse(webhook.endpoint) for webhook in webhooks]
		# The rest of the URL often holds a secret, as with chat apps
		return [{"host": url.hostname, "is_encrypted": url.scheme == "https"} for url in urls]

	def steps(self) -> list[Step]:
		steps: list[Step] = []
		if support := self.data["support"]:
			steps.append(
				Step(
					priority="Low",
					title=_("Support access is open on {0}").format(count(support, "request", "requests")),
					text=_("It ends by itself. Revoke it earlier if you no longer need help."),
					target="/access-requests",
				)
			)
		if plain := [webhook for webhook in self.data["webhooks"] if not webhook["is_encrypted"]]:
			steps.append(
				Step(
					priority="Medium",
					title=count(plain, "webhook uses", "webhooks use") + " http instead of https",
					text=_("Others on the network can read its data and its secret. Use an https address."),
					target="/settings/developer",
				)
			)
		return steps
