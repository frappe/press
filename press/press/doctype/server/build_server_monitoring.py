# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import frappe
from frappe.query_builder.functions import Count, Min

from press.press.doctype.server.server_monitoring import RAVEN_SERVER_ALERTS_CHANNEL
from press.utils.raven import send_raven_message

STUCK_BUILD_MINUTES = 60
STUCK_BUILD_MINIMUM_COUNT = 3
# An older Running build is a leftover that nothing will finish, not a sign of a stuck server
STUCK_BUILD_WINDOW_HOURS = 24


def alert_on_stuck_build_servers() -> None:
	"""Alert when a build server in rotation has builds that run for long, and finishes none.

	A hung dockerd fails no build, so the failure-rate alerts miss it: builds only pile up.
	"""
	finishing = _get_servers_with_recent_successful_builds()
	in_rotation = _get_build_servers_in_rotation()
	servers = [
		row
		for row in _get_stuck_builds_by_server()
		if row.build_server in in_rotation and row.build_server not in finishing
	]
	if servers:
		_send_stuck_build_servers_alert(servers)


def _get_stuck_builds_by_server() -> list[frappe._dict]:
	now = frappe.utils.now_datetime()
	window_start = frappe.utils.add_to_date(now, hours=-STUCK_BUILD_WINDOW_HOURS)
	window_end = frappe.utils.add_to_date(now, minutes=-STUCK_BUILD_MINUTES)
	Build = frappe.qb.DocType("Deploy Candidate Build")
	return (
		frappe.qb.from_(Build)
		.select(Build.build_server, Count("*").as_("builds"), Min(Build.build_start).as_("oldest_start"))
		.where(Build.status.isin(["Preparing", "Running"]))
		.where(Build.build_start.between(window_start, window_end))
		.groupby(Build.build_server)
		.having(Count("*") >= STUCK_BUILD_MINIMUM_COUNT)
		.run(as_dict=True)
	)


def _get_servers_with_recent_successful_builds() -> set[str]:
	since = frappe.utils.add_to_date(None, minutes=-STUCK_BUILD_MINUTES)
	return set(
		frappe.get_all(
			"Deploy Candidate Build",
			filters={"status": "Success", "build_end": (">", since)},
			pluck="build_server",
			distinct=True,
		)
	)


def _get_build_servers_in_rotation() -> set[str]:
	# A server out of rotation is already being handled
	return set(frappe.get_all("Server", filters={"use_for_build": 1, "status": "Active"}, pluck="name"))


def _send_stuck_build_servers_alert(servers: list[frappe._dict]) -> None:
	criteria = (
		f"{STUCK_BUILD_MINIMUM_COUNT} or more builds running for more than {STUCK_BUILD_MINUTES}m, "
		f"and no build succeeded in the last {STUCK_BUILD_MINUTES}m. Check dockerd on the server."
	)
	lines = [
		f"**Build Servers With Stuck Builds** - {len(servers)}",
		"",
		criteria,
		"",
		"| Server | Stuck Builds | Oldest Build Started |",
		"| --- | --- | --- |",
	]
	lines.extend(_describe_stuck_build_server(row) for row in servers)
	send_raven_message("\n".join(lines), RAVEN_SERVER_ALERTS_CHANNEL)


def _describe_stuck_build_server(row: frappe._dict) -> str:
	link = frappe.utils.get_url(f"/app/deploy-candidate-build?build_server={row.build_server}&status=Running")
	return f"| [{row.build_server}]({link}) | {row.builds} | {row.oldest_start:%Y-%m-%d %H:%M} |"
