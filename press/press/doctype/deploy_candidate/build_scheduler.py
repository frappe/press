"""Send each build to the build server with the most free compute.

Prometheus ranks the servers. It scrapes once a minute, so a spike can go unseen for a few
minutes: the chosen server's agent makes a final live check before it gets the build.

See the "Build server scheduler plan" doc. Off unless Press Settings has
`use_live_load_build_scheduler` set; the build count picker in utils.py stays the fallback.
"""

from __future__ import annotations

from datetime import timedelta

import frappe
from frappe.utils import now_datetime

from press.agent import Agent
from press.press.doctype.deploy_candidate.utils import (
	get_active_build_count_by_build_server,
	get_build_server_with_least_active_builds,
	get_build_servers_in_cleanup,
)
from press.press.doctype.server.server_monitoring import (
	_escape_prometheus_regex_literal,
	_get_public_server_pool_prometheus_connection,
	_query_prometheus_vector,
)
from press.utils import servers_using_alternative_port_for_communication


def get_scheduler_settings() -> frappe._dict:
	"""Defaults live in press_settings.json and are stored by the set_build_scheduler_defaults patch"""

	settings = frappe.get_doc("Press Settings")
	return frappe._dict(
		thresholds={
			"io": settings.build_io_threshold,
			"cpu": settings.build_cpu_threshold,
			"memory": settings.build_memory_threshold,
		},
		ramp_window=settings.build_ramp_window,
	)


# Whole disks only, as in the agent: a partition's busy time is already part of its disk's
WHOLE_DISK = "nvme[0-9]+n[0-9]+|sd[a-z]+|vd[a-z]+|xvd[a-z]+"


def get_prometheus_metrics(servers: list[str]) -> dict[str, dict] | None:
	"""clear -> {io_busy, cpu, memory} over the last 5 minutes. None when Prometheus cannot answer."""
	connection = _get_public_server_pool_prometheus_connection()
	if not connection:
		return None

	# Prometheus scrapes a server on port 8443 as server:8443, as get_clusters in api/monitoring.py sets it
	alternative_port = servers_using_alternative_port_for_communication()
	server_by_instance = {
		f"{server}:8443" if server in alternative_port else server: server for server in servers
	}

	instances = "|".join(_escape_prometheus_regex_literal(instance) for instance in server_by_instance)
	selector = f'instance=~"^({instances})$", job="node"'
	queries = {
		"io_busy": f'max by (instance) (rate(node_disk_io_time_seconds_total{{{selector}, device=~"{WHOLE_DISK}"}}[5m]))',
		"cpu": f'1 - avg by (instance) (rate(node_cpu_seconds_total{{{selector}, mode="idle"}}[5m]))',
		"memory": f"1 - node_memory_MemAvailable_bytes{{{selector}}} / node_memory_MemTotal_bytes{{{selector}}}",
	}
	metrics: dict[str, dict] = {}
	for signal, query in queries.items():
		results = _query_prometheus_vector(query, *connection)
		if results is None:
			return None
		for result in results:
			server = server_by_instance[result["metric"]["instance"]]
			metrics.setdefault(server, {})[signal] = float(result["value"][1])

	# A server missing a signal has no recent scrape, so its load is unknown
	return {server: values for server, values in metrics.items() if len(values) == len(queries)}


def get_capacity(server: str, thresholds: dict) -> dict | None:
	"""The agent's live load and verdict, or None when it cannot answer"""
	try:
		return Agent(server).get_build_capacity(thresholds)
	except Exception:
		frappe.logger("build_scheduler").warning(f"No build capacity from {server}", exc_info=True)
		return None


def get_load(capacity: dict, thresholds: dict) -> float:
	"""The busiest signal over its threshold. 1.0 or more means full."""
	return max(
		capacity["io_busy"] / thresholds["io"],
		capacity["cpu"] / thresholds["cpu"],
		capacity["memory"] / thresholds["memory"],
	)


