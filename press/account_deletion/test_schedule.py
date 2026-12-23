# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from functools import partial
from unittest.mock import Mock, patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, get_datetime, now_datetime

from press.account_deletion import owned_teams, schedule
from press.account_deletion.erasure import get_request
from press.account_deletion.schedule import (
	GRACE_PERIOD_DAYS,
	get_deletion_date,
	get_deletion_requirements,
	schedule_deletion,
	start_scheduled_deletions,
)
from press.api import account
from press.press.doctype.account_deletion_request import account_deletion_request
from press.press.doctype.site.site import ARCHIVE_AFTER_SUSPEND_DAYS, archive_suspended_sites
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.team.test_team import create_test_team

DOCTYPE = "Account Deletion Request"


@patch("frappe.db.commit", new=Mock())
class TestScheduledDeletion(IntegrationTestCase):
	"""The owner deletes their account in the dashboard, and can restore it during the grace period."""

	def setUp(self):
		super().setUp()
		self.email = f"{frappe.generate_hash(length=10)}@example.com"
		self.team = create_test_team(email=self.email)
		self.second_team = create_test_team(email=self.email)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def schedule(self) -> str:
		return str(schedule_deletion(self.email).name)

	def is_enabled(self, team) -> bool:
		return bool(frappe.db.get_value("Team", team.name, "enabled"))

	def make_due(self, name: str):
		frappe.db.set_value(DOCTYPE, name, "delete_after", add_days(now_datetime(), -1))

	def test_schedule_creates_a_scheduled_request_due_after_the_grace_period(self):
		name = self.schedule()

		request = get_request(name)
		self.assertEqual((request.status, request.verified_by), ("Scheduled", self.email))
		days = (get_datetime(request.delete_after) - now_datetime()).total_seconds() / 86400
		self.assertAlmostEqual(days, GRACE_PERIOD_DAYS, places=2)

	def test_grace_period_is_the_archive_period_of_suspended_sites(self):
		self.assertEqual(GRACE_PERIOD_DAYS, ARCHIVE_AFTER_SUSPEND_DAYS)

	@patch("frappe.db.rollback", new=Mock())
	def test_archive_of_suspended_sites_leaves_the_sites_of_a_scheduled_deletion(self):
		scheduled_site = self.create_site_due_for_archive(self.team.name)
		other_site = self.create_site_due_for_archive(create_test_team().name)
		self.schedule()

		archive_suspended_sites()

		self.assertEqual(frappe.db.get_value("Site", scheduled_site, "status"), "Suspended")
		self.assertEqual(frappe.db.get_value("Site", other_site, "status"), "Pending")

	def create_site_due_for_archive(self, team: str) -> str:
		site = create_test_site()
		suspended_at = add_days(now_datetime(), -ARCHIVE_AFTER_SUSPEND_DAYS - 1)
		site.db_set({"team": team, "status": "Suspended", "suspended_at": suspended_at})
		return str(site.name)

	def test_schedule_disables_every_team_that_the_owner_owns_and_keeps_the_user_enabled(self):
		self.schedule()

		self.assertFalse(self.is_enabled(self.team))
		self.assertFalse(self.is_enabled(self.second_team))
		self.assertEqual(frappe.db.get_value("User", self.email, "enabled"), 1)

	def test_schedule_is_refused_while_a_team_has_active_servers(self):
		with patch.object(schedule, "count_active", return_value=1):
			self.assertRaisesRegex(frappe.ValidationError, "has active servers", self.schedule)

		self.assertFalse(frappe.db.exists(DOCTYPE, {"email": self.email}))
		self.assertTrue(self.is_enabled(self.team))

	def test_schedule_is_refused_while_a_team_has_unpaid_invoices(self):
		with patch.object(schedule, "has_unpaid_invoices", return_value=True):
			self.assertRaisesRegex(frappe.ValidationError, "unpaid invoices", self.schedule)

		self.assertFalse(frappe.db.exists(DOCTYPE, {"email": self.email}))

	def test_schedule_is_refused_when_a_request_is_open_already(self):
		self.schedule()

		self.assertRaisesRegex(frappe.ValidationError, "is open for this email already", self.schedule)

	def test_boot_date_is_a_string_while_scheduled_and_none_after_restore(self):
		self.schedule()
		self.assertIsInstance(get_deletion_date(self.email), str)

		self.team.reload()
		self.team.enable_account()

		self.assertIsNone(get_deletion_date(self.email))

	def test_enabling_a_team_from_desk_deletes_the_scheduled_request(self):
		name = self.schedule()

		self.team.reload()
		self.team.enabled = 1
		self.team.save()

		self.assertFalse(frappe.db.exists(DOCTYPE, name))

	def test_restore_at_login_enables_every_team_and_deletes_the_request(self):
		name = self.schedule()

		frappe.set_user(self.email)
		restored = account.reactivate_account()

		self.assertIn(restored, (self.team.name, self.second_team.name))
		self.assertTrue(self.is_enabled(self.team))
		self.assertTrue(self.is_enabled(self.second_team))
		self.assertFalse(frappe.db.exists(DOCTYPE, name))

	def test_restore_leaves_a_team_disabled_that_was_disabled_before_the_schedule(self):
		frappe.db.set_value("Team", self.second_team.name, "enabled", 0)
		self.schedule()

		frappe.set_user(self.email)
		account.reactivate_account()

		self.assertTrue(self.is_enabled(self.team))
		self.assertFalse(self.is_enabled(self.second_team))

	def test_owner_of_only_a_child_team_of_a_partner_can_restore(self):
		frappe.db.set_value("Team", self.team.name, "parent_team", self.second_team.name)
		frappe.db.set_value("Team", self.second_team.name, "user", "Administrator")
		name = self.schedule()

		frappe.set_user(self.email)
		self.assertEqual(account.reactivate_account(), self.team.name)

		self.assertTrue(self.is_enabled(self.team))
		self.assertFalse(frappe.db.exists(DOCTYPE, name))

	def test_a_new_team_of_the_owner_does_not_cancel_the_deletion(self):
		name = self.schedule()

		create_test_team(email=self.email)

		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "status"), "Scheduled")

	def test_hourly_job_starts_a_due_deletion_and_leaves_one_that_is_not_due(self):
		due = self.schedule()
		self.make_due(due)
		other = create_test_team()
		not_due = str(schedule_deletion(str(other.user)).name)

		with patch.object(account_deletion_request, "enqueue_erasure") as enqueue:
			start_scheduled_deletions()

		enqueue.assert_called_once_with(due)
		self.assertEqual(frappe.db.get_value(DOCTYPE, due, "status"), "Confirmed")
		self.assertEqual(frappe.db.get_value(DOCTYPE, not_due, "status"), "Scheduled")
		self.assertEqual(frappe.db.get_value("User", self.email, "enabled"), 0)

	def test_hourly_job_archives_the_sites_and_waits_for_the_archives(self):
		name = self.schedule()
		self.make_due(name)
		sites = [frappe._dict(name="ready", status="Suspended"), frappe._dict(name="busy", status="Pending")]

		with (
			patch.object(schedule, "get_sites", return_value=sites),
			patch.object(schedule, "archive_site") as archive_site,
			patch.object(account_deletion_request, "enqueue_erasure") as enqueue,
		):
			start_scheduled_deletions()

		archive_site.assert_called_once_with("ready")
		enqueue.assert_not_called()
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "status"), "Scheduled")

	def test_restore_is_refused_after_the_deletion_date(self):
		name = self.schedule()
		self.make_due(name)

		frappe.set_user(self.email)
		self.assertRaisesRegex(frappe.ValidationError, "has started already", account.reactivate_account)

	def test_hourly_job_keeps_the_request_scheduled_when_a_server_came_back(self):
		name = self.schedule()
		self.make_due(name)

		# The job rolls back the failed start. Here that would also undo the uncommitted request.
		with (
			patch.object(owned_teams, "describe_active_resources", return_value="1 active server"),
			patch.object(account_deletion_request, "enqueue_erasure") as enqueue,
			patch.object(frappe.db, "rollback"),
		):
			start_scheduled_deletions()

		enqueue.assert_not_called()
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "status"), "Scheduled")
		self.assertTrue(frappe.db.exists("Error Log", {"reference_name": name}))

	def test_a_started_deletion_cannot_be_restored(self):
		name = self.schedule()
		self.make_due(name)
		with patch.object(account_deletion_request, "enqueue_erasure"):
			start_scheduled_deletions()

		self.team.reload()
		self.assertRaisesRegex(
			frappe.ValidationError, "Cannot enable a team marked for deletion", self.team.enable_account
		)

	def test_requirements_list_each_owned_team_with_its_blockers(self):
		with patch.object(schedule, "count_active", return_value=2):
			rows = get_deletion_requirements(self.email)["teams"]

		self.assertEqual({row["team"] for row in rows}, {self.team.name, self.second_team.name})
		self.assertEqual((rows[0]["servers"], rows[0]["unpaid_invoices"]), (2, False))


