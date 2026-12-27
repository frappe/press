# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import frappe
from frappe import _
from frappe.query_builder.functions import Coalesce
from frappe.utils import cint

from press.guards import role_guard

from .step import Step, count, get_target


class Servers:
	def __init__(self, team: str):
		self.team = team
		self.data = self.get_servers()

	def get_servers(self) -> list[frappe._dict]:
		from press.press.doctype.server.server import MALWARE_SCAN_MIN_RAM

		servers = self.get_query().run(as_dict=True)
		for server in servers:
			server.can_scan = cint(server.pop("ram")) >= MALWARE_SCAN_MIN_RAM
			server.last_scan = self.get_last_scan(server.name) if server.scans_malware else None
		return servers

	def get_query(self):
		"""Shared and self-hosted servers have neither a firewall nor scans in the dashboard."""
		Server = frappe.qb.DocType("Server")
		Firewall = frappe.qb.DocType("Server Firewall")
		query = (
			frappe.qb.from_(Server)
			.left_join(Firewall)
			.on(Firewall.server_id == Server.name)
			.select(Server.name, Server.ram, Server.enable_malware_scan.as_("scans_malware"))
			.select(Coalesce(Server.title, Server.name).as_("label"))
			.select(Firewall.enabled.as_("has_firewall"))
			.where((Server.team == self.team) & (Server.status != "Archived"))
			.where((Server.public == 0) & (Server.is_self_hosted == 0))
			.orderby(Server.name)
		)
		return role_guard.filter_permitted(query, "Server", Server.name)

	def get_last_scan(self, server: str) -> frappe._dict | None:
		filters = {"server": server, "status": ("not in", ("Pending", "Running"))}
		return frappe.db.get_value(
			"Malware Scan", filters, ["status", "modified"], as_dict=True, order_by="creation desc"
		)

	def steps(self) -> list[Step]:
		infected = [
			server for server in self.data if server.last_scan and server.last_scan.status == "Infected"
		]
		unprotected = [server for server in self.data if not server.has_firewall]
		without_scan = [server for server in self.data if server.can_scan and not server.scans_malware]
		steps: list[Step] = []
		if infected:
			steps.append(
				Step(
					priority="High",
					title=_("The last malware scan found files on {0}").format(
						count(infected, "server", "servers")
					),
					text=_("Our notification names the files. Delete the ones you don't recognise."),
					target=get_target("servers", infected),
				)
			)
		if unprotected:
			steps.append(
				Step(
					priority="Low",
					title=count(unprotected, "server has its", "servers have their") + " firewall off",
					text=_("Turn on the firewall to choose which addresses can connect."),
					target=get_target("servers", unprotected),
				)
			)
		if without_scan:
			steps.append(
				Step(
					priority="Low",
					title=count(without_scan, "server does", "servers do") + " not scan uploads for malware",
					text=_("Turn on the daily scan of uploaded files."),
					target=get_target("servers", without_scan),
				)
			)
		return steps