def get_free_capacity(server: str, thresholds: dict) -> float:
	"""How free the server is now, from the agent's live check, for a spike Prometheus has not scraped yet.
	0 when the agent declines or does not answer."""
	capacity = get_capacity(server, thresholds)
	if not (capacity and capacity["accept"]):
		return 0
	return max(1 - get_load(capacity, thresholds), 0)


def rank_servers(platform: str, settings: frappe._dict) -> list[str] | None:
	"""Build servers with room, least loaded first. None when Prometheus cannot answer."""
	servers = frappe.get_all(
		"Server",
		{
			"use_for_build": 1,
			"status": "Active",
			"platform": platform,
			"name": ("not in", get_build_servers_in_cleanup()),
		},
		pluck="name",
	)
	if not servers:
		return []

	metrics = get_prometheus_metrics(servers)
	if metrics is None:
		return None

	ramp_start = now_datetime() - timedelta(minutes=settings.ramp_window)
	load = {}
	not_ramping = []
	ramping = []

	for server in servers:
		if server not in metrics:
			continue  # No recent scrape, so its load is unknown

		load[server] = get_load(metrics[server], settings.thresholds)
		if load[server] >= 1:
			continue  # Full

		if has_ramping_build(get_active_builds(server), ramp_start):
			ramping.append(server)
		else:
			not_ramping.append(server)

	# A ramping server's load does not show its newest build yet, so it goes after the others
	not_ramping.sort(key=lambda server: load[server])
	ramping.sort(key=lambda server: load[server])
	return not_ramping + ramping


def has_ramping_build(builds: list[frappe._dict], ramp_start) -> bool:
	"""A ramping build's load does not show on its server yet"""
	for build in builds:
		if build.status == "Pending":
			return True
		if build.build_start and build.build_start > ramp_start:
			return True
	return False


def get_active_builds(server: str) -> list[frappe._dict]:
	return frappe.get_all(
		"Deploy Candidate Build",
		filters={
			"build_server": server,
			"status": ("in", ["Pending", "Preparing", "Running"]),
			# Same cut-off as get_active_build_count_by_build_server, for builds stuck in Running
			"modified": (">", now_datetime() - timedelta(hours=4)),
		},
		fields=["status", "build_start"],
	)


def rank_servers_by_build_count(platform: str) -> list[str]:
	"""Fallback when Prometheus is down: fewest active builds first"""
	servers = frappe.get_all(
		"Server",
		{
			"use_for_build": True,
			"status": "Active",
			"platform": platform,
			"name": ("not in", get_build_servers_in_cleanup()),
		},
		pluck="name",
	)
	build_count = get_active_build_count_by_build_server()
	return sorted(servers, key=lambda server: build_count[server])


def dispatch_pending_builds():
	"""Runs every 5 seconds: give every waiting build a server, more of them to the freer servers"""
	if not frappe.db.get_single_value("Press Settings", "use_live_load_build_scheduler"):
		return

	settings = get_scheduler_settings()
	waiting = frappe.get_all(
		"Deploy Candidate Build",
		{"status": "Pending", "build_server": ("is", "not set")},
		["name", "platform"],
		order_by="pending_start asc",
	)
	for platform in {build.platform for build in waiting}:
		builds = [build.name for build in waiting if build.platform == platform]
		servers = rank_servers(platform, settings)
		if servers is None:
			# Prometheus is down: rank by build count instead of load
			servers = rank_servers_by_build_count(platform)

		free = {server: get_free_capacity(server, settings.thresholds) for server in servers}
		free = {server: room for server, room in free.items() if room > 0}  # Declined or no answer
		if not free:
			continue

		# Each server's share of the waiting builds follows how free it is
		total = sum(free.values())
		shares = {server: int(len(builds) * room / total) for server, room in free.items()}
		# Rounding down leaves a few builds over: one each to the freest servers
		freest_first = sorted(free, key=lambda server: free[server], reverse=True)
		for server in freest_first[: len(builds) - sum(shares.values())]:
			shares[server] += 1

		# The oldest builds go to the freest server
		for server in freest_first:
			for build in builds[: shares[server]]:
				frappe.db.set_value("Deploy Candidate Build", build, "build_server", server)
				frappe.enqueue_doc(
					"Deploy Candidate Build",
					build,
					"start_build",
					queue="long",
					enqueue_after_commit=True,
				)
			builds = builds[shares[server] :]


