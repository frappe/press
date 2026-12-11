# Copyright (c) 2019, Frappe and Contributors
# See license.txt
from __future__ import annotations

import json
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import urlparse

import frappe
import responses
from frappe.tests.utils import FrappeTestCase

from press.agent import Agent
from press.exceptions import ArchiveBenchError
from press.press.doctype.agent_job.agent_job import AgentJob, poll_pending_jobs
from press.press.doctype.agent_job.test_agent_job import fake_agent_job
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.app_release.test_app_release import create_test_app_release
from press.press.doctype.app_source.test_app_source import create_test_app_source
from press.press.doctype.bench.bench import (
	EMPTY_BENCH_COURTESY_DAYS,
	MAX_BACKGROUND_WORKERS,
	MAX_GUNICORN_WORKERS,
	Bench,
	StagingSite,
	archive_obsolete_benches,
	archive_obsolete_benches_for_server,
	get_frappe_release_timestamp,
	process_bench_queue,
)
from press.press.doctype.deploy_candidate_difference.test_deploy_candidate_difference import (
	create_test_deploy_candidate_differences,
)
from press.press.doctype.release_group.release_group import ReleaseGroup
from press.press.doctype.release_group.test_release_group import (
	create_test_release_group,
)
from press.press.doctype.server.server import Server, scale_workers
from press.press.doctype.site.test_site import create_test_bench, create_test_site
from press.press.doctype.site_plan.test_site_plan import create_test_plan
from press.press.doctype.site_update.test_site_update import create_test_site_update
from press.press.doctype.subscription.test_subscription import create_test_subscription
from press.press.doctype.team.test_team import create_test_press_admin_team
from press.press.doctype.version_upgrade.test_version_upgrade import (
	create_test_version_upgrade,
)
from press.utils import get_current_team
from press.utils.test import foreground_enqueue, foreground_enqueue_doc

if TYPE_CHECKING:
	from press.press.doctype.press_settings.press_settings import PressSettings
	from press.press.doctype.team.team import Team


