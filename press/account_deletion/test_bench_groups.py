# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, now_datetime

from press.account_deletion import schedule
from press.account_deletion.bench_groups import close_bench_group, get_bench_groups
from press.account_deletion.schedule import (
	get_deletion_requirements,
	schedule_deletion,
	start_scheduled_deletions,
)
from press.account_deletion.test_members import add_member, create_user
from press.press.doctype.account_deletion_request import account_deletion_request
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.bench.bench import (
	EMPTY_BENCH_COURTESY_DAYS,
	archive_obsolete_benches,
	archive_obsolete_benches_for_server,
)
from press.press.doctype.release_group.test_release_group import create_test_release_group
from press.press.doctype.site.test_site import create_test_bench, create_test_site
from press.press.doctype.team.test_team import create_test_team

DOCTYPE = "Account Deletion Request"


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
@patch("frappe.db.commit", new=Mock())
class TestBenchGroupsOfDeletedAccount(IntegrationTestCase):
	"""The deletion archives the bench groups that only the teams of the owner use."""

	def setUp(self):
		super().setUp()
		self.email = f"{frappe.generate_hash(length=10)}@example.com"
		self.team = create_test_team(email=self.email)
		self.group = self.create_group()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def create_group(self, **values):
		group = create_test_release_group([create_test_app()])
		group.db_set({"team": self.team.name, **values})
		return group

	def create_bench(self):
		bench = create_test_bench(group=self.group)
		# A bench with an unfinished job cannot be archived
		frappe.db.set_value("Agent Job", {"bench": bench.name}, "status", "Success")
		return bench

	def create_site(self, team: str, group=None):
		site = create_test_site(bench=create_test_bench(group=group or self.group).name)
		site.db_set("team", team)
		return site

	def is_enabled(self, group) -> bool:
		return bool(frappe.db.get_value("Release Group", group.name, "enabled"))

	def has_archive_job(self, bench) -> bool:
		return bool(frappe.db.exists("Agent Job", {"bench": bench.name, "job_type": "Archive Bench"}))

	def schedule_due_deletion(self) -> str:
		name = str(schedule_deletion(self.email).name)
		frappe.db.set_value(DOCTYPE, name, "delete_after", add_days(now_datetime(), -1))
		return name

	def run_hourly_job(self) -> Mock:
		with (
			patch.object(account_deletion_request, "enqueue_erasure") as enqueue,
			patch.object(frappe.db, "rollback"),
		):
			start_scheduled_deletions()
		return enqueue

	def test_due_deletion_archives_the_group_and_its_benches_and_then_starts(self):
		bench = self.create_bench()
		name = self.schedule_due_deletion()

		enqueue = self.run_hourly_job()

		self.assertFalse(self.is_enabled(self.group))
		self.assertTrue(self.has_archive_job(bench))
		enqueue.assert_called_once_with(name)

	def test_group_stays_during_the_grace_period_so_that_a_restore_brings_it_back(self):
		schedule_deletion(self.email)

		self.run_hourly_job()

		self.assertTrue(self.is_enabled(self.group))

	def test_group_waits_until_the_sites_are_archived(self):
		name = self.schedule_due_deletion()

		with patch.object(schedule, "archive_sites", return_value=False):
			enqueue = self.run_hourly_job()

		self.assertTrue(self.is_enabled(self.group))
		enqueue.assert_not_called()
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "status"), "Scheduled")

	def test_bench_that_cannot_be_archived_blocks_neither_the_deletion_nor_the_other_benches(self):
		failing_bench, other_bench = self.create_bench(), self.create_bench()
		failing_bench.db_set("last_archive_failure", now_datetime())
		name = self.schedule_due_deletion()

		enqueue = self.run_hourly_job()

		self.assertFalse(self.is_enabled(self.group))
		self.assertFalse(self.has_archive_job(failing_bench))
		self.assertTrue(self.has_archive_job(other_bench))
		enqueue.assert_called_once_with(name)

	def test_bench_of_a_closed_group_is_archived_by_the_hourly_bench_job(self):
		bench = self.create_bench()
		bench.db_set("creation", add_days(now_datetime(), -EMPTY_BENCH_COURTESY_DAYS - 1))
		close_bench_group(self.group.name)

		with patch.object(frappe, "enqueue") as enqueue:
			archive_obsolete_benches(self.group.name, bench.server)
		archive_obsolete_benches_for_server(enqueue.call_args.kwargs["benches"])

		self.assertTrue(self.has_archive_job(bench))

	def test_scheduled_version_upgrades_to_the_group_are_cancelled(self):
		upgrade = frappe.get_doc(
			{"doctype": "Version Upgrade", "destination_group": self.group.name, "status": "Scheduled"}
		)
		upgrade.db_insert()

		close_bench_group(self.group.name)

		self.assertEqual(frappe.db.get_value("Version Upgrade", upgrade.name, "status"), "Cancelled")

	def test_public_central_and_archived_groups_and_groups_of_other_teams_stay(self):
		self.create_group(public=1)
		self.create_group(central_bench=1)
		self.create_group(enabled=0)
		self.create_group(team=create_test_team().name)

		self.assertEqual(get_bench_groups([self.team.name]), [self.group.name])

	def test_group_with_a_site_of_another_team_stays_until_that_site_is_archived(self):
		site = self.create_site(create_test_team().name)
		self.assertEqual(get_bench_groups([self.team.name]), [])

		site.db_set("status", "Archived")
		self.assertEqual(get_bench_groups([self.team.name]), [self.group.name])

	def test_group_with_a_site_of_another_team_of_the_owner_is_archived(self):
		second_team = create_test_team(email=self.email)
		self.create_site(second_team.name)

		self.assertEqual(get_bench_groups([self.team.name, second_team.name]), [self.group.name])

	def test_totals_of_one_owned_team_count_its_sites_benches_and_members(self):
		self.create_site(self.team.name)
		self.create_site(self.team.name).db_set("status", "Archived")
		add_member(self.team, create_user())

		totals = get_deletion_requirements(self.email)["totals"]

		self.assertEqual(totals, {"teams": 1, "sites": 1, "benches": 1, "members": 1})

	def test_totals_of_several_owned_teams_count_a_shared_member_once(self):
		second_team = create_test_team(email=self.email)
		self.create_group(team=second_team.name)
		self.create_site(self.team.name)
		self.create_site(second_team.name)
		shared_member = create_user()
		for team in (self.team, second_team):
			add_member(team, shared_member)
		add_member(second_team, create_user())

		totals = get_deletion_requirements(self.email)["totals"]

		self.assertEqual(totals, {"teams": 2, "sites": 2, "benches": 2, "members": 2})

	def test_totals_leave_out_a_team_where_the_user_is_only_a_member(self):
		other_team = create_test_team()
		add_member(other_team, self.email)
		self.create_group(team=other_team.name)
		self.create_site(other_team.name, self.create_group(team=other_team.name))

		requirements = get_deletion_requirements(self.email)

		self.assertEqual([row["team"] for row in requirements["teams"]], [self.team.name])
		self.assertEqual(requirements["totals"], {"teams": 1, "sites": 0, "benches": 1, "members": 0})

	def test_totals_are_zero_for_a_user_who_owns_no_team(self):
		self.assertEqual(
			get_deletion_requirements(create_user()),
			{"teams": [], "totals": {"teams": 0, "sites": 0, "benches": 0, "members": 0}},
		)