def send_waiting_builds_when_scheduler_is_off():
	"""Runs every 5 seconds: once the scheduler is turned off, builds it left waiting go to the old picker"""
	if frappe.db.get_single_value("Press Settings", "use_live_load_build_scheduler"):
		return

	waiting = frappe.get_all(
		"Deploy Candidate Build",
		{
			"status": "Pending",
			"build_server": ("is", "not set"),
			"no_build": False,
			# Older ones are leftovers the stuck build check no longer looks at: do not start them now
			"modified": (">", now_datetime() - timedelta(hours=4)),
		},
		["name", "platform"],
		order_by="pending_start asc",
	)
	for build in waiting:
		# The picker counts the builds given a server before this one, so they spread out
		server = get_build_server_with_least_active_builds(build.platform)
		if not server:
			continue

		frappe.db.set_value("Deploy Candidate Build", build.name, "build_server", server)
		frappe.enqueue_doc(
			"Deploy Candidate Build",
			build.name,
			"start_build",
			queue="long",
			enqueue_after_commit=True,
		)


STUCK_BUILDS_SUBJECT = "Builds stuck in Pending"


def get_stuck_builds() -> frappe._dict:
	"""Builds no server took for 15 minutes, and builds given a server that no worker started in 5.

	Only within the last 4 hours: the hourly stuck build check fails older ones.
	"""
	now = now_datetime()
	window_start = now - timedelta(hours=4)
	return frappe._dict(
		waiting=frappe.get_all(
			"Deploy Candidate Build",
			{
				"status": "Pending",
				"build_server": ("is", "not set"),
				"pending_start": ("between", [window_start, now - timedelta(minutes=15)]),
			},
			pluck="name",
		),
		# The dispatcher's set_value sets modified, so modified is when the build got its server
		not_started=frappe.get_all(
			"Deploy Candidate Build",
			{
				"status": "Pending",
				"build_server": ("is", "set"),
				"modified": ("between", [window_start, now - timedelta(minutes=5)]),
			},
			pluck="name",
		),
	)


def has_stuck_builds() -> bool:
	stuck = get_stuck_builds()
	return bool(stuck.waiting or stuck.not_started)


def open_incident_for_stuck_builds():
	"""Runs every 5 minutes: open an incident when builds stop moving. It resolves once they move again."""
	if not frappe.db.get_single_value("Press Settings", "use_live_load_build_scheduler"):
		return

	stuck = get_stuck_builds()
	if not (stuck.waiting or stuck.not_started):
		return

	open_incident = frappe.db.exists(
		"Incident",
		{
			"subject": STUCK_BUILDS_SUBJECT,
			"status": ("not in", ["Resolved", "Auto-Resolved", "Press-Resolved"]),
		},
	)
	if open_incident:
		return

	running = frappe.db.count(
		"Deploy Candidate Build",
		{
			"status": ("in", ["Preparing", "Running"]),
			"modified": (">", now_datetime() - timedelta(hours=4)),
		},
	)
	description = [
		f"{len(stuck.waiting)} builds got no build server for 15 minutes or more.",
		f"{len(stuck.not_started)} builds got a build server but did not start for 5 minutes or more.",
		f"{running} builds are running.",
		"",
		"Check that the build servers are up and accept builds, and that the long queue workers run.",
	]
	frappe.get_doc(
		{"doctype": "Incident", "subject": STUCK_BUILDS_SUBJECT, "description": "\n".join(description)}
	).insert(ignore_permissions=True)