def dummy_payload(*args, **kwargs):
	return {"dummy": "payload"}


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
@patch("press.press.doctype.bench.bench.frappe.db.commit", new=MagicMock)
@patch("press.press.doctype.server.server.frappe.db.commit", new=MagicMock)
@patch("press.api.bench.frappe.db.commit", new=MagicMock)
class TestStagingSite(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()
		frappe.clear_cache()

	def test_create_staging_site(self):
		bench = create_test_bench()  # also creates press settings
		frappe.db.set_single_value("Press Settings", "staging_plan", create_test_plan("Site").name)
		count_before = frappe.db.count("Site")

		site = StagingSite(bench).insert()

		self.assertTrue(site.staging)
		count_after = frappe.db.count("Site")
		self.assertEqual(count_after - count_before, 1)


@patch.object(AgentJob, "after_insert", new=Mock())
@patch("press.press.doctype.server.server.frappe.enqueue_doc", new=foreground_enqueue_doc)
@patch("press.press.doctype.server.server.frappe.db.commit", new=MagicMock)
@patch("press.press.doctype.bench.bench.frappe.db.commit", new=MagicMock)
@patch("press.api.bench.frappe.db.commit", new=MagicMock)
class TestBench(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_bench_name_gets_one_more_than_the_highest_numeric_suffix(self):
		bench = create_test_bench()
		for suffix in ("-9", "-10", "-x", "x-99"):
			copy = frappe.copy_doc(bench)
			copy.name = bench.name + suffix
			copy.db_insert()

		new_bench = frappe.copy_doc(bench)
		new_bench.autoname()

		self.assertEqual(new_bench.name, f"{bench.name}-11")

	def _create_bench_with_n_sites_with_cpu_time(
		self, n: int, x: float, bench: str | None = None, public_server: bool = False
	) -> Bench:
		"""Creates new bench if None given."""
		plan = create_test_plan("Site", cpu_time=x)

		if not bench:
			site = create_test_site(public_server=public_server)
			create_test_subscription(site.name, plan.name, site.team)  # map site with plan
			bench = site.bench
			n -= 1
		for _i in range(n):
			site = create_test_site(bench=bench)
			create_test_subscription(site.name, plan.name, site.team)
		return Bench("Bench", bench)

	@patch.object(Agent, "rebuild_bench", new=lambda x, y: "Triggered agent job")
	def test_minimum_rebuild_memory(self):
		bench = self._create_bench_with_n_sites_with_cpu_time(3, 5, public_server=False)
		bench_public = self._create_bench_with_n_sites_with_cpu_time(3, 5, public_server=True)
		bench.memory_swap = 5000
		bench.memory_high = 928

		high_prometheus_memory = 3073741182
		low_prometheus_memeory = 1073741182
		high_memory_max = 4020
		low_memory_max = 1029

		press_settings: PressSettings = frappe.get_doc("Press Settings")

		if not press_settings.minimum_rebuild_memory:
			press_settings.certbot_directory = "./"
			press_settings.eff_registration_email = "test"
			press_settings.minimum_rebuild_memory = 2
			press_settings.save()

		bench.memory_max = low_memory_max
		bench.save()

		with patch.object(Bench, "get_free_memory", new=lambda x: high_prometheus_memory):
			# Low memory_max should not affect rebuild for dedicated servers
			self.assertEqual(bench.get_memory_info(), (True, high_prometheus_memory / (1024**3), 2))
			self.assertEqual(bench.rebuild(), "Triggered agent job")

		with self.assertRaises(frappe.ValidationError):
			# Raise on public servers
			bench_public.rebuild()

		bench.memory_max = high_memory_max
		bench.save()

		with (
			patch.object(Bench, "get_free_memory", new=lambda x: low_prometheus_memeory),
			self.assertRaises(frappe.ValidationError),
		):
			# Should not rebuild due to low server mem
			self.assertEqual(bench.get_memory_info(), (True, low_prometheus_memeory / (1024**3), 2))
			bench.rebuild()

		bench.memory_max = high_memory_max
		bench.save()

		with patch.object(
			Bench, "get_free_memory", new=lambda x: high_prometheus_memory
		):  # Testing with 3GB from prometheus query
			self.assertEqual(bench.get_memory_info(), (True, high_prometheus_memory / (1024**3), 2))
			self.assertEqual(bench.rebuild(), "Triggered agent job")

	def test_workload_is_calculated_correctly(self):
		bench = self._create_bench_with_n_sites_with_cpu_time(3, 5)
		self.assertEqual(bench.workload, 15)
		bench = self._create_bench_with_n_sites_with_cpu_time(3, 10, bench.name)
		self.assertEqual(bench.workload, 45)

	def test_workload_gives_reasonable_numbers(self):
		bench1 = self._create_bench_with_n_sites_with_cpu_time(3, 5)
		bench2 = self._create_bench_with_n_sites_with_cpu_time(3, 10)
		bench3 = self._create_bench_with_n_sites_with_cpu_time(6, 5)
		bench4 = self._create_bench_with_n_sites_with_cpu_time(6, 10)
		self.assertGreater(bench2.workload, bench1.workload)
		self.assertGreater(bench4.workload, bench3.workload)
		self.assertGreater(bench4.workload, bench2.workload)

	def test_workers_get_allocated(self):
		bench = self._create_bench_with_n_sites_with_cpu_time(3, 5)
		workers_before = (bench.background_workers, bench.gunicorn_workers)  # 1, 2
		scale_workers()
		bench.reload()
		workers_after = (bench.background_workers, bench.gunicorn_workers)
		self.assertGreater(workers_after[1], workers_before[1])
		self.assertGreater(workers_after[0], workers_before[0])

	def test_auto_scale_uses_release_groups_max_workers_when_set(self):
		bench = self._create_bench_with_n_sites_with_cpu_time(3, 5)
		self.assertEqual(bench.gunicorn_workers, 2)
		self.assertEqual(bench.background_workers, 1)
		group = frappe.get_doc("Release Group", bench.group)
		scale_workers()
		bench.reload()
		self.assertEqual(bench.gunicorn_workers, MAX_GUNICORN_WORKERS)
		self.assertEqual(bench.background_workers, MAX_BACKGROUND_WORKERS)
		group.db_set("max_gunicorn_workers", 8)
		group.db_set("max_background_workers", 4)
		scale_workers()
		bench.reload()
		self.assertEqual(bench.gunicorn_workers, 8)
		self.assertEqual(bench.background_workers, 4)

	def test_auto_scale_uses_release_groups_max_workers_respecting_ram_available_on_server(
		self,
	):
		bench = self._create_bench_with_n_sites_with_cpu_time(3, 5)
		group = frappe.get_doc("Release Group", bench.group)
		group.db_set("max_gunicorn_workers", 48)
		group.db_set("max_background_workers", 8)
		scale_workers()
		bench.reload()
		self.assertEqual(bench.gunicorn_workers, 48)
		bench2 = create_test_bench(group=frappe.get_doc("Release Group", bench.group), server=bench.server)
		self._create_bench_with_n_sites_with_cpu_time(3, 5, bench2.name)
		scale_workers()
		bench.reload()
		bench2.reload()
		# assuming max gunicorn workers for default server (16gb RAM) is 52
		self.assertLess(bench.gunicorn_workers, 48)
		self.assertLess(bench2.gunicorn_workers, 48)

	def test_auto_scale_uses_release_groups_min_workers_when_set(self):
		bench = self._create_bench_with_n_sites_with_cpu_time(3, 5)
		self.assertEqual(bench.gunicorn_workers, 2)
		self.assertEqual(bench.background_workers, 1)
		frappe.db.set_value("Server", bench.server, "ram", 1600)
		scale_workers()
		bench.reload()
		self.assertEqual(bench.gunicorn_workers, 5)  # for for such low ram
		self.assertEqual(bench.background_workers, 2)
		group = frappe.get_doc("Release Group", bench.group)
		group.db_set("min_gunicorn_workers", 8)
		group.db_set("min_background_workers", 4)
		scale_workers()
		bench.reload()
		self.assertEqual(bench.gunicorn_workers, 8)
		self.assertEqual(bench.background_workers, 4)
		frappe.db.set_value("Server", bench.server, "ram", 16000)
		scale_workers()
		bench.reload()
		self.assertGreater(bench.gunicorn_workers, 8)
		self.assertGreater(bench.background_workers, 4)

	def test_auto_scale_uses_release_groups_min_workers_respecting_ram_available_on_server(
		self,
	):
		bench = self._create_bench_with_n_sites_with_cpu_time(3, 5)
		frappe.db.set_value("Server", bench.server, "ram", 1600)
		scale_workers()
		bench.reload()
		self.assertEqual(bench.gunicorn_workers, 5)
		self.assertEqual(bench.background_workers, 2)
		group = frappe.get_doc("Release Group", bench.group)
		group.db_set("min_gunicorn_workers", 12)
		group.db_set("min_background_workers", 6)
		scale_workers()
		bench.reload()
		self.assertEqual(bench.gunicorn_workers, 12)
		self.assertEqual(bench.background_workers, 6)
		bench2 = create_test_bench(group=ReleaseGroup("Release Group", bench.group), server=bench.server)
		self._create_bench_with_n_sites_with_cpu_time(3, 5, bench2.name)
		scale_workers()
		bench.reload()
		bench2.reload()
		# assuming max gunicorn workers for default server (16gb RAM) is 52
		self.assertGreaterEqual(bench.gunicorn_workers, 12)
		self.assertGreaterEqual(bench2.gunicorn_workers, 12)

	def test_auto_scale_uses_release_groups_max_and_min_workers_when_set(self):
		bench = self._create_bench_with_n_sites_with_cpu_time(3, 5)
		self.assertEqual(bench.gunicorn_workers, 2)
		self.assertEqual(bench.background_workers, 1)
		group = frappe.get_doc("Release Group", bench.group)
		group.db_set("max_gunicorn_workers", 10)
		group.db_set("max_background_workers", 5)
		scale_workers()
		bench.reload()
		self.assertEqual(bench.gunicorn_workers, 10)
		self.assertEqual(bench.background_workers, 5)
		frappe.db.set_value("Server", bench.server, "ram", 1600)
		scale_workers()
		bench.reload()
		self.assertEqual(bench.gunicorn_workers, 5)  # autoscaled for for such low ram
		self.assertEqual(bench.background_workers, 2)
		group.db_set("min_gunicorn_workers", 8)
		group.db_set("min_background_workers", 4)
		scale_workers()
		bench.reload()
		self.assertEqual(bench.gunicorn_workers, 8)
		self.assertEqual(bench.background_workers, 4)
		frappe.db.set_value("Server", bench.server, "ram", 16000)
		scale_workers()
		bench.reload()
		self.assertEqual(bench.gunicorn_workers, 10)
		self.assertEqual(bench.background_workers, 5)

	def test_set_bench_memory_limits_on_server_adds_memory_limit_on_bench_on_auto_scale(
		self,
	):
		bench1 = self._create_bench_with_n_sites_with_cpu_time(3, 5)
		bench2 = self._create_bench_with_n_sites_with_cpu_time(3, 5)

		frappe.db.set_value("Server", bench1.server, "set_bench_memory_limits", False)
		frappe.db.set_value("Server", bench2.server, "set_bench_memory_limits", False)

		scale_workers()

		bench1.reload()
		bench2.reload()
		self.assertEqual(bench1.memory_high, 0)
		self.assertEqual(bench1.memory_max, 0)
		self.assertEqual(bench2.memory_high, 0)
		self.assertEqual(bench2.memory_max, 0)
		frappe.db.set_value("Server", bench1.server, "set_bench_memory_limits", True)
		server = Server("Server", bench1.server)

		scale_workers()

		bench1.reload()
		bench2.reload()
		self.assertTrue(bench1.memory_high)
		self.assertTrue(bench1.memory_max)
		self.assertTrue(bench1.memory_swap)
		self.assertEqual(
			bench1.memory_high,
			512
			+ bench1.gunicorn_workers * server.GUNICORN_MEMORY
			+ bench1.background_workers * server.BACKGROUND_JOB_MEMORY,
		)
		self.assertEqual(
			bench1.memory_max,
			512
			+ bench1.gunicorn_workers * server.GUNICORN_MEMORY
			+ bench1.background_workers * server.BACKGROUND_JOB_MEMORY
			+ server.GUNICORN_MEMORY
			+ server.BACKGROUND_JOB_MEMORY,
		)
		self.assertEqual(bench1.memory_swap, bench1.memory_max * 2)

		self.assertFalse(bench2.memory_high)
		self.assertFalse(bench2.memory_max)
		self.assertFalse(bench2.memory_swap)

	def test_memory_limits_set_to_server_ram_when_skip_memory_limits_is_set(self):
		bench1 = self._create_bench_with_n_sites_with_cpu_time(3, 5)
		bench2 = self._create_bench_with_n_sites_with_cpu_time(3, 5)

		bench1.reload()
		bench2.reload()
		self.assertEqual(bench1.memory_high, 0)
		self.assertEqual(bench1.memory_max, 0)
		self.assertEqual(bench2.memory_high, 0)
		self.assertEqual(bench2.memory_max, 0)
		frappe.db.set_value("Server", bench1.server, "set_bench_memory_limits", True)
		frappe.db.set_value("Bench", bench1.name, "skip_memory_limits", True)

		# Server.set_bench_memory_limits now defaults to True
		# Unset bench2.server set_bench_memory_limits to test the unset case
		frappe.db.set_value("Server", bench2.server, "set_bench_memory_limits", False)
		server = Server("Server", bench1.server)

		scale_workers()

		bench1.reload()
		bench2.reload()
		self.assertTrue(bench1.memory_high)
		self.assertEqual(bench1.memory_high, server.ram - 1024)
		self.assertEqual(bench1.memory_max, server.ram)
		self.assertEqual(bench1.memory_swap, server.ram * 2)

		self.assertFalse(bench2.memory_high)
		self.assertFalse(bench2.memory_max)
		self.assertFalse(bench2.memory_swap)

	@patch("press.press.doctype.team.team.frappe.enqueue_doc", new=foreground_enqueue_doc)
	def test_workers_reallocated_on_site_unsuspend(self):
		bench1 = self._create_bench_with_n_sites_with_cpu_time(3, 5)  # current team
		bench2 = self._create_bench_with_n_sites_with_cpu_time(3, 5)

		frappe.db.set_value("Site", {"name": ("is", "set")}, "status", "Suspended")
		frappe.db.set_value("Server", bench1.server, "ram", 32000)

		scale_workers()

		self.assertEqual(bench1.workload, 0)
		self.assertEqual(bench2.workload, 0)
		self.assertEqual(bench1.gunicorn_workers, 2)
		self.assertEqual(bench2.gunicorn_workers, 2)

		team: Team = get_current_team(get_doc=True)
		team.unsuspend_sites()

		del bench1.workload  # cached properties
		del bench2.workload
		bench1.reload()
		bench2.reload()

		self.assertEqual(bench1.workload, 15)
		self.assertEqual(bench2.workload, 15)
		self.assertGreater(bench1.gunicorn_workers, 2)
		self.assertGreater(bench2.gunicorn_workers, 2)

	def test_get_frappe_release_timestamp_returns_commit_time_of_deployed_frappe(self):
		bench = create_test_bench()
		release = frappe.db.get_value("Bench App", {"parent": bench.name, "app": "frappe"}, "release")
		commit_time = frappe.utils.add_days(frappe.utils.now_datetime(), -45)
		frappe.db.set_value("App Release", release, "timestamp", commit_time)

		self.assertEqual(get_frappe_release_timestamp(bench.name), commit_time)

	def test_get_frappe_release_timestamp_falls_back_to_when_the_release_was_recorded(self):
		bench = create_test_bench()
		release = frappe.db.get_value("Bench App", {"parent": bench.name, "app": "frappe"}, "release")
		recorded_at = frappe.utils.add_days(frappe.utils.now_datetime(), -45)
		frappe.db.set_value("App Release", release, "timestamp", None)
		frappe.db.set_value("App Release", release, "creation", recorded_at)

		self.assertEqual(get_frappe_release_timestamp(bench.name), recorded_at)

	def test_get_frappe_release_timestamp_is_none_when_bench_app_has_no_release(self):
		bench = create_test_bench()
		frappe.db.set_value("Bench App", {"parent": bench.name, "app": "frappe"}, "release", None)

		self.assertIsNone(get_frappe_release_timestamp(bench.name))

	def test_get_frappe_release_timestamp_is_none_without_a_bench(self):
		self.assertIsNone(get_frappe_release_timestamp(None))


@patch("press.press.doctype.bench.bench.frappe.db.commit", new=MagicMock)
@patch("press.press.doctype.server.server.frappe.db.commit", new=MagicMock)
@patch("press.api.bench.frappe.db.commit", new=MagicMock)
class TestArchiveObsoleteBenches(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_private_obsolete_benches_archived(self):
		priv_group = create_test_release_group(apps=[create_test_app()], public=False)

		with fake_agent_job("New Bench", "Success"):
			create_test_bench(group=priv_group, creation=frappe.utils.add_days(None, -10))
			poll_pending_jobs()

		benches_before = frappe.db.count("Bench", {"status": "Active"})
		with fake_agent_job(
			{
				"Archive Bench": {"status": "Success"},
				"Update Bench Configuration": {"status": "Success"},
			}
		):
			archive_obsolete_benches()
			poll_pending_jobs()
		benches_after = frappe.db.count("Bench", {"status": "Active"})
		self.assertEqual(
			benches_before - benches_after,
			1,
		)

	def test_old_public_benches_without_sites_archived(self):
		pub_group = create_test_release_group(apps=[create_test_app()], public=True)

		with fake_agent_job("New Bench", "Success"):
			bench1 = create_test_bench(group=pub_group, creation=frappe.utils.add_days(None, -10))
			poll_pending_jobs()

		benches_before = frappe.db.count("Bench", {"status": "Active"})
		with fake_agent_job("Archive Bench"):
			archive_obsolete_benches()
			poll_pending_jobs()

		benches_after = frappe.db.count("Bench", {"status": "Active"})
		self.assertEqual(benches_after, benches_before)  # nothing got archived

		with fake_agent_job("New Bench", "Success"):
			bench2 = create_test_bench(group=pub_group, server=bench1.server)
			poll_pending_jobs()

		create_test_deploy_candidate_differences(bench2.candidate)
		with fake_agent_job(
			{
				"Archive Bench": {"status": "Success"},
				"Update Bench Configuration": {"status": "Success"},
			}
		):
			archive_obsolete_benches()
			poll_pending_jobs()

		benches_after = frappe.db.count("Bench", {"status": "Active"})
		self.assertEqual(benches_after, benches_before)  # older bench got archived

	def test_private_benches_where_version_upgrade_scheduled_is_not_archived(self):
		priv_group = create_test_release_group(apps=[create_test_app()], public=False)
		with fake_agent_job("New Bench", "Success"):
			bench = create_test_bench(group=priv_group, creation=frappe.utils.add_days(None, -10))
			poll_pending_jobs()

		with fake_agent_job("New Bench", "Success"):
			bench2 = create_test_bench(server=bench.server)  # same server, different group
			poll_pending_jobs()

		site = create_test_site(bench=bench2.name, fake_agent_jobs=True)

		priv_group.append("servers", {"server": bench.server, "default": False})  # version upgrade validation
		priv_group.save()

		create_test_version_upgrade(site.name, priv_group.name)
		benches_before = frappe.db.count("Bench", {"status": "Active"})
		with fake_agent_job("Archive Bench"):
			archive_obsolete_benches()
			poll_pending_jobs()
		benches_after = frappe.db.count("Bench", {"status": "Active"})
		self.assertEqual(benches_after, benches_before)

	@patch("press.press.doctype.bench.bench.frappe.enqueue", new=foreground_enqueue)
	def test_if_fatal_site_update_with_source_bench_blocks_archival(self):
		version = "Version 15"
		app = create_test_app()
		app_source = create_test_app_source(version=version, app=app)
		group = create_test_release_group([app], frappe_version=version)

		with fake_agent_job("New Bench"):
			bench1 = create_test_bench(group=group)
			poll_pending_jobs()

		site = create_test_site(bench=bench1.name, fake_agent_jobs=True)
		create_test_app_release(
			app_source=app_source
		)  # creates pull type release diff only but args are same

		with fake_agent_job("New Bench"):
			bench2 = create_test_bench(group=group, server=bench1.server)
			poll_pending_jobs()

		create_test_deploy_candidate_differences(bench2.candidate)  # for site update to be available

		update = create_test_site_update(site.name, site.group, "Fatal")  # recent site update
		site.db_set(
			"bench", bench2.name
		)  # simulate site moved to new bench, but not rolled back. This makes bench1 a potential archival candidate

		benches_before = frappe.db.count("Bench", {"status": "Active"})  # 2

		with fake_agent_job("Archive Bench"):
			archive_obsolete_benches()
			poll_pending_jobs()

		benches_after = frappe.db.count("Bench", {"status": "Active"})  # 2
		self.assertEqual(benches_after, benches_before)

		update.db_set("creation", frappe.utils.add_days(None, -EMPTY_BENCH_COURTESY_DAYS - 1))
		with fake_agent_job("Archive Bench"):
			archive_obsolete_benches()
			poll_pending_jobs()

		benches_after = frappe.db.count("Bench", {"status": "Active"})  # 1
		self.assertEqual(benches_after, benches_before - 1)

	@patch("press.press.doctype.bench.bench.frappe.enqueue", new=foreground_enqueue)
	def test_fatal_site_update_doesnt_block_archival_when_site_left_both_benches(self):
		version = "Version 15"
		app = create_test_app()
		app_source = create_test_app_source(version=version, app=app)
		group = create_test_release_group([app], frappe_version=version)

		with fake_agent_job("New Bench"):
			bench1 = create_test_bench(group=group)
			poll_pending_jobs()

		site = create_test_site(bench=bench1.name, fake_agent_jobs=True)
		create_test_app_release(app_source=app_source)

		with fake_agent_job("New Bench"):
			bench2 = create_test_bench(group=group, server=bench1.server)
			poll_pending_jobs()

		create_test_deploy_candidate_differences(bench2.candidate)  # for site update to be available

		create_test_site_update(site.name, site.group, "Fatal")  # recent site update

		with fake_agent_job("New Bench"):
			unrelated_bench = create_test_bench(server=bench1.server)
			poll_pending_jobs()
		site.db_set(
			"bench", unrelated_bench.name
		)  # site moved out of the group, so neither bench1 nor bench2 can be rolled back to

		benches_before = frappe.db.count("Bench", {"status": "Active", "group": group.name})  # 2

		with fake_agent_job("Archive Bench"):
			archive_obsolete_benches()
			poll_pending_jobs()

		# bench1 is archived despite the recent Fatal update, without waiting out the courtesy days
		benches_after = frappe.db.count("Bench", {"status": "Active", "group": group.name})  # 1
		self.assertEqual(benches_after, benches_before - 1)

	@patch("press.press.doctype.bench.bench.frappe.enqueue", new=foreground_enqueue)
	def test_fatal_site_update_doesnt_block_archival_once_cause_of_failure_is_resolved(self):
		version = "Version 15"
		app = create_test_app()
		app_source = create_test_app_source(version=version, app=app)
		group = create_test_release_group([app], frappe_version=version)

		with fake_agent_job("New Bench"):
			bench1 = create_test_bench(group=group)
			poll_pending_jobs()

		site = create_test_site(bench=bench1.name, fake_agent_jobs=True)
		create_test_app_release(app_source=app_source)

		with fake_agent_job("New Bench"):
			bench2 = create_test_bench(group=group, server=bench1.server)
			poll_pending_jobs()

		create_test_deploy_candidate_differences(bench2.candidate)  # for site update to be available

		update = create_test_site_update(site.name, site.group, "Fatal")  # recent site update
		site.db_set("bench", bench2.name)  # site moved to new bench, but not rolled back

		benches_before = frappe.db.count("Bench", {"status": "Active", "group": group.name})  # 2

		update.set_cause_of_failure_is_resolved()

		with fake_agent_job("Archive Bench"):
			archive_obsolete_benches()
			poll_pending_jobs()

		# The rollback target is no longer needed once the operator resolves the cause
		benches_after = frappe.db.count("Bench", {"status": "Active", "group": group.name})  # 1
		self.assertEqual(benches_after, benches_before - 1)

	@patch(
		"press.press.doctype.bench.bench.archive_obsolete_benches_for_server",
		wraps=archive_obsolete_benches_for_server,
	)
	@patch("press.press.doctype.bench.bench.frappe.enqueue", new=foreground_enqueue)
	def test_benches_archived_for_multiple_servers_via_multiple_jobs(self, mock_archive_by_server: MagicMock):
		with fake_agent_job("New Bench", "Success"):
			priv_group = create_test_release_group(apps=[create_test_app()], public=False)
			priv_bench1 = create_test_bench(group=priv_group, creation=frappe.utils.add_days(None, -10))
			priv_group2 = create_test_release_group(apps=[create_test_app()], public=False)
			priv_bench2 = create_test_bench(group=priv_group2, creation=frappe.utils.add_days(None, -10))

			poll_pending_jobs()

		benches_before = frappe.db.count("Bench", {"status": "Active"})
		with fake_agent_job("Archive Bench") and patch(
			"press.utils.jobs.stop_background_job", return_value=True
		):
			for bench in [priv_bench1, priv_bench2]:
				responses.add(
					responses.POST,
					f"https://{bench.server}:443/agent/benches/{bench.name}/config",
					json={},
					status=200,
				)

			archive_obsolete_benches()
			poll_pending_jobs()
		benches_after = frappe.db.count("Bench", {"status": "Active"})
		self.assertEqual(benches_before - benches_after, 2)
		self.assertEqual(mock_archive_by_server.call_count, 2, msg=f"{frappe.db.get_all('Server')}")

	def test_check_if_archive_agent_job_is_successful(self):
		with fake_agent_job("New Bench", "Success"):
			priv_group = create_test_release_group(apps=[create_test_app()], public=False)
			bench = create_test_bench(group=priv_group, creation=frappe.utils.add_days(None, -10))

			poll_pending_jobs()

		with fake_agent_job("Archive Bench") and patch(
			"press.utils.jobs.stop_background_job", return_value=True
		):
			bench.archive()

		bench.reload()
		self.assertEqual(bench.status, "Pending")

	@patch("press.press.doctype.bench.bench.frappe.enqueue", new=foreground_enqueue)
	def test_check_for_any_unarchived_sites_on_bench(self):
		with fake_agent_job("New Bench", "Success"):
			priv_group = create_test_release_group(apps=[create_test_app()], public=False)
			bench = create_test_bench(group=priv_group, creation=frappe.utils.add_days(None, -10))

			poll_pending_jobs()

		site = create_test_site(bench=bench.name, fake_agent_jobs=True)

		self.assertEqual(site.status, "Active")

		with fake_agent_job("Archive Bench", "Success") and patch(
			"press.utils.jobs.stop_background_job", return_value=True
		):
			with self.assertRaises(ArchiveBenchError) as e:
				bench.archive()
			self.assertIn(
				"Cannot archive bench due to unarchived sites on bench. Please archive all the sites on the bench and retry.",
				str(e.exception),
			)

		self.assertEqual(site.status, "Active")

	def _bench_with_a_recent_archive_failure(self) -> Bench:
		with fake_agent_job("New Bench", "Success"):
			group = create_test_release_group(apps=[create_test_app()], public=False)
			bench = create_test_bench(group=group, creation=frappe.utils.add_days(None, -10))
			poll_pending_jobs()

		bench.db_set("last_archive_failure", frappe.utils.now_datetime())
		bench.reload()
		return bench

	def test_archive_is_blocked_by_an_archive_failure_in_the_last_24_hours(self):
		bench = self._bench_with_a_recent_archive_failure()

		with self.assertRaises(ArchiveBenchError) as e:
			bench.archive()
		self.assertIn(
			"A previous archive job executed in the last 24 hours has failed.",
			str(e.exception),
		)
		bench.reload()
		self.assertEqual(bench.status, "Active")

	@patch("press.utils.jobs.stop_background_job", new=Mock(return_value=True))
	def test_system_user_forces_the_archive_past_a_recent_archive_failure(self):
		bench = self._bench_with_a_recent_archive_failure()

		bench.archive(force=True)

		bench.reload()
		self.assertEqual(bench.status, "Pending")

	def test_force_archive_is_ignored_for_a_user_who_is_not_a_system_user(self):
		bench = self._bench_with_a_recent_archive_failure()
		team = create_test_press_admin_team()
		frappe.db.set_value("User", team.user, "user_type", "Website User")
		frappe.clear_cache(doctype="User")
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(team.user)

		with self.assertRaises(ArchiveBenchError) as e:
			bench.archive(force=True)
		self.assertIn(
			"A previous archive job executed in the last 24 hours has failed.",
			str(e.exception),
		)

	def _group_with_a_scheduled_version_upgrade(self) -> tuple[Bench, Bench]:
		"""Two benches of one group on one server, with an upgrade scheduled to it.

		Returns the old bench and the newest one, which is where the upgrade lands.
		"""
		group = create_test_release_group(apps=[create_test_app()], public=False)
		with fake_agent_job("New Bench", "Success"):
			old_bench = create_test_bench(group=group, creation=frappe.utils.add_days(None, -10))
			poll_pending_jobs()

		with fake_agent_job("New Bench", "Success"):
			new_bench = create_test_bench(group=group, server=old_bench.server)
			source_bench = create_test_bench(server=old_bench.server)  # same server, other group
			poll_pending_jobs()

		site = create_test_site(bench=source_bench.name, fake_agent_jobs=True)
		group.append("servers", {"server": old_bench.server, "default": False})
		group.save()
		create_test_version_upgrade(site.name, group.name)
		return old_bench, new_bench

	@patch("press.utils.jobs.stop_background_job", new=Mock(return_value=True))
	def test_force_archive_ignores_a_version_upgrade_landing_on_another_bench(self):
		"""The upgrade query matches the group and the server, not the bench."""
		old_bench, _ = self._group_with_a_scheduled_version_upgrade()

		with self.assertRaises(ArchiveBenchError) as e:
			old_bench.archive()
		self.assertIn("Version upgrade is in progress.", str(e.exception))

		old_bench.archive(force=True)

		old_bench.reload()
		self.assertEqual(old_bench.status, "Pending")

	def test_force_archive_does_not_drop_the_bench_a_version_upgrade_will_land_on(self):
		"""The upgrade takes the newest active bench of the group, so it cannot go."""
		_, new_bench = self._group_with_a_scheduled_version_upgrade()

		with self.assertRaises(ArchiveBenchError) as e:
			new_bench.archive(force=True)
		self.assertIn("Version upgrade is in progress.", str(e.exception))
		new_bench.reload()
		self.assertEqual(new_bench.status, "Active")

	def test_force_archive_does_not_drop_a_bench_a_site_is_migrating_to(self):
		"""The site still points at its source bench, so the site check cannot see it."""
		bench = self._bench_with_a_recent_archive_failure()
		with fake_agent_job("New Bench", "Success"):
			source_bench = create_test_bench()
			poll_pending_jobs()
		site = create_test_site(bench=source_bench.name, fake_agent_jobs=True)
		frappe.get_doc(
			{
				"doctype": "Site Migration",
				"site": site.name,
				"destination_bench": bench.name,
				"scheduled_time": frappe.utils.add_days(None, 1),
			}
		).insert()

		with self.assertRaises(ArchiveBenchError) as e:
			bench.archive(force=True)
		self.assertIn(
			f"There are pending site migrations on bench {bench.name}.",
			str(e.exception),
		)
		bench.reload()
		self.assertEqual(bench.status, "Active")

	@patch("press.press.doctype.bench.bench.frappe.enqueue", new=foreground_enqueue)
	def test_force_archive_does_not_drop_a_bench_that_still_has_sites(self):
		bench = self._bench_with_a_recent_archive_failure()
		site = create_test_site(bench=bench.name, fake_agent_jobs=True)

		with self.assertRaises(ArchiveBenchError) as e:
			bench.archive(force=True)
		self.assertIn(
			"Cannot archive bench due to unarchived sites on bench.",
			str(e.exception),
		)

		site.reload()
		self.assertEqual(site.status, "Active")

	def test_if_any_ongoing_jobs_are_running_on_bench(self):
		with fake_agent_job({"New Bench": {"status": "Success"}, "Add User to Proxy": {"status": "Success"}}):
			bench = create_test_bench()
			bench.status = "Pending"
			bench.save()
			poll_pending_jobs()
			with self.assertRaises(ArchiveBenchError):
				bench.archive()
			bench.reload()

	def test_bench_config_marks_bench_as_frappe_cloud_managed(self):
		"""bench reads this key to warn before commands that desync the container."""
		with fake_agent_job({"New Bench": {"status": "Success"}, "Add User to Proxy": {"status": "Success"}}):
			bench = create_test_bench()
			self.assertTrue(json.loads(bench.config)["frappe_cloud"])

	def test_bench_and_release_group_redis_password(self):
		with fake_agent_job({"New Bench": {"status": "Success"}, "Add User to Proxy": {"status": "Success"}}):
			frappe.db.set_single_value("Press Settings", "set_redis_password", True)
			bench = create_test_bench()
			release_group = frappe.get_doc("Release Group", bench.group)

			common_site_config = json.loads(bench.config)
			redis_cache_uri = urlparse(common_site_config["redis_cache"])
			redis_queue_uri = urlparse(common_site_config["redis_queue"])

			self.assertEqual(redis_cache_uri.password, redis_queue_uri.password)
			self.assertEqual(redis_cache_uri.password, release_group.get_password("redis_password"))
			self.assertNotEqual(redis_cache_uri.password, None)

			frappe.db.set_single_value("Press Settings", "set_redis_password", False)

			bench_without_password = create_test_bench()
			common_site_config = json.loads(bench_without_password.config)
			redis_cache_uri = urlparse(common_site_config["redis_cache"])
			redis_queue_uri = urlparse(common_site_config["redis_queue"])

			self.assertEqual(redis_cache_uri.password, redis_queue_uri.password)
			self.assertEqual(redis_cache_uri.password, None)

	@patch("press.press.doctype.bench.bench.frappe.enqueue", new=foreground_enqueue)
	@patch("press.press.doctype.bench.bench.frappe.db.commit", Mock())
	@patch.object(Bench, "update_bench_config", Mock())
	@patch.object(AgentJob, "cancel_job", Mock())
	def test_new_bench_job_failure_and_archival(self):
		with (
			fake_agent_job(
				"New Bench",
				"Running",
				steps=[
					{"name": "Initialize Bench", "status": "Running"},
				],
			),
			fake_agent_job("Archive Bench", "Success"),
		):
			bench = create_test_bench()
			job_step_names = frappe.db.get_all(
				"Agent Job Step",
				{"step_name": "Initialize Bench"},
				pluck="name",
			)
			for job_step_name in job_step_names:
				frappe.cache().hset(
					"agent_job_step_output",
					job_step_name,
					"Retrying in 10 seconds",
				)

			poll_pending_jobs()  # Should create archive job

			bench_jobs = frappe.get_all("Agent Job", {"bench": bench.name}, ["status", "job_type"])

			# New bench job was marked failure due to Retrying in 10 seconds message in output
			new_bench_jobs = [job for job in bench_jobs if job["job_type"] == "New Bench"]
			self.assertEqual(len(new_bench_jobs), 1)
			self.assertEqual(new_bench_jobs[0]["status"], "Failure")

			# We should have triggered a automatic bench archival due to failure in new bench
			archive_bench_jobs = [job for job in bench_jobs if job["job_type"] == "Archive Bench"]
			self.assertEqual(len(archive_bench_jobs), 1)
			self.assertEqual(archive_bench_jobs[0]["status"], "Pending")

			poll_pending_jobs()  # Should archive the bench

			bench_jobs = frappe.get_all("Agent Job", {"bench": bench.name}, ["status", "job_type", "data"])
			archive_bench_jobs = [job for job in bench_jobs if job["job_type"] == "Archive Bench"]
			self.assertEqual(len(archive_bench_jobs), 1)
			self.assertEqual(archive_bench_jobs[0]["status"], "Success")

	@patch("press.press.doctype.bench.bench.frappe.enqueue", new=foreground_enqueue)
	@patch("press.press.doctype.bench.bench.frappe.db.commit", Mock())
	@patch.object(Bench, "update_bench_config", Mock())
	@patch.object(AgentJob, "cancel_job", Mock())
	def test_new_bench_job_no_failure_without_loop_message(self):
		with (
			fake_agent_job("New Bench", "Running"),
		):
			bench = create_test_bench()
			poll_pending_jobs()  # Should not create archive job as there is no loop message in output

			bench_jobs = frappe.get_all("Agent Job", {"bench": bench.name}, ["status", "job_type"])

			# New bench job was marked failure due to Retrying in 10 seconds message in output
			new_bench_jobs = [job for job in bench_jobs if job["job_type"] == "New Bench"]
			self.assertEqual(len(new_bench_jobs), 1)

			# No automatic bench archival after new bench job was successful
			archive_bench_jobs = [job for job in bench_jobs if job["job_type"] == "Archive Bench"]
			self.assertEqual(len(archive_bench_jobs), 0)

	@patch("press.press.doctype.bench.bench.frappe.enqueue", new=foreground_enqueue)
	@patch("press.press.doctype.bench.bench.frappe.db.commit", Mock())
	@patch.object(Bench, "update_bench_config", Mock())
	@patch.object(AgentJob, "cancel_job", Mock())
	def test_new_bench_job_max_retries(self):
		with (
			fake_agent_job(
				"New Bench",
				"Running",
				steps=[
					{"name": "Initialize Bench", "status": "Running"},
				],
			),
			fake_agent_job(
				"Archive Bench",
				"Success",
				data={"retry_new_bench": True},
			),
		):
			# create initial bench
			bench = create_test_bench()

			# New bench will only be created if image is successfully built
			frappe.db.set_value(
				"Deploy Candidate Build",
				{"status": ["!=", "Success"]},
				"status",
				"Success",
			)
			name, candidate = frappe.db.get_value(
				"Deploy Candidate Build", {"status": "Success"}, ["name", "deploy_candidate"]
			)
			# Use defauly build platform
			frappe.db.set_value("Deploy Candidate", candidate, "intel_build", name)
			# Set docker image used during deploy
			frappe.db.set_value("Deploy Candidate Build", name, "docker_image", "docker.io/test/test:latest")

			# poll enough times to allow retries
			for _ in range(10):
				# Propogate the loop message in cache to simulate the retry mechanism working
				job_step_names = frappe.db.get_all(
					"Agent Job Step",
					{"step_name": "Initialize Bench", "status": "Running"},
					pluck="name",
				)
				for job_step_name in job_step_names:
					frappe.cache().hset(
						"agent_job_step_output",
						job_step_name,
						"Retrying in 10 seconds",
					)

				poll_pending_jobs()
				process_bench_queue()  # Process the bench queue to trigger the retry

			benches = frappe.get_all(
				"Bench",
				filters={"server": bench.server},
				fields=["name"],
			)
			new_bench_jobs = frappe.get_all(
				"New Bench Queue",
				fields=["name"],
			)
			self.assertEqual(
				len(new_bench_jobs), 2
			)  # Initial attempt is just the direct agent job creation + 2 retry attempts (max retries is 2)
			self.assertEqual(len(benches), 3)

	@patch("press.press.doctype.bench.bench.frappe.enqueue", new=foreground_enqueue)
	@patch("press.press.doctype.bench.bench.frappe.db.commit", Mock())
	@patch.object(Bench, "update_bench_config", Mock())
	@patch.object(AgentJob, "cancel_job", Mock())
	def test_new_bench_job_retries_and_succeeds_in_an_attempt(self):
		with (
			fake_agent_job(
				"New Bench",
				"Running",
				steps=[
					{"name": "Initialize Bench", "status": "Running"},
				],
			),
			fake_agent_job(
				"Archive Bench",
				"Success",
				data={"retry_new_bench": True},
			),
			fake_agent_job("New Bench", "Success"),
		):
			# create initial bench
			bench = create_test_bench()

			# New bench will only be created if image is successfully built
			frappe.db.set_value(
				"Deploy Candidate Build",
				{"status": ["!=", "Success"]},
				"status",
				"Success",
			)
			name, candidate = frappe.db.get_value(
				"Deploy Candidate Build", {"status": "Success"}, ["name", "deploy_candidate"]
			)
			# Use default build platform
			frappe.db.set_value("Deploy Candidate", candidate, "intel_build", name)
			# Set docker image used during deploy
			frappe.db.set_value("Deploy Candidate Build", name, "docker_image", "docker.io/test/test:latest")

			# Set the output variable in cache
			job_step_names = frappe.db.get_all(
				"Agent Job Step", {"step_name": "Initialize Bench"}, pluck="name"
			)
			for job_step_name in job_step_names:
				frappe.cache().hset("agent_job_step_output", job_step_name, "Retrying in 10 seconds")

			# poll enough times to allow retries
			for _ in range(10):
				poll_pending_jobs()
				process_bench_queue()  # Process the bench queue to trigger the retry

			benches = frappe.get_all(
				"Bench",
				filters={"server": bench.server},
				fields=["name"],
			)
			new_bench_jobs = frappe.get_all(
				"New Bench Queue",
				fields=["name"],
			)
			self.assertEqual(len(new_bench_jobs), 1)  # Now a new bench job should be queued.
			self.assertEqual(len(benches), 2)  # Only two new benches created!

			# Poll again just to make sure
			for _ in range(10):
				poll_pending_jobs()
				process_bench_queue()  # Process the bench queue to trigger the retry

			benches = frappe.get_all(
				"Bench",
				filters={"server": bench.server},
				fields=["name"],
			)
			new_bench_jobs = frappe.get_all(
				"New Bench Queue",
				fields=["name"],
			)
			self.assertEqual(len(new_bench_jobs), 1)  # Now a new bench job should be queued.
			self.assertEqual(len(benches), 2)  # Only two new benches created!

	@patch.object(Bench, "after_insert", Mock())
	def test_execution_queue_limit(self):
		frappe.db.set_single_value(
			"Press Settings", "new_bench_concurrency_limit", 5
		)  # Allow only 5 concurrent bench creation jobs

		release_group_private = create_test_release_group(apps=[create_test_app()], public=False)
		release_group_public = create_test_release_group(apps=[create_test_app()], public=True)
		bench = create_test_bench(group=release_group_public)

		for i in range(15):
			# Create 15 execution queue entries for new bench creation
			# Frist ten are public benches to ensure that they are not picked first due to lower priority
			frappe.get_doc(
				{
					"doctype": "New Bench Queue",
					"group": release_group_public.name if i < 10 else release_group_private.name,
					"payload": {
						"server": bench.server,
						"build": bench.build,
						"docker_image": "registry.frappe.cloud/production/frappe.cloud/mock-build",
						"group": release_group_public.name if i < 10 else release_group_private.name,
						"candidate": frappe.db.get_value(
							"Deploy Candidate Build", bench.build, "deploy_candidate"
						),
						"workers": 1,
						"staging": 0,
						"environment_variables": [],
						"mounts": [],
					},
				}
			).insert()

		# Since execution is done based on creation time, we want to make sure the order of entries in queue is as expected,
		# We want to make sure even though the creation time of public benches is earlier, private benches are picked first for execution due to higher priority
		self.assertListEqual(
			frappe.get_all("New Bench Queue", pluck="group", order_by="creation"),
			[release_group_public.name] * 10 + [release_group_private.name] * 5,
		)

		for i in range(3):
			# Since execution queue limit is 5, only 5 jobs should be picked up in each poll
			process_bench_queue()
			started_bench_execution = frappe.get_all("New Bench Queue", {"status": "Started"}, pluck="group")
			if i == 0:
				# Since there are only 5 private benches inserted at the end, only those should be picked up in the first round of execution
				self.assertEqual(
					all(group == release_group_private.name for group in started_bench_execution), True
				)

			self.assertEqual(len(started_bench_execution), 5 + (i * 5))


class TestServerLogName(FrappeTestCase):
	@patch("press.press.doctype.site.site.Agent")
	@patch("press.press.doctype.bench.bench.Agent")
	def test_a_log_name_that_is_not_a_file_name_is_refused(self, bench_agent, site_agent):
		from press.press.doctype.site.site import Site

		doc = frappe._dict(server="f1.example.com", bench="bench-0001", name="a.example.com")
		methods = (
			Site.get_server_log,
			Site.get_server_log_for_log_browser,
			Bench.get_server_log,
			Bench.get_server_log_for_log_browser,
		)
		names = ("../../b.example.com/x.log", "..", "a/b.log", "..%2fx.log", ".hidden", "", None, "x.log?y=1")
		for method in methods:
			for name in names:
				with (
					self.subTest(method=method.__qualname__, name=name),
					self.assertRaises(frappe.ValidationError),
				):
					method(doc, name)
		bench_agent.assert_not_called()
		site_agent.assert_not_called()

	@patch("press.press.doctype.site.site.Agent")
	@patch("press.press.doctype.bench.bench.Agent")
	def test_a_log_file_name_still_reaches_the_agent(self, bench_agent, site_agent):
		from press.press.doctype.site.site import Site

		doc = frappe._dict(server="f1.example.com", bench="bench-0001", name="a.example.com")
		for name in ("frappe.log", "worker.error.log.1", "monitor.json", "redis-cache.log"):
			Site.get_server_log(doc, name)
			Bench.get_server_log(doc, name)
		site_agent.return_value.get.assert_called_with(
			"benches/bench-0001/sites/a.example.com/logs/redis-cache.log"
		)
		bench_agent.return_value.get.assert_called_with("benches/a.example.com/logs/redis-cache.log")
