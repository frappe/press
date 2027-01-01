from __future__ import annotations

from contextlib import ExitStack
from datetime import timedelta
from unittest.mock import Mock, patch

import frappe
import requests
from frappe.tests.utils import FrappeTestCase
from frappe.utils import now_datetime

from press.agent import Agent
from press.patches.v0_8_0 import set_build_scheduler_defaults
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.deploy_candidate.build_scheduler import (
	accepts,
	assign_servers,
	dispatch_pending_builds,
	get_free_capacities,
	get_free_capacity,
	get_preferred_server,
	get_prometheus_metrics,
	get_room,
	get_scheduler_settings,
	get_speed_weights,
	send_waiting_builds_when_scheduler_is_off,
)
from press.press.doctype.deploy_candidate.test_build_server_selection import open_cleanup_job
from press.press.doctype.deploy_candidate.test_deploy_candidate import create_test_deploy_candidate
from press.press.doctype.deploy_candidate_build.deploy_candidate_build import (
	DeployCandidateBuild,
	can_retry_build,
)
from press.press.doctype.release_group.test_release_group import create_test_release_group
from press.press.doctype.server.test_server import create_test_server
from press.press.doctype.team.test_team import create_test_press_admin_team

MODULE = "press.press.doctype.deploy_candidate.build_scheduler"
THRESHOLDS = {"io": 0.80, "cpu": 0.85, "memory": 0.85}


def capacity(io_busy=0.1, cpu=0.1, memory=0.1, accept=True):
	return {"io_busy": io_busy, "cpu": cpu, "memory": memory, "accept": accept}


def insert_build(status="Pending", build_server=None, platform="x86_64", started_minutes_ago=None, **fields):
	"""Insert without hooks, so nothing tries to start a build"""
	build = frappe.get_doc(
		{
			"doctype": "Deploy Candidate Build",
			"status": status,
			"build_server": build_server,
			"platform": platform,
			"build_start": now_datetime() - timedelta(minutes=started_minutes_ago)
			if started_minutes_ago is not None
			else None,
			**fields,
		}
	)
	build.name = frappe.generate_hash(length=10)
	build.db_insert()
	return build.name


class BuildServersTestCase(FrappeTestCase):
	def setUp(self):
		frappe.db.set_value("Server", {"use_for_build": 1}, "use_for_build", 0)
		self.a = create_test_server(platform="x86_64", use_for_build=True).name
		self.b = create_test_server(platform="x86_64", use_for_build=True).name
		self.c = create_test_server(platform="x86_64", use_for_build=True).name
		set_build_scheduler_defaults.execute()
		self.settings = get_scheduler_settings()

	def tearDown(self):
		frappe.db.rollback()

	def with_load(self, prometheus: dict | None, agent: dict | None = None):
		"""prometheus: server -> metrics, or None when Prometheus cannot answer.
		agent: server -> the agent's final check, missing = no answer. Left out, every agent accepts.
		"""
		stack = ExitStack()
		stack.enter_context(patch(f"{MODULE}.get_prometheus_metrics", return_value=prometheus))
		stack.enter_context(
			patch.object(
				Agent,
				"get_build_capacity",
				autospec=True,
				side_effect=lambda self, thresholds: capacity() if agent is None else agent.get(self.server),
			)
		)
		return stack


SETTINGS_FIELDS = (
	"build_io_threshold",
	"build_cpu_threshold",
	"build_memory_threshold",
	"build_ramp_window",
	"build_speed_window",
	"build_ramp_cost",
	"build_affinity_window",
)


