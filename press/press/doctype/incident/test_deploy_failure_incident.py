# Copyright (c) 2026, Frappe and Contributors
# See license.txt
from __future__ import annotations

from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.incident.incident import Incident, resolve_incidents
from press.press.doctype.incident.test_disk_full_incident import set_up_one_engineer_to_call
from press.press.doctype.incident.test_incident import MockTwilioCallList, MockTwilioClient
from press.press.doctype.server import server_monitoring
from press.press.doctype.server.server_monitoring import (
	FailureRate,
	_get_deploy_failure_rate,
	alert_on_failing_deploys,
	deploy_failure_subject,
)
from press.utils.test import foreground_enqueue_doc

INCIDENT_MODULE = "press.press.doctype.incident.incident"


def failing_rate(label: str) -> FailureRate:
	statuses = {f"{label}-{i}": "Failure" for i in range(30)}
	return _get_deploy_failure_rate(label, statuses, set(statuses), 0.25, 20, "link")


ALL_DEPLOYS = failing_rate("All deploys")
REGISTRY_DEPLOYS = failing_rate("Deploys that pull from registry1-nbg.frappe.cloud")


@patch.object(server_monitoring, "send_raven_message", new=Mock())
@patch(f"{INCIDENT_MODULE}.frappe.db.commit", new=Mock())
@patch("press.press.doctype.press_settings.press_settings.Client", new=MockTwilioClient)
@patch(f"{INCIDENT_MODULE}.enqueue_doc", new=foreground_enqueue_doc)
@patch("tenacity.nap.time", new=Mock())  # no sleep
class TestDeployFailureIncident(FrappeTestCase):
	def setUp(self):
		super().setUp()
		set_up_one_engineer_to_call()

	def tearDown(self):
		frappe.db.rollback()

	def alert(self, *rates: FailureRate):
		with patch.object(server_monitoring, "failing_deploy_rates", return_value=list(rates)):
			alert_on_failing_deploys()

	def incident(self, rate: FailureRate) -> Incident:
		return Incident("Incident", {"subject": deploy_failure_subject(rate)})

	def test_failing_deploys_open_one_incident_overall_and_one_per_registry(self):
		self.alert(ALL_DEPLOYS, REGISTRY_DEPLOYS)

		subjects = frappe.get_all("Incident", {"subject": ("like", "High failure rate: %")}, pluck="subject")
		self.assertCountEqual(
			subjects,
			[
				"High failure rate: All deploys",
				"High failure rate: Deploys that pull from registry1-nbg.frappe.cloud",
			],
		)

	def test_failing_deploys_are_alerted_in_the_deploy_alerts_channel(self):
		with patch.object(server_monitoring, "send_raven_message") as send_raven_message:
			self.alert(ALL_DEPLOYS)

		message, channel = send_raven_message.call_args[0]
		self.assertIn("All deploys", message)
		self.assertEqual(channel, "frappe-cloud-deploy-alerts")

	def test_deploys_still_failing_next_hour_open_no_second_incident(self):
		self.alert(REGISTRY_DEPLOYS)
		self.alert(REGISTRY_DEPLOYS)
		self.assertEqual(
			frappe.db.count("Incident", {"subject": deploy_failure_subject(REGISTRY_DEPLOYS)}), 1
		)

	def test_deploy_failure_incident_confirms_without_checking_sites(self):
		self.alert(ALL_DEPLOYS)
		incident = self.incident(ALL_DEPLOYS)

		with patch.object(Incident, "diagnose_sites_down") as diagnose_sites_down:
			incident.confirm()

		diagnose_sites_down.assert_not_called()
		self.assertEqual((incident.status, incident.called_customer), ("Confirmed", 0))

	@patch(f"{INCIDENT_MODULE}.failing_deploy_rates", new=Mock(return_value=[REGISTRY_DEPLOYS]))
	def test_incident_resolves_once_its_own_rate_recovers_while_the_other_stays_open(self):
		self.alert(ALL_DEPLOYS, REGISTRY_DEPLOYS)

		resolve_incidents()

		self.assertEqual(self.incident(ALL_DEPLOYS).status, "Auto-Resolved")
		self.assertEqual(self.incident(REGISTRY_DEPLOYS).status, "Validating")

	@patch(f"{INCIDENT_MODULE}.failing_deploy_rates", new=Mock(return_value=[ALL_DEPLOYS]))
	@patch(
		"press.press.doctype.incident.test_incident.MockTwilioCallList.create",
		wraps=MockTwilioCallList("completed").create,
	)
	def test_confirmed_deploy_failure_incident_calls_humans_while_deploys_still_fail(
		self, calls_create: Mock
	):
		self.alert(ALL_DEPLOYS)
		incident = self.incident(ALL_DEPLOYS)
		incident.db_set("status", "Confirmed")
		incident.db_set("creation", frappe.utils.add_to_date(frappe.utils.now(), hours=-1))

		resolve_incidents()

		self.assertEqual(calls_create.call_count, 1)
		self.assertEqual(self.incident(ALL_DEPLOYS).status, "Acknowledged")
