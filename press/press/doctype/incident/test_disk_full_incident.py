# Copyright (c) 2026, Frappe and Contributors
# See license.txt
from __future__ import annotations

import typing
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.alertmanager_webhook_log.alertmanager_webhook_log import AlertmanagerWebhookLog
from press.press.doctype.alertmanager_webhook_log.test_alertmanager_webhook_log import (
	create_test_alertmanager_webhook_log,
)
from press.press.doctype.incident.incident import (
	BUILD_SERVER_DISK_FULL_ALERT,
	DISK_FULL_ALERT,
	Incident,
	resolve_incidents,
)
from press.press.doctype.incident.test_incident import MockTwilioCallList, MockTwilioClient
from press.press.doctype.prometheus_alert_rule.test_prometheus_alert_rule import (
	create_test_prometheus_alert_rule,
)
from press.press.doctype.server.test_server import create_test_server
from press.press.doctype.team.test_team import create_test_press_admin_team
from press.utils.test import foreground_enqueue_doc

if typing.TYPE_CHECKING:
	from press.press.doctype.server.server import Server


def set_up_one_engineer_to_call():
	frappe.db.set_single_value("Press Settings", "twilio_account_sid", "test")
	frappe.db.set_single_value("Press Settings", "twilio_api_key_sid", "test")
	frappe.db.set_single_value("Press Settings", "twilio_api_key_secret", "test")
	frappe.db.set_single_value("Press Settings", "twilio_phone_number", "+911234567892")
	if frappe.db.exists("Incident Settings"):
		frappe.delete_doc("Incident Settings", "Incident Settings")
	frappe.get_doc(
		{
			"doctype": "Incident Settings",
			"users": [{"user": create_test_press_admin_team().user, "phone": "+911234567890"}],
		}
	).insert()


@patch(
	"press.press.doctype.alertmanager_webhook_log.alertmanager_webhook_log.enqueue_doc",
	new=foreground_enqueue_doc,
)
@patch.object(AlertmanagerWebhookLog, "react", new=Mock())
@patch("press.press.doctype.incident.incident.frappe.db.commit", new=Mock())
@patch("press.press.doctype.press_settings.press_settings.Client", new=MockTwilioClient)
@patch("press.press.doctype.incident.incident.enqueue_doc", new=foreground_enqueue_doc)
@patch("tenacity.nap.time", new=Mock())  # no sleep
class TestDiskFullIncident(FrappeTestCase):
	def setUp(self):
		super().setUp()
		set_up_one_engineer_to_call()
		self.rule = create_test_prometheus_alert_rule(name=DISK_FULL_ALERT)
		self.server: Server = create_test_server(public=True)

	def tearDown(self):
		frappe.db.rollback()

	def disk_full_alert(self, instance: str, status: str = "firing"):
		create_test_alertmanager_webhook_log(alert=self.rule, instance=instance, status=status)

	def incidents_on(self, server: str) -> list[str]:
		return frappe.get_all("Incident", {"server": server}, pluck="name")

	def make_call_due(self, incident: Incident):
		incident.db_set("status", "Confirmed")
		incident.db_set("creation", frappe.utils.add_to_date(frappe.utils.now(), hours=-1))

	def test_disk_full_alert_on_public_app_server_creates_disk_full_incident(self):
		self.disk_full_alert(self.server.name)

		incident = frappe.get_last_doc("Incident")
		self.assertEqual(
			(incident.server, incident.alert, incident.status, incident.subtype, incident.likely_cause),
			(self.server.name, DISK_FULL_ALERT, "Validating", "Disk full", "Disk is full"),
		)

	def test_disk_full_alert_on_database_server_creates_incident_on_the_public_app_server(self):
		self.disk_full_alert(self.server.database_server)
		self.assertEqual(len(self.incidents_on(self.server.name)), 1)

	def test_disk_full_alert_on_dedicated_server_creates_no_incident(self):
		dedicated = create_test_server(public=False)
		self.disk_full_alert(dedicated.name)
		self.assertEqual(self.incidents_on(dedicated.name), [])

	def test_repeated_disk_full_alert_creates_only_one_incident(self):
		self.disk_full_alert(self.server.name)
		self.disk_full_alert(self.server.name)
		self.assertEqual(len(self.incidents_on(self.server.name)), 1)

	def test_disk_full_alert_creates_no_incident_when_sites_down_incident_is_open_on_server(self):
		sites_down = create_test_prometheus_alert_rule().name
		with patch.object(Incident, "after_insert"):  # skip the Sites Down diagnosis
			frappe.get_doc({"doctype": "Incident", "alert": sites_down, "server": self.server.name}).insert()
		self.disk_full_alert(self.server.name)
		self.assertEqual(len(self.incidents_on(self.server.name)), 1)

	def test_disk_full_incident_confirms_without_checking_sites(self):
		self.disk_full_alert(self.server.name)
		incident = Incident("Incident", frappe.get_last_doc("Incident").name)

		with patch.object(Incident, "diagnose_sites_down") as diagnose_sites_down:
			incident.confirm()

		diagnose_sites_down.assert_not_called()
		self.assertEqual(incident.status, "Confirmed")
		self.assertFalse(incident.called_customer)

	def test_disk_full_incident_auto_resolves_when_disk_full_alert_resolves(self):
		self.disk_full_alert(self.server.name)
		self.disk_full_alert(self.server.name, status="resolved")

		resolve_incidents()

		self.assertEqual(frappe.get_last_doc("Incident").status, "Auto-Resolved")

	@patch(
		"press.press.doctype.incident.test_incident.MockTwilioCallList.create",
		wraps=MockTwilioCallList("completed").create,
	)
	def test_confirmed_disk_full_incident_calls_humans_while_disk_is_still_full(self, calls_create: Mock):
		self.disk_full_alert(self.server.name)
		incident = frappe.get_last_doc("Incident")
		self.make_call_due(incident)

		resolve_incidents()

		self.assertEqual(calls_create.call_count, 1)
		self.assertEqual(frappe.db.get_value("Incident", incident.name, "status"), "Acknowledged")

	@patch.object(Incident, "is_ongoing", new=True)
	@patch(
		"press.press.doctype.incident.test_incident.MockTwilioCallList.create",
		wraps=MockTwilioCallList("completed").create,
	)
	def test_sites_down_incident_with_full_disk_calls_humans_only_on_public_server(self, calls_create: Mock):
		sites_down = create_test_prometheus_alert_rule().name
		dedicated = create_test_server(public=False)
		for server in (self.server.name, dedicated.name):
			with patch.object(Incident, "after_insert"):  # skip the Sites Down diagnosis
				incident = frappe.get_doc(
					{"doctype": "Incident", "alert": sites_down, "server": server}
				).insert()
			incident.db_set("subtype", "Disk full")
			incident._call_humans()

		self.assertEqual(calls_create.call_count, 1)  # the public server only