class TestSchedulerSettings(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_patch_stores_defaults_in_empty_fields(self):
		for field in SETTINGS_FIELDS:
			frappe.db.set_single_value("Press Settings", field, 0)

		set_build_scheduler_defaults.execute()
		settings = get_scheduler_settings()

		self.assertEqual(settings["thresholds"], {"io": 0.80, "cpu": 0.85, "memory": 0.85})
		self.assertEqual(settings["ramp_window"], 2)
		self.assertEqual(settings["speed_window"], 24)
		self.assertEqual(settings["ramp_cost"], 0.15)
		self.assertEqual(settings["affinity_window"], 6)

	def test_cleared_threshold_is_rejected_when_the_scheduler_is_on(self):
		set_build_scheduler_defaults.execute()
		settings = frappe.get_doc("Press Settings")
		settings.use_live_load_build_scheduler = 1
		settings.build_io_threshold = 0
		self.assertRaises(frappe.ValidationError, settings.validate_build_scheduler_settings)

	def test_ramp_cost_of_0_is_rejected_when_the_scheduler_is_on(self):
		# At 0 one run would send every waiting build to the top server
		set_build_scheduler_defaults.execute()
		settings = frappe.get_doc("Press Settings")
		settings.use_live_load_build_scheduler = 1
		settings.build_ramp_cost = 0
		self.assertRaises(frappe.ValidationError, settings.validate_build_scheduler_settings)

	def test_patch_keeps_values_already_set(self):
		set_build_scheduler_defaults.execute()
		frappe.db.set_single_value("Press Settings", "build_io_threshold", 0.6)
		frappe.db.set_single_value("Press Settings", "build_ramp_window", 5)

		set_build_scheduler_defaults.execute()
		settings = get_scheduler_settings()

		self.assertEqual(settings["thresholds"]["io"], 0.6)
		self.assertEqual(settings["ramp_window"], 5)


class TestStuckBuildRetry(FrappeTestCase):
	def test_build_that_never_started_is_not_retried(self):
		self.assertFalse(can_retry_build("build", "group", None))


class TestCapacity(FrappeTestCase):
	def test_free_capacity_is_the_room_left_on_the_busiest_signal(self):
		# cpu 0.51 / 0.85 = 0.60 beats io 0.40 / 0.80 = 0.50 and memory 0.34 / 0.85 = 0.40
		self.assertAlmostEqual(
			get_free_capacity(capacity(io_busy=0.40, cpu=0.51, memory=0.34), THRESHOLDS), 0.40
		)
		self.assertEqual(get_free_capacity(capacity(io_busy=0.95), THRESHOLDS), 0)

	def test_accepts_sends_thresholds_to_the_agent(self):
		with patch.object(Agent, "get_build_capacity", return_value=capacity()) as call:
			self.assertTrue(accepts("f1-build.frappe.cloud", THRESHOLDS))
		call.assert_called_once_with(THRESHOLDS)

	def test_accepts_is_false_when_the_agent_declines(self):
		with patch.object(Agent, "get_build_capacity", return_value=capacity(accept=False)):
			self.assertFalse(accepts("f1-build.frappe.cloud", THRESHOLDS))

	def test_accepts_is_false_when_the_agent_has_no_endpoint(self):
		with patch.object(Agent, "get_build_capacity", side_effect=requests.HTTPError("404")):
			self.assertFalse(accepts("f1-build.frappe.cloud", THRESHOLDS))

	def test_accepts_is_false_when_the_agent_times_out(self):
		with patch.object(Agent, "get_build_capacity", side_effect=requests.Timeout()):
			self.assertFalse(accepts("f1-build.frappe.cloud", THRESHOLDS))


def prometheus_result(*values: tuple[str, float]) -> list[dict]:
	return [{"metric": {"instance": server}, "value": [0, str(value)]} for server, value in values]


class TestLiveMetrics(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def live_metrics(
		self, io, cpu, memory, connection=("https://monitor/prometheus/api/v1/query", ("frappe", "pw"))
	):
		def query(promql, url, auth):
			if "node_disk_io_time" in promql:
				return io
			return cpu if "node_cpu" in promql else memory

		with (
			patch(f"{MODULE}._get_public_server_pool_prometheus_connection", return_value=connection),
			patch(f"{MODULE}._query_prometheus_vector", side_effect=query),
		):
			return get_prometheus_metrics(["f1.frappe.cloud", "f2.frappe.cloud"])

	def test_metrics_by_server(self):
		metrics = self.live_metrics(
			io=prometheus_result(("f1.frappe.cloud", 0.4), ("f2.frappe.cloud", 0.9)),
			cpu=prometheus_result(("f1.frappe.cloud", 0.5), ("f2.frappe.cloud", 0.2)),
			memory=prometheus_result(("f1.frappe.cloud", 0.6), ("f2.frappe.cloud", 0.3)),
		)
		self.assertEqual(
			metrics,
			{
				"f1.frappe.cloud": {"io_busy": 0.4, "cpu": 0.5, "memory": 0.6},
				"f2.frappe.cloud": {"io_busy": 0.9, "cpu": 0.2, "memory": 0.3},
			},
		)

	def test_server_on_the_alternative_port_is_matched_by_its_scrape_address(self):
		frappe.db.set_single_value(
			"Press Settings", "servers_using_alternative_http_port_for_communication", "f2.frappe.cloud"
		)
		metrics = self.live_metrics(
			io=prometheus_result(("f1.frappe.cloud", 0.4), ("f2.frappe.cloud:8443", 0.9)),
			cpu=prometheus_result(("f1.frappe.cloud", 0.5), ("f2.frappe.cloud:8443", 0.2)),
			memory=prometheus_result(("f1.frappe.cloud", 0.6), ("f2.frappe.cloud:8443", 0.3)),
		)
		self.assertEqual(metrics["f2.frappe.cloud"], {"io_busy": 0.9, "cpu": 0.2, "memory": 0.3})

	def test_server_missing_a_signal_is_left_out(self):
		metrics = self.live_metrics(
			io=prometheus_result(("f1.frappe.cloud", 0.4), ("f2.frappe.cloud", 0.9)),
			cpu=prometheus_result(("f1.frappe.cloud", 0.5)),
			memory=prometheus_result(("f1.frappe.cloud", 0.6), ("f2.frappe.cloud", 0.3)),
		)
		self.assertEqual(list(metrics), ["f1.frappe.cloud"])

	def test_none_when_a_query_fails(self):
		self.assertIsNone(self.live_metrics(io=prometheus_result(), cpu=None, memory=prometheus_result()))

	def test_none_without_a_monitor_server(self):
		self.assertIsNone(self.live_metrics(None, None, None, connection=None))


class TestFreeCapacities(BuildServersTestCase):
	def free(self, prometheus):
		with self.with_load(prometheus):
			return get_free_capacities("x86_64", self.settings)

	def test_each_server_gets_the_room_left_on_its_busiest_signal(self):
		free = self.free(
			{self.a: capacity(cpu=0.51), self.b: capacity(io_busy=0.76), self.c: capacity(io_busy=0.44)}
		)
		self.assertEqual(
			{server: round(room, 2) for server, room in free.items()},
			{self.a: 0.4, self.b: 0.05, self.c: 0.45},
		)

	def test_full_server_is_left_out(self):
		self.assertEqual(set(self.free({self.a: capacity(io_busy=0.80), self.b: capacity()})), {self.b})

	def test_server_missing_from_prometheus_is_left_out(self):
		self.assertEqual(set(self.free({self.b: capacity()})), {self.b})

	def test_none_when_prometheus_cannot_answer(self):
		self.assertIsNone(self.free(None))

	def test_server_in_cleanup_is_left_out(self):
		open_cleanup_job(self.a)
		self.assertEqual(set(self.free({self.a: capacity(), self.b: capacity(cpu=0.5)})), {self.b})


class TestRoom(BuildServersTestCase):
	def room(self, free):
		return get_room(free, self.settings, now_datetime() - timedelta(minutes=self.settings["ramp_window"]))

	def test_server_without_ramping_builds_keeps_its_free_capacity(self):
		self.assertEqual(self.room({self.a: 0.6}), {self.a: 0.6})

	def test_each_ramping_build_takes_the_ramp_cost_off_the_room(self):
		insert_build("Preparing", self.a, started_minutes_ago=1)
		insert_build("Running", self.a, started_minutes_ago=1)
		self.assertAlmostEqual(self.room({self.a: 1.0})[self.a], 0.7)

	def test_build_given_a_server_that_has_not_started_counts_as_ramping(self):
		insert_build("Pending", self.a)
		self.assertAlmostEqual(self.room({self.a: 1.0})[self.a], 0.85)

	def test_build_older_than_the_ramp_window_is_not_ramping(self):
		insert_build("Running", self.a, started_minutes_ago=3)
		self.assertEqual(self.room({self.a: 1.0}), {self.a: 1.0})

	def test_ramp_cost_comes_from_settings(self):
		insert_build("Pending", self.a)
		self.settings["ramp_cost"] = 0.4
		self.assertAlmostEqual(self.room({self.a: 1.0})[self.a], 0.6)


def insert_finished_build(
	server: str, seconds: int, hours_ago: float = 1, status: str = "Success", created_hours_ago=None
):
	end = now_datetime() - timedelta(hours=hours_ago)
	start = end - timedelta(seconds=seconds)
	created = now_datetime() - timedelta(hours=created_hours_ago) if created_hours_ago else start
	return insert_build(status, server, build_start=start, build_end=end, creation=created)


class TestSpeedWeights(BuildServersTestCase):
	def weights(self, hours=24):
		return get_speed_weights([self.a, self.b, self.c], hours)

	def test_slowest_server_weighs_1_and_faster_ones_more(self):
		insert_finished_build(self.a, 600)
		insert_finished_build(self.b, 300)
		insert_finished_build(self.c, 400)
		self.assertEqual(self.weights(), {self.a: 1.0, self.b: 2.0, self.c: 1.5})

	def test_weight_follows_the_median_of_recent_builds(self):
		# One huge build does not drag the server down: the average here would be 500
		insert_finished_build(self.a, 600)
		insert_finished_build(self.b, 200)
		insert_finished_build(self.b, 300)
		insert_finished_build(self.b, 1000)
		self.assertEqual(self.weights()[self.b], 2.0)

	def test_builds_that_took_no_time_do_not_count(self):
		insert_finished_build(self.a, 600)
		insert_finished_build(self.b, 0)
		self.assertEqual(self.weights()[self.b], 1.0)

	def test_server_without_recent_builds_weighs_1(self):
		insert_finished_build(self.a, 600)
		insert_finished_build(self.b, 300)
		self.assertEqual(self.weights()[self.c], 1.0)

	def test_all_weigh_1_without_any_recent_builds(self):
		self.assertEqual(self.weights(), {self.a: 1.0, self.b: 1.0, self.c: 1.0})

	def test_failed_builds_do_not_count(self):
		insert_finished_build(self.a, 600)
		insert_finished_build(self.b, 300)
		insert_finished_build(self.b, 60, status="Failure")
		self.assertEqual(self.weights()[self.b], 2.0)

	def test_builds_older_than_the_window_do_not_count(self):
		insert_finished_build(self.a, 600)
		insert_finished_build(self.b, 300)
		insert_finished_build(self.b, 60, hours_ago=5)
		self.assertEqual(self.weights(hours=4)[self.b], 2.0)

	def test_builds_created_over_4_hours_before_the_window_do_not_count(self):
		# Any build that ends in the window was created at most 4 hours before it, so older ones need no look
		insert_finished_build(self.a, 600)
		insert_finished_build(self.b, 300)
		insert_finished_build(self.b, 60, created_hours_ago=9)
		self.assertEqual(self.weights(hours=4)[self.b], 2.0)

	def test_build_created_within_4_hours_before_the_window_counts(self):
		insert_finished_build(self.a, 600)
		insert_finished_build(self.b, 300, created_hours_ago=7)
		self.assertEqual(self.weights(hours=4)[self.b], 2.0)

	def test_window_of_0_weighs_all_servers_the_same(self):
		insert_finished_build(self.a, 600)
		insert_finished_build(self.b, 300)
		self.assertEqual(self.weights(hours=0), {self.a: 1.0, self.b: 1.0, self.c: 1.0})

	def test_builds_on_other_servers_do_not_count(self):
		other = create_test_server(platform="x86_64", use_for_build=True).name
		insert_finished_build(self.a, 600)
		insert_finished_build(self.b, 300)
		insert_finished_build(other, 6000)
		self.assertEqual(self.weights()[self.a], 1.0)


def set_cleanup_job_creation(server: str, creation):
	frappe.db.set_value(
		"Press Job",
		{"server": server, "job_type": "Trigger Build Server Cleanup"},
		"creation",
		creation,
		update_modified=False,
	)


class TestPreferredServer(BuildServersTestCase):
	def test_last_server_of_the_group_is_preferred(self):
		insert_build("Success", self.a, group="group-1", started_minutes_ago=60)
		insert_build("Success", self.b, group="group-1", started_minutes_ago=30)
		self.assertEqual(get_preferred_server("group-1", "x86_64", 6), self.b)

	def test_other_platform_and_other_group_are_ignored(self):
		insert_build("Success", self.a, platform="arm64", group="group-1", started_minutes_ago=10)
		insert_build("Success", self.b, group="group-2", started_minutes_ago=10)
		self.assertIsNone(get_preferred_server("group-1", "x86_64", 6))

	def test_failed_build_still_counts(self):
		insert_build("Failure", self.a, group="group-1", started_minutes_ago=10)
		self.assertEqual(get_preferred_server("group-1", "x86_64", 6), self.a)

	def test_build_that_never_started_is_not_the_last_build(self):
		insert_build("Success", self.a, group="group-1", started_minutes_ago=60)
		insert_build("Pending", self.b, group="group-1")
		self.assertEqual(get_preferred_server("group-1", "x86_64", 6), self.a)

	def test_prune_since_the_last_build_voids_the_preference(self):
		insert_build("Success", self.a, group="group-1", started_minutes_ago=60)
		open_cleanup_job(self.a, "Success")
		set_cleanup_job_creation(self.a, now_datetime() - timedelta(minutes=10))
		self.assertIsNone(get_preferred_server("group-1", "x86_64", 6))

	def test_running_prune_voids_the_preference(self):
		insert_build("Success", self.a, group="group-1", started_minutes_ago=60)
		open_cleanup_job(self.a, "Running")
		set_cleanup_job_creation(self.a, now_datetime() - timedelta(minutes=10))
		self.assertIsNone(get_preferred_server("group-1", "x86_64", 6))

	def test_prune_before_the_last_build_keeps_the_preference(self):
		open_cleanup_job(self.a, "Success")
		set_cleanup_job_creation(self.a, now_datetime() - timedelta(hours=2))
		insert_build("Success", self.a, group="group-1", started_minutes_ago=60)
		self.assertEqual(get_preferred_server("group-1", "x86_64", 6), self.a)

	def test_prune_on_another_server_does_not_matter(self):
		insert_build("Success", self.a, group="group-1", started_minutes_ago=60)
		open_cleanup_job(self.b, "Success")
		set_cleanup_job_creation(self.b, now_datetime() - timedelta(minutes=10))
		self.assertEqual(get_preferred_server("group-1", "x86_64", 6), self.a)

	def test_last_build_older_than_the_window_has_no_preference(self):
		# Past about 6 hours a warm cache saves little, so the build goes where it runs best
		insert_build("Success", self.a, group="group-1", started_minutes_ago=7 * 60)
		self.assertIsNone(get_preferred_server("group-1", "x86_64", 6))

	def test_window_of_0_turns_affinity_off(self):
		insert_build("Success", self.a, group="group-1", started_minutes_ago=10)
		self.assertIsNone(get_preferred_server("group-1", "x86_64", 0))

	def test_no_group_has_no_preference(self):
		insert_build("Success", self.a, started_minutes_ago=10)
		self.assertIsNone(get_preferred_server(None, "x86_64", 6))


@patch("frappe.db.commit", new=Mock())
@patch.object(AgentJob, "enqueue_http_request", new=Mock())
@patch.object(DeployCandidateBuild, "build")
class TestPreBuild(BuildServersTestCase):
	def setUp(self):
		super().setUp()
		team = create_test_press_admin_team()
		self.group = create_test_release_group([create_test_app()], team.user, servers=[self.a])
		self.candidate = create_test_deploy_candidate(self.group)
		frappe.db.set_single_value("Press Settings", "use_live_load_build_scheduler", 1)

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def pre_build(self, **fields) -> DeployCandidateBuild:
		build = frappe.get_doc(
			{
				"doctype": "Deploy Candidate Build",
				"deploy_candidate": self.candidate.name,
				"group": self.group.name,
				"status": "Draft",
				**fields,
			}
		).insert()  # run_build defaults on, so after_insert runs pre_build
		return build.reload()

	def test_build_waits_in_pending_without_a_server(self, build):
		doc = self.pre_build()
		self.assertEqual((doc.status, doc.build_server), ("Pending", None))
		self.assertEqual(doc.platform, "x86_64")
		self.assertIsNotNone(doc.pending_start)
		build.assert_not_called()

	def test_pinned_group_starts_immediately(self, build):
		self.group.db_set("build_server", self.b)
		self.assertEqual(self.pre_build().build_server, self.b)
		build.assert_called_once()

	def test_build_with_server_set_starts_immediately(self, build):
		self.assertEqual(self.pre_build(build_server=self.c).build_server, self.c)
		build.assert_called_once()

	def test_start_build_skips_a_build_stopped_while_it_waited(self, build):
		doc = self.pre_build()
		doc.db_set("status", "Failure")
		doc.start_build()
		build.assert_not_called()

	def test_build_starts_immediately_when_the_scheduler_is_off(self, build):
		frappe.db.set_single_value("Press Settings", "use_live_load_build_scheduler", 0)
		self.assertIsNotNone(self.pre_build().build_server)
		build.assert_called_once()


class TestAssignServers(BuildServersTestCase):
	def assign(self, builds, room, weights=None):
		waiting = frappe.get_all(
			"Deploy Candidate Build",
			{"name": ("in", builds)},
			["name", "platform", "group", "no_cache"],
			order_by="pending_start asc",
		)
		weights = weights or {server: 1.0 for server in room}
		return assign_servers(waiting, room, weights, ramp_cost=0.15, affinity_window=6)

	def waiting(self, count):
		return [
			insert_build(pending_start=now_datetime() - timedelta(minutes=count - i)) for i in range(count)
		]

	def test_each_build_handed_out_lowers_its_server_room(self):
		builds = self.waiting(3)
		assigned = self.assign(builds, {self.a: 1.0, self.b: 0.9})
		# a 1.0 -> 0.85, then b 0.9 -> 0.75, then a 0.85
		self.assertEqual([assigned[build] for build in builds], [self.a, self.b, self.a])

	def test_score_is_room_times_speed_weight(self):
		(build,) = self.waiting(1)
		assigned = self.assign([build], {self.a: 0.5, self.b: 0.3}, weights={self.a: 1.0, self.b: 2.0})
		self.assertEqual(assigned[build], self.b)

	def test_ties_go_to_the_server_that_comes_first(self):
		(build,) = self.waiting(1)
		self.assertEqual(self.assign([build], {self.b: 1.0, self.a: 1.0})[build], self.b)

	def test_server_without_room_gets_no_builds(self):
		builds = self.waiting(2)
		self.assertEqual(self.assign(builds, {self.a: 0.0, self.b: -0.1}), {})

	def test_builds_wait_once_room_runs_out(self):
		builds = self.waiting(3)
		assigned = self.assign(builds, {self.a: 0.25})
		# 0.25 -> 0.10 -> -0.05: the third build waits for the next run
		self.assertEqual(assigned, {builds[0]: self.a, builds[1]: self.a})

	def test_affinity_follows_the_preferred_server_while_it_has_room(self):
		insert_build("Success", self.b, group="group-1", started_minutes_ago=60)
		build = insert_build(group="group-1")
		self.assertEqual(self.assign([build], {self.a: 1.0, self.b: 0.2})[build], self.b)

	def test_affinity_skips_the_preferred_server_without_room(self):
		insert_build("Success", self.b, group="group-1", started_minutes_ago=60)
		build = insert_build(group="group-1")
		self.assertEqual(self.assign([build], {self.a: 1.0, self.b: 0.0})[build], self.a)

	def test_history_is_read_once_per_group_and_platform(self):
		insert_build("Success", self.a, group="group-1", started_minutes_ago=60)
		builds = [
			insert_build(group="group-1", pending_start=now_datetime() - timedelta(minutes=i))
			for i in range(3)
		]
		with patch(f"{MODULE}.get_preferred_server", wraps=get_preferred_server) as lookup:
			self.assign(builds, {self.a: 1.0, self.b: 1.0})
		self.assertEqual(lookup.call_count, 1)


@patch("press.press.doctype.deploy_candidate.build_scheduler.frappe.enqueue_doc")
class TestDispatchPendingBuilds(BuildServersTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.set_single_value("Press Settings", "use_live_load_build_scheduler", 1)

	def dispatch(self, prometheus, agent=None):
		with self.with_load(prometheus, agent):
			dispatch_pending_builds()

	def server_of(self, build):
		return frappe.db.get_value("Deploy Candidate Build", build, "build_server")

	def started(self, enqueue_doc):
		return [call.args[1] for call in enqueue_doc.call_args_list]

	def test_oldest_build_goes_to_the_least_loaded_server(self, enqueue_doc):
		older = insert_build(pending_start=now_datetime() - timedelta(minutes=2))
		newer = insert_build(pending_start=now_datetime())
		self.dispatch({self.a: capacity(cpu=0.5), self.b: capacity()})
		# b is about twice as free as a by Prometheus, so it takes both
		self.assertEqual((self.server_of(older), self.server_of(newer)), (self.b, self.b))
		self.assertEqual(self.started(enqueue_doc), [older, newer])

	def test_every_waiting_build_goes_out_in_one_run(self, enqueue_doc):
		first = insert_build(pending_start=now_datetime() - timedelta(minutes=1))
		second = insert_build(pending_start=now_datetime())
		self.dispatch({self.a: capacity()})
		self.assertEqual((self.server_of(first), self.server_of(second)), (self.a, self.a))
		self.assertEqual(self.started(enqueue_doc), [first, second])

	def test_freer_server_gets_more_builds(self, enqueue_doc):
		builds = [insert_build(pending_start=now_datetime() - timedelta(minutes=6 - i)) for i in range(6)]
		roomy = capacity(io_busy=0.08, cpu=0.085, memory=0.085)  # load 0.1, 0.9 free
		busy = capacity(io_busy=0.64, cpu=0.68, memory=0.68)  # load 0.8, 0.2 free
		self.dispatch({self.a: roomy, self.b: busy})
		# a's room drops by 0.15 a build: 0.9, 0.75, 0.6, 0.45, 0.3, then 0.15 is below b's 0.2
		self.assertEqual([self.server_of(build) for build in builds], [self.a] * 5 + [self.b])

	def test_builds_wait_when_room_runs_out(self, enqueue_doc):
		builds = [insert_build(pending_start=now_datetime() - timedelta(minutes=8 - i)) for i in range(8)]
		self.dispatch({self.a: capacity()})
		# 0.875 free takes six builds at 0.15 each; the last two wait for the next run
		self.assertEqual([self.server_of(build) for build in builds], [self.a] * 6 + [None] * 2)
		self.assertEqual(self.started(enqueue_doc), builds[:6])

	def test_ramping_server_with_more_room_takes_the_build(self, enqueue_doc):
		insert_build("Preparing", self.a, started_minutes_ago=1)
		build = insert_build()
		# a: 0.875 free less 0.15 for its ramping build; b: about 0.41 free
		self.dispatch({self.a: capacity(), self.b: capacity(cpu=0.5)})
		self.assertEqual(self.server_of(build), self.a)

	def test_ramping_server_with_less_room_does_not_take_the_build(self, enqueue_doc):
		insert_build("Preparing", self.a, started_minutes_ago=1)
		insert_build("Pending", self.a)
		build = insert_build()
		# a: 0.875 free less 0.3 for two ramping builds; b: 0.75 free
		self.dispatch({self.a: capacity(), self.b: capacity(io_busy=0.2)})
		self.assertEqual(self.server_of(build), self.b)

	def test_faster_server_takes_the_build_at_equal_load(self, enqueue_doc):
		insert_finished_build(self.a, 600)
		insert_finished_build(self.b, 300)
		build = insert_build()
		self.dispatch({self.a: capacity(), self.b: capacity()})
		self.assertEqual(self.server_of(build), self.b)

	def test_speed_can_outweigh_load(self, enqueue_doc):
		# a is 0.5 free, b 0.3 free but twice as fast
		insert_finished_build(self.a, 600)
		insert_finished_build(self.b, 300)
		build = insert_build()
		self.dispatch({self.a: capacity(cpu=0.425), self.b: capacity(cpu=0.595)})
		self.assertEqual(self.server_of(build), self.b)

	def test_speed_window_comes_from_settings(self, enqueue_doc):
		insert_finished_build(self.a, 600, hours_ago=2)
		insert_finished_build(self.b, 300, hours_ago=2)
		frappe.db.set_single_value("Press Settings", "build_speed_window", 1)
		build = insert_build()
		self.dispatch({self.a: capacity(), self.b: capacity(cpu=0.3)})
		self.assertEqual(self.server_of(build), self.a)

	def past_build(self, server, group="group-1"):
		return insert_build("Success", server, group=group, started_minutes_ago=60)

	def test_build_goes_to_its_last_server_even_when_another_is_freer(self, enqueue_doc):
		self.past_build(self.a)
		build = insert_build(group="group-1")
		self.dispatch({self.a: capacity(cpu=0.5), self.b: capacity()})
		self.assertEqual(self.server_of(build), self.a)

	def test_affinity_skips_a_server_over_its_io_threshold(self, enqueue_doc):
		self.past_build(self.a)
		build = insert_build(group="group-1")
		self.dispatch({self.a: capacity(io_busy=0.9), self.b: capacity()})
		self.assertEqual(self.server_of(build), self.b)

	def test_affinity_skips_a_server_whose_agent_declines(self, enqueue_doc):
		self.past_build(self.a)
		build = insert_build(group="group-1")
		self.dispatch(
			{self.a: capacity(), self.b: capacity()},
			agent={self.a: capacity(accept=False), self.b: capacity()},
		)
		self.assertEqual(self.server_of(build), self.b)

	def test_affinity_follows_a_ramping_server_with_room(self, enqueue_doc):
		self.past_build(self.a)
		insert_build("Preparing", self.a, started_minutes_ago=1)
		build = insert_build(group="group-1")
		self.dispatch({self.a: capacity(), self.b: capacity()})
		self.assertEqual(self.server_of(build), self.a)

	def test_affinity_skips_a_server_whose_ramping_builds_use_up_its_room(self, enqueue_doc):
		# a: 0.25 free, less 0.3 for two ramping builds
		self.past_build(self.a)
		insert_build("Preparing", self.a, started_minutes_ago=1)
		insert_build("Pending", self.a)
		build = insert_build(group="group-1")
		self.dispatch({self.a: capacity(cpu=0.6375), self.b: capacity()})
		self.assertEqual(self.server_of(build), self.b)

	def test_prune_since_the_last_build_sends_the_build_elsewhere_by_load(self, enqueue_doc):
		self.past_build(self.a)
		open_cleanup_job(self.a, "Success")
		build = insert_build(group="group-1")
		self.dispatch({self.a: capacity(cpu=0.5), self.b: capacity()})
		self.assertEqual(self.server_of(build), self.b)

	def test_affinity_window_comes_from_settings(self, enqueue_doc):
		insert_build("Success", self.a, group="group-1", started_minutes_ago=90)
		frappe.db.set_single_value("Press Settings", "build_affinity_window", 1)
		build = insert_build(group="group-1")
		self.dispatch({self.a: capacity(cpu=0.5), self.b: capacity()})
		self.assertEqual(self.server_of(build), self.b)

	def test_no_cache_build_ignores_its_last_server(self, enqueue_doc):
		self.past_build(self.a)
		build = insert_build(group="group-1", no_cache=1)
		self.dispatch({self.a: capacity(cpu=0.5), self.b: capacity()})
		self.assertEqual(self.server_of(build), self.b)

	def test_affinity_builds_use_up_the_server_room(self, enqueue_doc):
		builds = []
		for i in range(4):
			self.past_build(self.a, group=f"group-{i}")
			builds.append(
				insert_build(group=f"group-{i}", pending_start=now_datetime() - timedelta(minutes=4 - i))
			)
		# a: 0.25 free -> 0.10 -> -0.05, so it takes two of the builds that prefer it and b the rest
		self.dispatch({self.a: capacity(cpu=0.6375), self.b: capacity()})
		self.assertEqual([self.server_of(build) for build in builds], [self.a, self.a, self.b, self.b])

	def test_builds_start_oldest_first_with_affinity(self, enqueue_doc):
		self.past_build(self.b)
		older = insert_build(pending_start=now_datetime() - timedelta(minutes=2))
		newer = insert_build(group="group-1", pending_start=now_datetime())
		self.dispatch({self.a: capacity(), self.b: capacity(cpu=0.5)})
		self.assertEqual((self.server_of(older), self.server_of(newer)), (self.a, self.b))
		self.assertEqual(self.started(enqueue_doc), [older, newer])

	def test_builds_wait_when_every_server_is_full(self, enqueue_doc):
		build = insert_build()
		self.dispatch({self.a: capacity(io_busy=0.9)})
		self.assertIsNone(self.server_of(build))
		enqueue_doc.assert_not_called()

	def test_build_only_goes_to_a_server_of_its_platform(self, enqueue_doc):
		build = insert_build(platform="arm64")
		self.dispatch({self.a: capacity()})
		self.assertIsNone(self.server_of(build))

	def test_server_that_declines_the_final_check_is_skipped(self, enqueue_doc):
		build = insert_build()
		declined = capacity(io_busy=0.95, accept=False)
		self.dispatch(
			{self.a: capacity(), self.b: capacity(cpu=0.5)}, agent={self.a: declined, self.b: capacity()}
		)
		self.assertEqual(self.server_of(build), self.b)

	def test_server_whose_agent_does_not_answer_is_skipped(self, enqueue_doc):
		build = insert_build()
		self.dispatch({self.a: capacity(), self.b: capacity(cpu=0.5)}, agent={self.b: capacity()})
		self.assertEqual(self.server_of(build), self.b)

	def test_build_waits_when_every_agent_declines(self, enqueue_doc):
		build = insert_build()
		self.dispatch({self.a: capacity()}, agent={self.a: capacity(accept=False)})
		self.assertIsNone(self.server_of(build))
		enqueue_doc.assert_not_called()

	def busy(self, server, running_builds):
		for _ in range(running_builds):
			insert_build(status="Running", build_server=server)

	def test_falls_back_to_the_server_with_fewest_builds_when_prometheus_cannot_answer(self, enqueue_doc):
		self.busy(self.a, 2)
		self.busy(self.b, 1)
		older = insert_build(pending_start=now_datetime() - timedelta(minutes=1))
		newer = insert_build(pending_start=now_datetime())
		self.dispatch(None)
		self.assertEqual((self.server_of(older), self.server_of(newer)), (self.c, self.b))

	def test_fallback_counts_a_build_given_a_server_but_not_started(self, enqueue_doc):
		self.busy(self.a, 1)
		insert_build(status="Pending", build_server=self.b)
		insert_build(status="Pending", build_server=self.b)
		build = insert_build()
		self.dispatch(None, agent={self.a: capacity(), self.b: capacity()})
		self.assertEqual(self.server_of(build), self.a)

	def test_fallback_charges_ramping_builds_too(self, enqueue_doc):
		insert_build("Running", self.a, started_minutes_ago=1)
		self.busy(self.b, 2)
		self.busy(self.c, 3)
		build = insert_build()
		self.dispatch(None)
		# a has the fewest builds, but its ramping build leaves it 0.85 against 1.0 on b and c
		self.assertEqual(self.server_of(build), self.b)

	def test_fallback_offers_the_build_to_the_next_server_when_one_declines(self, enqueue_doc):
		self.busy(self.a, 2)
		self.busy(self.b, 1)
		build = insert_build()
		self.dispatch(None, agent={self.a: capacity(), self.b: capacity()})
		self.assertEqual(self.server_of(build), self.b)

	def test_waiting_builds_go_to_the_old_picker_once_the_scheduler_is_off(self, enqueue_doc):
		frappe.db.set_single_value("Press Settings", "use_live_load_build_scheduler", 0)
		self.busy(self.a, 2)
		self.busy(self.b, 2)
		older = insert_build(pending_start=now_datetime() - timedelta(minutes=1))
		newer = insert_build(pending_start=now_datetime())

		send_waiting_builds_when_scheduler_is_off()

		self.assertEqual(self.server_of(older), self.c)
		self.assertIsNotNone(self.server_of(newer))
		self.assertEqual(self.started(enqueue_doc), [older, newer])

	def test_old_picker_leaves_leftover_and_no_build_builds_alone(self, enqueue_doc):
		frappe.db.set_single_value("Press Settings", "use_live_load_build_scheduler", 0)
		leftover = insert_build()
		frappe.db.set_value(
			"Deploy Candidate Build",
			leftover,
			"modified",
			now_datetime() - timedelta(hours=5),
			update_modified=False,
		)
		no_build = insert_build(no_build=1)

		send_waiting_builds_when_scheduler_is_off()

		self.assertEqual((self.server_of(leftover), self.server_of(no_build)), (None, None))

	def test_old_picker_does_nothing_while_the_scheduler_is_on(self, enqueue_doc):
		build = insert_build()
		send_waiting_builds_when_scheduler_is_off()
		self.assertIsNone(self.server_of(build))

	def test_does_nothing_when_the_scheduler_is_off(self, enqueue_doc):
		frappe.db.set_single_value("Press Settings", "use_live_load_build_scheduler", 0)
		build = insert_build()
		self.dispatch({self.a: capacity()})
		self.assertIsNone(self.server_of(build))
