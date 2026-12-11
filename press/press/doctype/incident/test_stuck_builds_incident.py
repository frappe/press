# Copyright (c) 2026, Frappe and Contributors
# See license.txt
from __future__ import annotations

from datetime import timedelta
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import now_datetime

from press.press.doctype.deploy_candidate.build_scheduler import (
	STUCK_BUILDS_SUBJECT,
	open_incident_for_stuck_builds,
)
from press.press.doctype.deploy_candidate.test_build_scheduler import insert_build
from press.press.doctype.incident.incident import Incident, resolve_incidents
from press.press.doctype.incident.test_disk_full_incident import set_up_one_engineer_to_call
from press.press.doctype.incident.test_incident import MockTwilioClient
from press.press.doctype.server.test_server import create_test_server
from press.utils.test import foreground_enqueue_doc

INCIDENT_MODULE = "press.press.doctype.incident.incident"


def minutes_ago(minutes: int):
	return now_datetime() - timedelta(minutes=minutes)


@patch(f"{INCIDENT_MODULE}.frappe.db.commit", new=Mock())
@patch("press.press.doctype.press_settings.press_settings.Client", new=MockTwilioClient)
@patch(f"{INCIDENT_MODULE}.enqueue_doc", new=foreground_enqueue_doc)
@patch("tenacity.nap.time", new=Mock())  # no sleep
class TestStuckBuildsIncident(FrappeTestCase):
	def setUp(self):
		super().setUp()
		set_up_one_engineer_to_call()
		frappe.db.set_single_value("Press Settings", "use_live_load_build_scheduler", 1)

	def tearDown(self):
		frappe.db.rollback()

	def incidents(self) -> int:
		return frappe.db.count("Incident", {"subject": STUCK_BUILDS_SUBJECT})

	def insert_not_started_build(self, minutes: int) -> str:
		build = insert_build(build_server=create_test_server(use_for_build=True).name)
		frappe.db.set_value(
			"Deploy Candidate Build", build, "modified", minutes_ago(minutes), update_modified=False
		)
		return build

	def test_build_without_a_server_for_15_minutes_opens_an_incident(self):
		insert_build(pending_start=minutes_ago(20))
		open_incident_for_stuck_builds()
		self.assertEqual(self.incidents(), 1)

	def test_build_given_a_server_but_not_started_for_5_minutes_opens_an_incident(self):
		self.insert_not_started_build(10)
		open_incident_for_stuck_builds()
		self.assertEqual(self.incidents(), 1)

	def test_builds_waiting_a_short_while_open_no_incident(self):
		insert_build(pending_start=minutes_ago(5))
		self.insert_not_started_build(1)
		open_incident_for_stuck_builds()
		self.assertEqual(self.incidents(), 0)

	def test_builds_older_than_the_stuck_build_check_window_open_no_incident(self):
		insert_build(pending_start=minutes_ago(5 * 60))
		open_incident_for_stuck_builds()
		self.assertEqual(self.incidents(), 0)

	def test_builds_still_stuck_open_no_second_incident(self):
		insert_build(pending_start=minutes_ago(20))
		open_incident_for_stuck_builds()
		open_incident_for_stuck_builds()
		self.assertEqual(self.incidents(), 1)

	def test_no_incident_when_the_scheduler_is_off(self):
		frappe.db.set_single_value("Press Settings", "use_live_load_build_scheduler", 0)
		insert_build(pending_start=minutes_ago(20))
		open_incident_for_stuck_builds()
		self.assertEqual(self.incidents(), 0)

	def test_incident_resolves_once_builds_move_again(self):
		build = insert_build(pending_start=minutes_ago(20))
		open_incident_for_stuck_builds()
		frappe.db.set_value("Deploy Candidate Build", build, "status", "Running")

		resolve_incidents()

		incident = Incident("Incident", {"subject": STUCK_BUILDS_SUBJECT})
		self.assertEqual(incident.status, "Auto-Resolved")

	def test_incident_confirms_without_checking_sites_or_calling_customers(self):
		insert_build(pending_start=minutes_ago(20))
		open_incident_for_stuck_builds()
		incident = Incident("Incident", {"subject": STUCK_BUILDS_SUBJECT})

		with patch.object(Incident, "diagnose_sites_down") as diagnose_sites_down:
			incident.confirm()

		diagnose_sites_down.assert_not_called()
		self.assertEqual((incident.status, incident.called_customer), ("Confirmed", 0))