@patch(
	"press.press.doctype.alertmanager_webhook_log.alertmanager_webhook_log.enqueue_doc",
	new=foreground_enqueue_doc,
)
@patch.object(AlertmanagerWebhookLog, "react", new=Mock())
@patch("press.press.doctype.incident.incident.frappe.db.commit", new=Mock())
@patch("press.press.doctype.press_settings.press_settings.Client", new=MockTwilioClient)
@patch("press.press.doctype.incident.incident.enqueue_doc", new=foreground_enqueue_doc)
@patch("tenacity.nap.time", new=Mock())  # no sleep
class TestBuildServerDiskFullIncident(FrappeTestCase):
	def setUp(self):
		super().setUp()
		set_up_one_engineer_to_call()
		self.rule = create_test_prometheus_alert_rule(name=BUILD_SERVER_DISK_FULL_ALERT)

	def tearDown(self):
		frappe.db.rollback()

	def alert(self, instance: str, status: str = "firing"):
		create_test_alertmanager_webhook_log(alert=self.rule, instance=instance, status=status)

	def test_alert_on_build_server_in_rotation_creates_incident(self):
		server = create_test_server(use_for_build=True).name
		self.alert(server)

		incident = frappe.get_last_doc("Incident")
		self.assertEqual(
			(incident.server, incident.status, incident.subject),
			(server, "Validating", f"Build server disk full: {server}"),
		)

	def test_alert_on_build_server_out_of_rotation_creates_no_incident(self):
		server = create_test_server(use_for_build=False).name
		self.alert(server)
		self.assertFalse(frappe.db.exists("Incident", {"server": server}))

	def test_incident_auto_resolves_when_alert_resolves(self):
		server = create_test_server(use_for_build=True).name
		self.alert(server)
		self.alert(server, status="resolved")

		resolve_incidents()

		self.assertEqual(frappe.db.get_value("Incident", {"server": server}, "status"), "Auto-Resolved")
