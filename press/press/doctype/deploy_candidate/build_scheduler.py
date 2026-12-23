from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from functools import cache
from statistics import median
from typing import cast

import frappe
from frappe.query_builder.functions import UnixTimestamp
from frappe.utils import now_datetime

from press.agent import Agent
from press.press.doctype.deploy_candidate.build_scheduler_types import (
	ActiveBuild,
	Assignments,
	FreeCapacity,
	Room,
	SchedulerSettings,
	Signals,
	SpeedWeights,
	Thresholds,
	WaitingBuild,
)
from press.press.doctype.deploy_candidate.utils import (
	get_active_build_count_by_build_server,
	get_build_server_with_least_active_builds,
	get_build_servers_in_cleanup,
	is_suspended,
)
from press.press.doctype.server.server_monitoring import (
	_escape_prometheus_regex_literal,
	_get_public_server_pool_prometheus_connection,
	_query_prometheus_vector,
)
from press.utils import servers_using_alternative_port_for_communication


def get_scheduler_settings() -> SchedulerSettings:
	"""Defaults live in press_settings.json and are stored by the set_build_scheduler_defaults patch"""

	settings = frappe.get_doc("Press Settings")
	return SchedulerSettings(
		thresholds={
			"io": settings.build_io_threshold,
			"cpu": settings.build_cpu_threshold,
			"memory": settings.build_memory_threshold,
		},
		ramp_window=settings.build_ramp_window,
		speed_window=settings.build_speed_window,
		ramp_cost=settings.build_ramp_cost,
		affinity_window=settings.build_affinity_window,
	)


# Whole disks only, as in the agent: a partition's busy time is already part of its disk's
WHOLE_DISK = "nvme[0-9]+n[0-9]+|sd[a-z]+|vd[a-z]+|xvd[a-z]+"


def get_prometheus_metrics(servers: list[str]) -> dict[str, Signals] | None:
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
	metrics: dict[str, dict[str, float]] = {}
	for signal, query in queries.items():
		results = _query_prometheus_vector(query, *connection)
		if results is None:
			return None
		for result in results:
			server = server_by_instance[result["metric"]["instance"]]
			metrics.setdefault(server, {})[signal] = float(result["value"][1])

	# A server missing a signal has no recent scrape, so its load is unknown
	return {
		server: cast("Signals", values) for server, values in metrics.items() if len(values) == len(queries)
	}


def accepts(server: str, thresholds: Thresholds) -> bool:
	"""Final yes or no from the agent's live check, for a spike Prometheus has not scraped yet.
	No answer counts as no."""
	try:
		capacity = Agent(server).get_build_capacity(thresholds)
	except Exception:
		frappe.logger("build_scheduler").warning(f"No build capacity from {server}", exc_info=True)
		return False

	return bool(capacity and capacity["accept"])


def get_free_capacity(signals: Signals, thresholds: Thresholds) -> float:
	"""Room left on the busiest signal: 1 is idle, 0 is at its threshold or over it"""
	busiest = max(
		signals["io_busy"] / thresholds["io"],
		signals["cpu"] / thresholds["cpu"],
		signals["memory"] / thresholds["memory"],
	)
	return max(1 - busiest, 0)


def get_speed_weights(servers: list[str], hours: int) -> SpeedWeights:
	"""server -> how fast its builds of the last few hours ran against the slowest server's, by median build time:
	1 for the slowest, 2 for twice as fast. A server with no successful build in that time counts as the slowest."""
	window_start = now_datetime() - timedelta(hours=hours)
	build = frappe.qb.DocType("Deploy Candidate Build")
	rows = (
		frappe.qb.from_(build)
		.select(
			build.build_server,
			(UnixTimestamp(build.build_end) - UnixTimestamp(build.build_start)).as_("duration"),
		)
		.where(
			# Only creation is indexed. Builds older than 4 hours count as stuck, so any build that
			# ends in the window was created at most 4 hours before it.
			(build.creation > window_start - timedelta(hours=4))
			& build.build_server.isin(servers)
			& (build.status == "Success")
			& build.build_start.isnotnull()
			# In our speed calculation timewindow
			& (build.build_end > window_start)
		)
		.run(as_dict=True)
	)
	durations = defaultdict(list)
	for row in rows:
		if row.duration:  # A build that took no time says nothing about speed
			durations[row.build_server].append(float(row.duration))
	# Median, so a few huge builds do not make a server look slow
	duration = {server: median(values) for server, values in durations.items()}
	if not duration:
		# No weights if no duration
		return {server: 1.0 for server in servers}

	slowest = max(duration.values())
	return {server: slowest / duration[server] if server in duration else 1.0 for server in servers}


def get_free_capacities(platform: str, settings: SchedulerSettings) -> FreeCapacity | None:
	"""Build servers with room and how free each is. None when Prometheus cannot answer."""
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
		return {}

	metrics = get_prometheus_metrics(servers)
	if metrics is None:
		return None

	free: FreeCapacity = {}
	for server in servers:
		if server not in metrics:
			continue  # No recent scrape, so its load is unknown

		capacity = get_free_capacity(metrics[server], settings["thresholds"])
		if capacity:  # A full server is left out
			free[server] = capacity

	return free


def get_room(free: FreeCapacity, settings: SchedulerSettings, ramp_start: datetime) -> Room:
	"""server -> room left once its ramping builds show: free capacity less the ramp cost of each.
	Prometheus does not see a ramping build's load yet, so this is the estimate in its place.
	Keeps the order of free, which assign_servers uses to break ties."""
	return {
		server: room - count_ramping_builds(get_active_builds(server), ramp_start) * settings["ramp_cost"]
		for server, room in free.items()
	}