class TestScheduleAccountDeletionAPI(IntegrationTestCase):
	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_a_customer_deletes_and_restores_all_their_teams(self):
		team = create_test_team()
		second_team = create_test_team()
		second_team.db_set("user", team.user)
		site = create_test_site(team=second_team.name)
		frappe.db.set_value("User", team.user, "user_type", "Website User")
		frappe.clear_document_cache("User", team.user)
		frappe.set_user(str(team.user))

		with patch.object(account, "get_current_team", return_value=team):
			account.schedule_account_deletion()

		self.assertEqual(frappe.db.get_value(DOCTYPE, {"email": team.user}, "status"), "Scheduled")
		self.assertEqual(self.get_enabled(team, second_team), [0, 0])
		self.assertEqual(frappe.db.get_value("Site", site.name, "status"), "Suspended")

		account.reactivate_account()

		self.assertFalse(frappe.db.exists(DOCTYPE, {"email": team.user}))
		self.assertEqual(self.get_enabled(team, second_team), [1, 1])
		self.assertEqual(frappe.db.get_value("Site", site.name, "status"), "Active")
		self.assertEqual(frappe.session.user, team.user)

	def get_enabled(self, *teams) -> list[int]:
		return [frappe.db.get_value("Team", team.name, "enabled") for team in teams]

	def test_a_user_cannot_disable_or_delete_their_account_from_a_team_they_do_not_own(self):
		team = create_test_team()
		own_team = create_test_team()
		frappe.set_user(str(own_team.user))

		for action, call in (
			("disable", partial(account.disable_account, None)),
			("delete", account.schedule_account_deletion),
		):
			with self.subTest(action=action), patch.object(account, "get_current_team", return_value=team):
				self.assertRaisesRegex(
					frappe.ValidationError,
					f"You can only {action} your account from a team you own. Switch to your own team.",
					call,
				)

		self.assertEqual(self.get_enabled(team, own_team), [1, 1])
		self.assertFalse(frappe.db.exists(DOCTYPE, {"email": ("in", (team.user, own_team.user))}))
