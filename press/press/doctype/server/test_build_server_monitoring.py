# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.server.build_server_monitoring import (
	STUCK_BUILD_MINIMUM_COUNT,
	STUCK_BUILD_MINUTES,
	STUCK_BUILD_WINDOW_HOURS,
	alert_on_stuck_build_servers,
)
from press.press.doctype.server.test_server import create_test_server


def create_test_build(
	server: str, status: str, started_minutes_ago: int, ended_minutes_ago: int | None = None
):
	"""Build row with only the columns the stuck build monitor reads."""
	now = frappe.utils.now_datetime()
	frappe.get_doc(
		{
			"doctype": "Deploy Candidate Build",
			"name": frappe.generate_hash(length=10),
			"build_server": server,
			"status": status,
			"build_start": frappe.utils.add_to_date(now, minutes=-started_minutes_ago),
			"build_end": None
			if ended_minutes_ago is None
			else frappe.utils.add_to_date(now, minutes=-ended_minutes_ago),
		}
	).db_insert()


def create_stuck_builds(server: str, count: int = STUCK_BUILD_MINIMUM_COUNT, minutes_ago: int = 0):
	for _ in range(count):
		create_test_build(server, "Running", minutes_ago or STUCK_BUILD_MINUTES + 10)


@patch("press.press.doctype.server.build_server_monitoring.send_raven_message")
class TestStuckBuildServers(FrappeTestCase):
	def setUp(self):
		frappe.db.set_value("Server", {"use_for_build": 1}, "use_for_build", 0)
		self.server = create_test_server(platform="x86_64", use_for_build=True).name

	def tearDown(self):
		frappe.db.rollback()

	def test_server_with_stuck_builds_and_no_recent_success_is_reported_with_count(self, send_raven_message):
		create_stuck_builds(self.server)

		alert_on_stuck_build_servers()

		message, channel = send_raven_message.call_args[0]
		self.assertEqual(channel, "frappe-cloud-deploy-alerts")
		line = next(line for line in message.splitlines() if self.server in line)
		self.assertIn(f"| {STUCK_BUILD_MINIMUM_COUNT} |", line)

	def test_server_that_finished_a_build_in_the_last_hour_is_not_reported(self, send_raven_message):
		create_stuck_builds(self.server)
		create_test_build(self.server, "Success", started_minutes_ago=20, ended_minutes_ago=5)

		alert_on_stuck_build_servers()

		send_raven_message.assert_not_called()

	def test_success_older_than_the_window_does_not_hide_stuck_builds(self, send_raven_message):
		create_stuck_builds(self.server)
		ended = STUCK_BUILD_MINUTES + 5
		create_test_build(self.server, "Success", started_minutes_ago=ended + 10, ended_minutes_ago=ended)

		alert_on_stuck_build_servers()

		send_raven_message.assert_called_once()

	def test_fewer_stuck_builds_than_the_minimum_are_not_reported(self, send_raven_message):
		create_stuck_builds(self.server, count=STUCK_BUILD_MINIMUM_COUNT - 1)

		alert_on_stuck_build_servers()

		send_raven_message.assert_not_called()

	def test_builds_younger_than_the_stuck_age_are_not_counted(self, send_raven_message):
		create_stuck_builds(self.server, minutes_ago=STUCK_BUILD_MINUTES - 10)

		alert_on_stuck_build_servers()

		send_raven_message.assert_not_called()

	def test_leftover_builds_older_than_the_window_are_not_counted(self, send_raven_message):
		create_stuck_builds(self.server, minutes_ago=(STUCK_BUILD_WINDOW_HOURS + 1) * 60)

		alert_on_stuck_build_servers()

		send_raven_message.assert_not_called()

	def test_server_taken_out_of_build_rotation_is_not_reported(self, send_raven_message):
		create_stuck_builds(self.server)
		frappe.db.set_value("Server", self.server, "use_for_build", 0)

		alert_on_stuck_build_servers()

		send_raven_message.assert_not_called()
