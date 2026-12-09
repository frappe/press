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
	get_build_server_with_least_active_builds,
	get_build_servers_in_cleanup,
)
from press.press.doctype.server.server_monitoring import (
	_escape_prometheus_regex_literal,
	_get_public_server_pool_prometheus_connection,
	_query_prometheus_vector,
)

# Press Settings field -> value used when the field is empty
DEFAULTS = {
	"build_io_threshold": 0.80,
	"build_cpu_threshold": 0.85,
	"build_memory_threshold": 0.85,
	"build_max_per_server": 4,
	"build_ramp_window": 2,
}


def get_scheduler_settings() -> frappe._dict:
	value = {
		field: frappe.db.get_single_value("Press Settings", field) or default
		for field, default in DEFAULTS.items()
	}
	return frappe._dict(
		thresholds={
			"io": value["build_io_threshold"],
			"cpu": value["build_cpu_threshold"],
			"memory": value["build_memory_threshold"],
		},
		max_per_server=value["build_max_per_server"],
		ramp_window=value["build_ramp_window"],
	)


# Whole disks only, as in the agent: a partition's busy time is already part of its disk's
WHOLE_DISK = "nvme[0-9]+n[0-9]+|sd[a-z]+|vd[a-z]+|xvd[a-z]+"


def get_prometheus_metrics(servers: list[str]) -> dict[str, dict] | None:
	"""clear -> {io_busy, cpu, memory} over the last 5 minutes. None when Prometheus cannot answer."""
	connection = _get_public_server_pool_prometheus_connection()
	if not connection:
		return None

	instances = "|".join(_escape_prometheus_regex_literal(server) for server in servers)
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
			metrics.setdefault(result["metric"]["instance"], {})[signal] = float(result["value"][1])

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


def accepts(server: str, thresholds: dict) -> bool:
	"""Final live check by the agent, for a spike Prometheus has not scraped yet.
	No answer counts as full."""
	capacity = get_capacity(server, thresholds)
	return bool(capacity and capacity["accept"])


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

		builds = get_active_builds(server)
		if len(builds) >= settings.max_per_server:
			continue  # At its build cap

		if has_ramping_build(builds, ramp_start):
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


def dispatch_pending_builds():
	"""Runs every 5 seconds: give each waiting build a server, oldest first"""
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
			# Prometheus is down. The build count picker does not count Pending builds,
			# so only the oldest build goes out this run, or they would all land on one server.
			servers = [server] if (server := get_build_server_with_least_active_builds(platform)) else []

		# One build per server per run: a server's load only shows a build once it is running
		for server in servers:
			if not builds:
				break
			if not accepts(server, settings.thresholds):
				continue  # Declined or no answer: offer the same build to the next server

			build = builds.pop(0)
			frappe.db.set_value("Deploy Candidate Build", build, "build_server", server)
			frappe.enqueue_doc(
				"Deploy Candidate Build",
				build,
				"start_build",
				queue="long",
				enqueue_after_commit=True,
			)