def count_ramping_builds(builds: list[ActiveBuild], ramp_start: datetime) -> int:
	"""A ramping build's load does not show on its server yet"""
	return sum(
		1
		for build in builds
		if build["status"] == "Pending" or (build["build_start"] and build["build_start"] > ramp_start)
	)


def get_active_builds(server: str) -> list[ActiveBuild]:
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


def get_preferred_server(group: str | None, platform: str, hours: int) -> str | None:
	"""The server that ran the group's last build, while its build cache is still there.
	None after a prune, or when the last build is over `hours` old: by then the cache saves little."""
	if not group:
		return None

	last_build = frappe.get_all(
		"Deploy Candidate Build",
		filters={
			"group": group,
			"platform": platform,
			"build_server": ("is", "set"),
			"build_start": (">", now_datetime() - timedelta(hours=hours)),
		},
		fields=["build_server", "build_start"],
		order_by="build_start desc",
		limit=1,
	)
	if not last_build:
		return None

	server, build_start = last_build[0].build_server, last_build[0].build_start
	# A prune clears the cache, so a server pruned since the last build holds nothing for it
	pruned = frappe.db.exists(
		"Press Job",
		{
			"job_type": "Trigger Build Server Cleanup",
			"server": server,
			"creation": (">", build_start),
		},
	)
	return None if pruned else server


def rank_servers_by_build_count(platform: str) -> FreeCapacity:
	"""Fallback when Prometheus is down: fewest active builds first, all counted as equally free"""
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
	return {server: 1.0 for server in sorted(servers, key=lambda server: build_count[server])}


def dispatch_pending_builds():
	"""Runs every 5 seconds: give waiting builds a server, more of them to the roomier and faster servers.
	Does nothing while builds are suspended."""
	if not frappe.db.get_single_value("Press Settings", "use_live_load_build_scheduler") or is_suspended():
		return

	settings = get_scheduler_settings()
	waiting: list[WaitingBuild] = frappe.get_all(
		"Deploy Candidate Build",
		{"status": "Pending", "build_server": ("is", "not set")},
		["name", "platform", "group", "no_cache"],
		order_by="pending_start asc",
	)
	ramp_start = now_datetime() - timedelta(minutes=settings["ramp_window"])
	for platform in {build["platform"] for build in waiting}:
		builds = [build for build in waiting if build["platform"] == platform]
		free = get_free_capacities(platform, settings)
		if free is None:
			# Prometheus is down: rank by build count instead of load
			free = rank_servers_by_build_count(platform)

		# Prometheus says how free each server is; the agent's live check only says yes or no
		free = {
			server: capacity for server, capacity in free.items() if accepts(server, settings["thresholds"])
		}
		if not free:
			continue

		room = get_room(free, settings, ramp_start)
		weights = get_speed_weights(list(free), settings["speed_window"])
		assigned = assign_servers(builds, room, weights, settings["ramp_cost"], settings["affinity_window"])
		# Start them oldest first, whichever server each got
		for build in builds:
			if build["name"] not in assigned:
				continue
			frappe.db.set_value(
				"Deploy Candidate Build", build["name"], "build_server", assigned[build["name"]]
			)
			frappe.enqueue_doc(
				"Deploy Candidate Build",
				build["name"],
				"start_build",
				queue="build",
				enqueue_after_commit=True,
			)


def assign_servers(
	builds: list[WaitingBuild], room: Room, weights: SpeedWeights, ramp_cost: float, affinity_window: int
) -> Assignments:
	"""Build name -> server for waiting builds of one platform, oldest first.
	Builds left once no server has room wait for the next run."""
	room = dict(room)  # Lowered below as builds are handed out
	# Builds get their servers only after the run, so a group's history does not change within it
	preferred_server = cache(get_preferred_server)
	assigned: Assignments = {}
	for build in builds:
		preferred = (
			None
			if build["no_cache"]
			else preferred_server(build["group"], build["platform"], affinity_window)
		)
		server = pick_server(preferred, room, weights)
		if not server:
			break

		assigned[build["name"]] = server
		room[server] -= ramp_cost  # The build ramps too, so it counts against its server's room

	return assigned


def pick_server(preferred: str | None, room: Room, weights: SpeedWeights) -> str | None:
	"""The preferred server while it has room, so the build reuses its cache.
	Otherwise the server with the highest room times speed weight. None when no server has room."""
	with_room = [server for server in room if room[server] > 0]
	if preferred in with_room:
		return preferred

	# max keeps the first of equal scores: fewest active builds first in the fallback
	return max(with_room, key=lambda server: room[server] * weights[server], default=None)


def send_waiting_builds_when_scheduler_is_off():
	"""Runs every 5 seconds: once the scheduler is turned off, builds it left waiting go to the old picker"""
	if frappe.db.get_single_value("Press Settings", "use_live_load_build_scheduler"):
		return

	if is_suspended():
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
			queue="build",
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
	if is_suspended():
		return False  # Builds wait on purpose while suspended

	stuck = get_stuck_builds()
	return bool(stuck.waiting or stuck.not_started)


def open_incident_for_stuck_builds():
	"""Runs every 5 minutes: open an incident when builds stop moving. It resolves once they move again."""
	if not frappe.db.get_single_value("Press Settings", "use_live_load_build_scheduler"):
		return

	if is_suspended():
		return  # Builds wait on purpose while suspended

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
		"Check that the build servers are up and accept builds, and that the build queue workers run.",
	]
	frappe.get_doc(
		{"doctype": "Incident", "subject": STUCK_BUILDS_SUBJECT, "description": "\n".join(description)}
	).insert(ignore_permissions=True)
