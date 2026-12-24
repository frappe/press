# Copyright (c) 2023, Frappe and Contributors
# See license.txt
from __future__ import annotations

import math
import typing
import zoneinfo
from contextlib import ExitStack, suppress
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import frappe
import frappe.utils
import requests
from frappe.tests.utils import FrappeTestCase
from hypothesis import given, settings
from hypothesis import strategies as st
from prometheus_api_client import PrometheusConnect
from twilio.base.exceptions import TwilioRestException

from press.agent import Agent
from press.incident_management.doctype.incident_investigator.test_incident_investigator import (
	get_mock_prometheus_client,
	make_custom_query_range_side_effect,
	mock_disk_usage,
	mock_system_load,
)
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.alertmanager_webhook_log.alertmanager_webhook_log import (
	AlertmanagerWebhookLog,
)
from press.press.doctype.alertmanager_webhook_log.test_alertmanager_webhook_log import (
	create_test_alertmanager_webhook_log,
)
from press.press.doctype.database_server.database_server import DatabaseServer
from press.press.doctype.incident.incident import (
	CALL_REPEAT_INTERVAL_NIGHT,
	CALL_THRESHOLD_SECONDS_NIGHT,
	CONFIRMATION_THRESHOLD_SECONDS_NIGHT,
	MAX_ASSIGNED_CALLS_BEFORE_DEFAULT_AT_NIGHT,
	MIN_FIRING_INSTANCES,
	MIN_FIRING_INSTANCES_FRACTION,
	Incident,
	get_wait_time_post_investigator_actions,
	resolve_incidents,
	validate_incidents,
)
from press.press.doctype.prometheus_alert_rule.test_prometheus_alert_rule import (
	create_test_prometheus_alert_rule,
)
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.team.test_team import create_test_press_admin_team
from press.utils.test import foreground_enqueue_doc

if typing.TYPE_CHECKING:
	from press.incident_management.doctype.incident_investigator.incident_investigator import (
		IncidentInvestigator,
	)


# TestIncident patches this property, so keep the real one
DOWN_BENCH = Incident.__dict__["down_bench"]


class MockTwilioCallInstance:
	def __init__(self, sid="test", status="queued"):
		self.sid = sid
		self.status = status

	def fetch(self):
		return self


class MockTwilioCallList:
	def __init__(self, status="queued", *args, **kwargs):
		self.status = status

	def create(self, *args, **kwargs):
		return MockTwilioCallInstance(status=self.status)


class MockTwilioMessageInstance:
	def __init__(self, *args, **kwargs):
		pass


class MockTwilioMessageList:
	def __init__(self, *args, **kwargs):
		pass

	def create(self, *args, **kwargs):
		return MockTwilioMessageInstance()


class MockTwilioClient:
	def __init__(self, *args, **kwargs):
		pass

	@property
	def calls(self):
		return MockTwilioCallList()

	@property
	def messages(self):
		return MockTwilioMessageList()


@st.composite
def get_total_and_firing_for_ongoing_incident(draw) -> tuple[int, int]:
	total = draw(st.integers(min_value=1, max_value=50))
	firing = draw(
		st.integers(
			min_value=min(
				MIN_FIRING_INSTANCES + 1, math.floor(MIN_FIRING_INSTANCES_FRACTION * total) + 1, total
			),
			max_value=total,
		)
	)
	return total, firing


@st.composite
def get_total_firing_and_resolved_for_resolved_incident(draw) -> tuple[int, int, int]:
	"""Generate a tuple of total and resolved instances such that incident is resolved."""
	total = draw(st.integers(min_value=1, max_value=50))
	firing = draw(
		st.integers(
			min_value=min(
				MIN_FIRING_INSTANCES + 1, math.floor(MIN_FIRING_INSTANCES_FRACTION * total) + 1, total
			),  # enough instances to trigger incident
			max_value=total,
		)
	)
	resolved = draw(
		st.integers(
			min_value=firing - min(MIN_FIRING_INSTANCES, math.floor(MIN_FIRING_INSTANCES_FRACTION * total)),
			max_value=firing,  # at least 1 firing and at most all firing instances should be resolved
		)
	)
	return total, firing, resolved


@patch(
	"press.press.doctype.alertmanager_webhook_log.alertmanager_webhook_log.enqueue_doc",
	new=foreground_enqueue_doc,
)
@patch.object(AlertmanagerWebhookLog, "react", new=Mock())
@patch("press.press.doctype.incident.incident.frappe.db.commit", new=Mock())
@patch.object(AgentJob, "enqueue_http_request", new=Mock())
@patch("press.press.doctype.site.site._change_dns_record", new=Mock())
@patch("press.press.doctype.press_settings.press_settings.Client", new=MockTwilioClient)
@patch("press.press.doctype.incident.incident.enqueue_doc", new=foreground_enqueue_doc)
@patch("tenacity.nap.time", new=Mock())  # no sleep
@patch.object(Incident, "sites_down", new=[])
@patch.object(Incident, "down_bench", new=[])
@patch.object(
	Incident, "monitor_server", Mock(get_sites_down_for_server=Mock(return_value=["test-site.frappe.cloud"]))
)
class TestIncident(FrappeTestCase):
	def setUp(self):
		super().setUp()

		self.from_ = "+911234567892"
		frappe.db.set_single_value("Press Settings", "twilio_account_sid", "test")
		frappe.db.set_single_value("Press Settings", "twilio_api_key_sid", "test")
		frappe.db.set_single_value("Press Settings", "twilio_api_key_secret", "test")
		frappe.db.set_single_value("Press Settings", "twilio_phone_number", self.from_)

		self._create_test_incident_settings()

	def tearDown(self):
		frappe.db.rollback()

	def _create_test_incident_settings(self):
		user1 = create_test_press_admin_team().user
		user2 = create_test_press_admin_team().user
		self.test_phno_1 = "+911234567890"
		self.test_phno_2 = "+911234567891"

		# Purge Incident Settings if exists
		if frappe.db.exists("Incident Settings"):
			frappe.delete_doc("Incident Settings", "Incident Settings")

		frappe.get_doc(
			{
				"doctype": "Incident Settings",
				"users": [
					{
						"user": user1,
						"phone": self.test_phno_1,
					},
					{
						"user": user2,
						"phone": self.test_phno_2,
					},
				],
			}
		).insert()

	@patch(
		"press.press.doctype.incident.test_incident.MockTwilioCallList.create",
		wraps=MockTwilioCallList("busy").create,
	)
	def test_incident_creation_places_phone_call_to_all_humans_in_incident_team_if_no_one_picks_up(
		self, mock_calls_create: Mock
	):
		frappe.get_doc(
			{
				"doctype": "Incident",
				"alertname": "Test Alert",
			}
		).insert().call_humans()
		self.assertEqual(mock_calls_create.call_count, 2)
		mock_calls_create.assert_any_call(
			from_=self.from_,
			to=self.test_phno_1,
			url="http://demo.twilio.com/docs/voice.xml",
		)
		mock_calls_create.assert_any_call(
			from_=self.from_,
			to=self.test_phno_2,
			url="http://demo.twilio.com/docs/voice.xml",
		)

	@patch(
		"press.press.doctype.incident.test_incident.MockTwilioCallList.create",
		wraps=MockTwilioCallList("completed").create,
	)
	def test_incident_calls_only_one_person_if_first_person_picks_up(self, mock_calls_create: Mock):
		frappe.get_doc(
			{
				"doctype": "Incident",
				"alertname": "Test Alert",
			}
		).insert().call_humans()
		self.assertEqual(mock_calls_create.call_count, 1)

	@patch(
		"press.press.doctype.incident.test_incident.MockTwilioCallList.create",
		wraps=MockTwilioCallList("completed").create,
	)
	def test_incident_calls_stop_for_in_progress_state(self, mock_calls_create):
		incident = frappe.get_doc(
			{
				"doctype": "Incident",
				"alertname": "Test Alert",
			}
		).insert()
		incident.call_humans()
		self.assertEqual(mock_calls_create.call_count, 1)
		incident.reload()
		self.assertEqual(len(incident.updates), 1)

	@patch(
		"press.press.doctype.incident.test_incident.MockTwilioCallList.create",
		wraps=MockTwilioCallList("ringing").create,
	)
	def test_incident_calls_next_person_after_retry_limit(self, mock_calls_create):
		frappe.get_doc(
			{
				"doctype": "Incident",
				"alertname": "Test Alert",
			}
		).insert().call_humans()
		self.assertEqual(mock_calls_create.call_count, 2)

	@patch("press.press.doctype.incident.incident.Incident.wait_for_pickup", new=Mock())
	def test_incident_gets_created_on_alert_that_meets_conditions(self):
		incident_count = frappe.db.count("Incident")
		create_test_alertmanager_webhook_log()
		self.assertEqual(frappe.db.count("Incident") - incident_count, 1)

	def test_incident_not_created_when_sites_very_less_than_scope_is_down(self):
		"""1 out of 3 sites on server down"""
		incident_count_before = frappe.db.count("Incident")
		site = create_test_site()
		create_test_site(server=site.server)
		create_test_site(server=site.server)
		create_test_alertmanager_webhook_log(site=site)
		self.assertEqual(frappe.db.count("Incident"), incident_count_before)

	def test_incident_created_when_sites_within_scope_is_down(self):
		"""3 out of 3 sites on server down"""
		incident_count_before = frappe.db.count("Incident")
		site = create_test_site()
		site2 = create_test_site(server=site.server)
		site3 = create_test_site(server=site.server)
		create_test_alertmanager_webhook_log(site=site)
		create_test_alertmanager_webhook_log(site=site2)
		create_test_alertmanager_webhook_log(site=site3)
		self.assertEqual(frappe.db.count("Incident") - incident_count_before, 1)

	def test_call_event_creates_acknowledgement_update(self):
		with patch.object(MockTwilioCallList, "create", new=MockTwilioCallList("completed").create):
			incident = frappe.get_doc(
				{
					"doctype": "Incident",
					"alertname": "Test Alert",
				}
			).insert()
			incident.call_humans()
			incident.reload()
			self.assertEqual(incident.status, "Acknowledged")
			self.assertEqual(len(incident.updates), 1)
		with patch.object(MockTwilioCallList, "create", new=MockTwilioCallList("no-answer").create):
			incident = frappe.get_doc(
				{
					"doctype": "Incident",
					"alertname": "Test Alert",
				}
			).insert()
			incident.call_humans()
			incident.reload()
			self.assertEqual(len(incident.updates), 2)

	@patch(
		"press.press.doctype.incident.test_incident.MockTwilioCallList.create",
		wraps=MockTwilioCallList("completed").create,
	)
	def test_global_phone_call_alerts_disabled_wont_create_phone_calls(self, mock_calls_create):
		frappe.db.set_single_value("Incident Settings", "phone_call_alerts", 0)
		frappe.get_doc(
			{
				"doctype": "Incident",
				"alertname": "Test Alert",
			}
		).insert().call_humans()
		mock_calls_create.assert_not_called()
		frappe.get_doc(
			{
				"doctype": "Incident",
				"alertname": "Test Alert",
				"phone_call": False,
			}
		).insert().call_humans()
		mock_calls_create.assert_not_called()
		frappe.db.set_single_value("Incident Settings", "phone_call_alerts", 1)
		frappe.get_doc(
			{
				"doctype": "Incident",
				"alertname": "Test Alert",
				"phone_call": False,
			}
		).insert().call_humans()
		mock_calls_create.assert_not_called()

	def test_duplicate_incidents_arent_created_for_same_alert(self):
		incident_count_before = frappe.db.count("Incident")
		site = create_test_site()
		site2 = create_test_site(server=site.server)
		create_test_alertmanager_webhook_log(site=site)
		create_test_alertmanager_webhook_log(site=site2)
		self.assertEqual(frappe.db.count("Incident") - 1, incident_count_before)
		site3 = create_test_site()  # new server
		create_test_alertmanager_webhook_log(site=site3)
		self.assertEqual(frappe.db.count("Incident") - 2, incident_count_before)

	@patch(
		"press.press.doctype.incident.test_incident.MockTwilioMessageList.create",
		wraps=MockTwilioMessageList().create,
	)
	def test_incident_creation_sends_text_message(self, mock_messages_create: Mock):
		frappe.get_doc(
			{
				"doctype": "Incident",
				"alertname": "Test Alert",
			}
		).insert()
		self.assertEqual(mock_messages_create.call_count, 2)

	def test_incident_gets_auto_resolved_when_resolved_alerts_fire(self):
		site = create_test_site()
		alert = create_test_prometheus_alert_rule()
		create_test_alertmanager_webhook_log(site=site, alert=alert, status="firing")
		incident = frappe.get_last_doc("Incident")
		self.assertEqual(incident.status, "Validating")
		create_test_alertmanager_webhook_log(site=site, alert=alert, status="resolved")
		resolve_incidents()
		incident.reload()
		self.assertEqual(incident.status, "Auto-Resolved")

	def test_is_enough_firing_is_true_for_ongoing_incident(self):
		# One alert for all examples: only the patched instance counts vary
		alert = create_test_alertmanager_webhook_log()

		@given(get_total_and_firing_for_ongoing_incident())
		@settings(max_examples=20, deadline=timedelta(seconds=5))
		def check(total_firing):
			total, firing = total_firing
			firing_instances = [0] * firing
			with (
				patch.object(AlertmanagerWebhookLog, "total_instances", new=total),
				patch.object(
					AlertmanagerWebhookLog,
					"past_alert_instances",
					new=lambda x, y: firing_instances,
				),
			):
				self.assertTrue(alert.is_enough_firing)

		check()

	def test_is_enough_firing_is_false_for_resolved_incident(self):
		# One alert for all examples: only the patched instance counts vary
		alert = create_test_alertmanager_webhook_log(status="resolved")

		@given(get_total_firing_and_resolved_for_resolved_incident())
		@settings(max_examples=20, deadline=timedelta(seconds=5))
		def check(total_firing_resolved):
			total, firing, resolved = total_firing_resolved
			firing_instances = set(range(firing))
			resolved_instances = set(range(resolved))

			with (
				patch.object(AlertmanagerWebhookLog, "total_instances", new=total),
				patch.object(
					AlertmanagerWebhookLog,
					"past_alert_instances",
					side_effect=[firing_instances, resolved_instances],
				),
			):
				self.assertFalse(alert.is_enough_firing)

		check()

	def test_incident_does_not_resolve_when_other_alerts_are_still_firing_but_does_when_less_than_required_sites_are_down(
		self,
	):
		site = create_test_site()
		site2 = create_test_site(server=site.server)
		site3 = create_test_site(server=site.server)
		alert = create_test_prometheus_alert_rule()

		create_test_alertmanager_webhook_log(site=site, alert=alert, status="firing")  # 33% sites down
		create_test_alertmanager_webhook_log(site=site2, alert=alert, status="firing")  # 66% sites down
		incident: Incident = frappe.get_last_doc("Incident")
		self.assertEqual(incident.status, "Validating")

		create_test_alertmanager_webhook_log(site=site3, status="firing")  # 3rd site down, nothing resolved
		resolve_incidents()
		incident.reload()
		self.assertEqual(incident.status, "Validating")

		create_test_alertmanager_webhook_log(site=site3, status="resolved")  # 66% sites down, 1 resolved
		resolve_incidents()
		incident.reload()
		self.assertEqual(incident.status, "Validating")

		create_test_alertmanager_webhook_log(
			site=site2, status="resolved"
		)  # 33% sites down, 2 resolved # minimum resolved
		resolve_incidents()
		incident.reload()
		self.assertEqual(incident.status, "Auto-Resolved")

	def test_threshold_field_is_checked_before_calling(self):
		create_test_alertmanager_webhook_log()
		incident = frappe.get_last_doc("Incident")
		incident.db_set("creation", frappe.utils.add_to_date(frappe.utils.now(), minutes=-1))
		validate_incidents()
		incident.reload()
		self.assertEqual(incident.status, "Validating")  # default min threshold is 5 mins
		incident.db_set("creation", frappe.utils.add_to_date(frappe.utils.now(), minutes=-17))
		validate_incidents()
		incident.reload()
		self.assertEqual(incident.status, "Confirmed")
		incident.db_set("status", "Validating")
		incident.db_set("creation", frappe.utils.add_to_date(frappe.utils.now(), minutes=-19))
		frappe.db.set_single_value("Incident Settings", "confirmation_threshold_day", str(21 * 60))
		frappe.db.set_single_value("Incident Settings", "confirmation_threshold_night", str(21 * 60))
		validate_incidents()
		incident.reload()
		self.assertEqual(incident.status, "Validating")

	def _create_incident_due_for_confirmation(self) -> Incident:
		create_test_alertmanager_webhook_log(site=create_test_site())
		incident: Incident = frappe.get_last_doc("Incident")
		incident.db_set("creation", frappe.utils.add_to_date(frappe.utils.now(), minutes=-17))
		return incident

	def test_incident_is_confirmed_when_monitor_server_reports_down_benches(self):
		incident = self._create_incident_due_for_confirmation()
		monitor_server = Mock(get_benches_down_for_server=Mock(return_value={"bench-0001"}))
		with (
			patch.object(Incident, "down_bench", new=property(DOWN_BENCH.func)),
			patch.object(Incident, "monitor_server", new=monitor_server),
			patch.object(Incident, "identify_affected_resource", new=Mock()),
			patch.object(Incident, "identify_problem", new=Mock()),
			patch.object(Incident, "take_grafana_screenshots", new=Mock()),
			patch.object(Incident, "add_bench_web_error_log") as add_log,
		):
			validate_incidents()
		add_log.assert_called_once_with("bench-0001")
		incident.reload()
		self.assertEqual(incident.status, "Confirmed")

	def test_down_bench_is_none_when_no_bench_is_down(self):
		incident = Mock(monitor_server=Mock(get_benches_down_for_server=Mock(return_value=set())))
		self.assertIsNone(DOWN_BENCH.func(incident))

	def test_incident_that_fails_to_confirm_does_not_stop_the_other_incidents(self):
		incidents = [self._create_incident_due_for_confirmation() for _ in range(2)]
		# The newest incident comes first in the run
		failing, other = incidents[1].name, incidents[0].name
		confirm = Incident.confirm

		def fail_for_one(incident):
			if incident.name == failing:
				raise frappe.LinkValidationError("Could not find Resource: None")
			confirm(incident)

		with (
			patch.object(Incident, "confirm", new=fail_for_one),
			patch("press.press.doctype.incident.incident.log_error") as log_error,
		):
			validate_incidents()
		log_error.assert_called_once_with(f"Error while confirming incident {failing}")
		self.assertEqual(frappe.db.get_value("Incident", failing, "status"), "Validating")
		self.assertEqual(frappe.db.get_value("Incident", other, "status"), "Confirmed")

	@patch(
		"press.press.doctype.incident.test_incident.MockTwilioCallList.create",
		wraps=MockTwilioCallList("completed").create,
	)
	def test_calls_repeated_for_acknowledged_incidents(self, mock_calls_create):
		create_test_alertmanager_webhook_log()
		incident = frappe.get_last_doc("Incident")
		investigator = frappe.get_last_doc("Incident Investigator")

		incident.db_set("status", "Acknowledged")
		resolve_incidents()
		mock_calls_create.assert_not_called()
		incident.reload()  # datetime conversion
		incident.db_set(
			"modified",
			incident.modified - timedelta(seconds=CALL_REPEAT_INTERVAL_NIGHT + 10),
			update_modified=False,
		)  # assume night interval is longer
		investigator.db_set(
			"status", "Completed"
		)  # Ensure calling only when investigator has completed status
		resolve_incidents()
		mock_calls_create.assert_called_once()

	@patch(
		"press.press.doctype.incident.test_incident.MockTwilioCallList.create",
		wraps=MockTwilioCallList("completed").create,
	)
	@patch(
		"press.incident_management.doctype.incident_investigator.incident_investigator.frappe.enqueue_doc",
		new=Mock(),
	)
	def test_no_calls_before_investigator_actions(self, mock_calls_create):
		create_test_alertmanager_webhook_log()
		incident = frappe.get_last_doc("Incident")
		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")

		incident.db_set("status", "Acknowledged")
		resolve_incidents()
		mock_calls_create.assert_not_called()
		incident.reload()  # datetime conversion
		incident.db_set(
			"modified",
			incident.modified - timedelta(seconds=CALL_REPEAT_INTERVAL_NIGHT + 10),
			update_modified=False,
		)  # assume night interval is longer
		mock_calls_create.reset_mock()  # reset mock to ensure we are only checking for calls after this point
		resolve_incidents()

		mock_calls_create.assert_not_called()  # No calls since investigator hasn't completed investigation
		investigator.db_set("status", "Completed")
		self.assertEqual(investigator.action_steps, [])  # Ensure the steps are empty
		resolve_incidents()

		mock_calls_create.assert_called_once()  # Now calls should happen since investigator has completed investigation

	@patch.object(PrometheusConnect, "get_current_metric_value", mock_disk_usage(is_high=False))
	@patch.object(PrometheusConnect, "custom_query_range", make_custom_query_range_side_effect(is_high=True))
	@patch.object(PrometheusConnect, "get_metric_range_data", mock_system_load(is_high=True))
	@patch(
		"press.incident_management.doctype.incident_investigator.incident_investigator.get_prometheus_client",
		get_mock_prometheus_client,
	)
	@patch(
		"press.press.doctype.incident.test_incident.MockTwilioCallList.create",
		wraps=MockTwilioCallList("completed").create,
	)
	@patch(
		"press.incident_management.doctype.incident_investigator.incident_investigator.frappe.enqueue_doc",
		foreground_enqueue_doc,
	)
	def test_investigation_actions_must_be_completed_before_repeating_calls(self, mock_calls_create):
		create_test_alertmanager_webhook_log()
		incident = frappe.get_last_doc("Incident")
		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")

		incident.db_set("status", "Acknowledged")
		resolve_incidents()
		incident.reload()  # datetime conversion
		incident.db_set(
			"modified",
			incident.modified - timedelta(seconds=CALL_REPEAT_INTERVAL_NIGHT + 10),
			update_modified=False,
		)  # assume night interval is longer
		resolve_incidents()

		investigator.db_set("status", "Completed")

		self.assertEqual(
			len(investigator.action_steps), 7
		)  # Since `execute_incident_action` is not enabled we won't add pattern detector step
		resolve_incidents()

		mock_calls_create.assert_not_called()  # Calls should not happen since we haven't waited enough for the action steps to show results
		investigator.reload()  # datetime conversion
		investigator.db_set(
			"modified",
			investigator.modified - timedelta(seconds=get_wait_time_post_investigator_actions()),
			update_modified=False,
		)

		resolve_incidents()
		mock_calls_create.assert_called_once()  # Now calls should happen since investigation actions have had enough time to show results

	@patch.object(PrometheusConnect, "get_current_metric_value", mock_disk_usage(is_high=False))
	@patch.object(PrometheusConnect, "custom_query_range", make_custom_query_range_side_effect(is_high=True))
	@patch.object(PrometheusConnect, "get_metric_range_data", mock_system_load(is_high=True))
	@patch(
		"press.incident_management.doctype.incident_investigator.incident_investigator.get_prometheus_client",
		get_mock_prometheus_client,
	)
	@patch(
		"press.press.doctype.incident.test_incident.MockTwilioCallList.create",
		wraps=MockTwilioCallList("completed").create,
	)
	@patch(
		"press.incident_management.doctype.incident_investigator.incident_investigator.frappe.enqueue_doc",
		foreground_enqueue_doc,
	)
	def test_humans_are_called_without_the_post_action_wait_when_mariadb_did_not_come_back(
		self, mock_calls_create
	):
		create_test_alertmanager_webhook_log()
		incident = frappe.get_last_doc("Incident")
		investigator: IncidentInvestigator = frappe.get_last_doc("Incident Investigator")

		incident.db_set("status", "Acknowledged")
		incident.reload()  # datetime conversion
		incident.db_set(
			"modified",
			incident.modified - timedelta(seconds=CALL_REPEAT_INTERVAL_NIGHT + 10),
			update_modified=False,
		)
		investigator.db_set("status", "Completed")  # modified is now, so the post-action wait is not over
		wait_step = next(s for s in investigator.action_steps if s.method_name == "wait_for_database")
		wait_step.db_set("status", "Failure")

		resolve_incidents()
		mock_calls_create.assert_called_once()

	def test_wait_time_post_investigator_actions_uses_the_night_value_at_night(self):
		frappe.db.set_single_value("Incident Settings", "wait_time_post_investigator_actions", 300)
		frappe.db.set_single_value("Incident Settings", "wait_time_post_investigator_actions_night", 900)

		with patch("frappe.utils.now_datetime", return_value=datetime(2026, 11, 2, 12, 0)):
			self.assertEqual(get_wait_time_post_investigator_actions(), 300)
		with patch("frappe.utils.now_datetime", return_value=datetime(2026, 11, 2, 2, 0)):
			self.assertEqual(get_wait_time_post_investigator_actions(), 900)

	def test_wait_time_post_investigator_actions_at_night_falls_back_to_the_day_value(self):
		frappe.db.set_single_value("Incident Settings", "wait_time_post_investigator_actions", 300)
		frappe.db.set_single_value("Incident Settings", "wait_time_post_investigator_actions_night", 0)

		with patch("frappe.utils.now_datetime", return_value=datetime(2026, 11, 2, 2, 0)):
			self.assertEqual(get_wait_time_post_investigator_actions(), 300)

	def test_repeat_call_calls_acknowledging_person_first(self):
		create_test_alertmanager_webhook_log(
			creation=frappe.utils.add_to_date(
				frappe.utils.now(), minutes=-CONFIRMATION_THRESHOLD_SECONDS_NIGHT
			)
		)
		incident = frappe.get_last_doc("Incident")
		investigator = frappe.get_last_doc("Incident Investigator")
		investigator.db_set("status", "Completed")

		incident.db_set("status", "Confirmed")
		incident.db_set(
			"creation",
			incident.creation
			- timedelta(seconds=CONFIRMATION_THRESHOLD_SECONDS_NIGHT + CALL_THRESHOLD_SECONDS_NIGHT + 10),
		)

		with patch(
			"press.press.doctype.incident.test_incident.MockTwilioCallList.create",
			side_effect=[
				MockTwilioCallList("busy").create(),
				MockTwilioCallList("completed").create(),
			],
		):
			resolve_incidents()  # second guy picks up

		incident.reload()
		incident.db_set(
			"modified",
			incident.modified - timedelta(seconds=CALL_REPEAT_INTERVAL_NIGHT + 10),
			update_modified=False,
		)
		with patch(
			"press.press.doctype.incident.test_incident.MockTwilioCallList.create",
			wraps=MockTwilioCallList("completed").create,
		) as mock_calls_create:
			resolve_incidents()
			mock_calls_create.assert_called_with(
				to=self.test_phno_2, from_=self.from_, url="http://demo.twilio.com/docs/voice.xml"
			)

	# --- Night shift ordering tests ---

	def _add_night_shifts(self, entries: list[tuple[str, str]]):
		"""Add night shift rows to Incident Settings and clear doc cache."""
		settings = frappe.get_doc("Incident Settings", "Incident Settings")
		for user, day in entries:
			settings.append("night_shifts", {"user": user, "day": day})
		settings.save()

	def _get_humans_at(self, incident: "Incident", mock_dt):
		with (
			patch("frappe.utils.now_datetime", return_value=mock_dt),
			patch(
				"press.press.doctype.incident.incident.frappe.get_cached_doc",
				side_effect=frappe.get_doc,
			),
		):
			return incident.get_humans()

	def test_night_shift_users_used_during_night_hours(self):
		"""Night shift users replace default users when a shift is defined for today."""
		settings = frappe.get_doc("Incident Settings", "Incident Settings")
		night_user = settings.users[0].user
		self._add_night_shifts([(night_user, "Friday")])

		incident = frappe.get_doc({"doctype": "Incident", "alertname": "Test"}).insert()

		friday_2am = datetime(2024, 1, 5, 2, 0)  # Friday, outside DAY_HOURS
		humans = self._get_humans_at(incident, friday_2am)

		self.assertEqual(len(humans), 1)
		self.assertEqual(humans[0].user, night_user)

	def test_night_shift_round_robin_puts_next_user_first_on_repeat_call(self):
		"""On repeat night call, user after acknowledged_by is first (round-robin)."""
		settings = frappe.get_doc("Incident Settings", "Incident Settings")
		user1 = settings.users[0].user
		user2 = settings.users[1].user
		self._add_night_shifts([(user1, "Friday"), (user2, "Friday")])

		incident = frappe.get_doc({"doctype": "Incident", "alertname": "Test"}).insert()
		incident.db_set("status", "Acknowledged")
		incident.db_set("acknowledged_by", user1)
		incident.reload()

		friday_2am = datetime(2024, 1, 5, 2, 0)
		humans = self._get_humans_at(incident, friday_2am)

		self.assertEqual(humans[0].user, user2)

	def test_night_shift_round_robin_wraps_around(self):
		"""Round-robin wraps: last user acknowledged → first user goes to end, second is first."""
		settings = frappe.get_doc("Incident Settings", "Incident Settings")
		user1 = settings.users[0].user
		user2 = settings.users[1].user
		self._add_night_shifts([(user1, "Friday"), (user2, "Friday")])

		incident = frappe.get_doc({"doctype": "Incident", "alertname": "Test"}).insert()
		incident.db_set("status", "Acknowledged")
		incident.db_set("acknowledged_by", user2)
		incident.reload()

		friday_2am = datetime(2024, 1, 5, 2, 0)
		humans = self._get_humans_at(incident, friday_2am)

		self.assertEqual(humans[0].user, user1)

	def test_night_shift_falls_back_to_default_when_no_shift_for_today(self):
		"""Falls back to all default users when no shift defined for current day."""
		settings = frappe.get_doc("Incident Settings", "Incident Settings")
		self._add_night_shifts([(settings.users[0].user, "Saturday")])  # Saturday only

		incident = frappe.get_doc({"doctype": "Incident", "alertname": "Test"}).insert()

		friday_2am = datetime(2024, 1, 5, 2, 0)  # Friday — no shift defined
		humans = self._get_humans_at(incident, friday_2am)

		self.assertEqual(len(humans), 2)

	def test_night_shift_ignored_during_day_hours(self):
		"""Night shift is not applied during DAY_HOURS even if shift exists for today."""
		settings = frappe.get_doc("Incident Settings", "Incident Settings")
		self._add_night_shifts([(settings.users[0].user, "Friday")])

		incident = frappe.get_doc({"doctype": "Incident", "alertname": "Test"}).insert()

		friday_10am = datetime(2024, 1, 5, 10, 0)  # Friday, inside DAY_HOURS
		humans = self._get_humans_at(incident, friday_10am)

		self.assertEqual(len(humans), 2)

	def test_night_shift_falls_back_when_shift_user_not_in_main_users_list(self):
		"""Falls back to default users when night shift user has no phone (not in users table)."""
		orphan_user = create_test_press_admin_team().user
		self._add_night_shifts([(orphan_user, "Friday")])

		incident = frappe.get_doc({"doctype": "Incident", "alertname": "Test"}).insert()

		friday_2am = datetime(2024, 1, 5, 2, 0)
		humans = self._get_humans_at(incident, friday_2am)

		self.assertEqual(len(humans), 2)  # both default users

	def test_night_shift_falls_back_to_default_after_call_limit_exceeded(self):
		"""Falls back to default users once MAX_ASSIGNED_CALLS_BEFORE_DEFAULT_AT_NIGHT attempts are exhausted."""
		settings = frappe.get_doc("Incident Settings", "Incident Settings")
		night_user = settings.users[0].user
		self._add_night_shifts([(night_user, "Friday")])

		incident = frappe.get_doc({"doctype": "Incident", "alertname": "Test"}).insert()

		friday_2am = datetime(2024, 1, 5, 2, 0)
		fake_updates = [Mock()] * MAX_ASSIGNED_CALLS_BEFORE_DEFAULT_AT_NIGHT
		with (
			patch("frappe.utils.now_datetime", return_value=friday_2am),
			patch(
				"press.press.doctype.incident.incident.frappe.get_cached_doc",
				side_effect=frappe.get_doc,
			),
			patch.object(incident, "updates", fake_updates),
		):
			humans = incident.get_humans()

		self.assertEqual(len(humans), 2)  # fallback to all default users

	@patch("press.press.doctype.incident.incident.send_raven_message")
	def test_raven_message_is_sent_when_unable_to_reach_twilio(self, mock_send_raven_message):
		create_test_alertmanager_webhook_log()
		incident = frappe.get_last_doc("Incident")
		with (
			patch.object(MockTwilioCallList, "create", side_effect=TwilioRestException("test", 500)),
			suppress(TwilioRestException),
		):
			incident.call_humans()
		mock_send_raven_message.assert_called_once()

	@patch(
		"press.press.doctype.incident.test_incident.MockTwilioCallList.create",
		wraps=MockTwilioCallList("completed").create,
	)
	def test_no_calls_when_sites_recover_before_call(self, mock_calls_create):
		incident = frappe.get_doc({"doctype": "Incident", "alertname": "Test Alert"}).insert()
		incident.db_set("status", "Confirmed")

		mock_monitor = Mock()
		mock_monitor.get_sites_down_for_server.return_value = []

		with patch.object(Incident, "monitor_server", mock_monitor):
			incident.call_humans()

		mock_calls_create.assert_not_called()
		incident.reload()
		self.assertEqual(incident.status, "Resolved")

	def get_5_min_load_avg_prometheus_response(self, load_avg: float):
		return {
			"datasets": [
				{
					"name": {
						"__name__": "node_load5",
						"cluster": "Default",
						"instance": "n1.local.frappe.dev",
						"job": "node",
					},
					"values": [load_avg],
				}
			],
			"labels": [
				datetime(2025, 1, 17, 12, 40, 41, 241000, tzinfo=zoneinfo.ZoneInfo(key="Asia/Kolkata")),
			],
		}

	def test_high_load_avg_on_resource_makes_it_affected(self):
		create_test_alertmanager_webhook_log()
		incident: Incident = frappe.get_last_doc("Incident")
		with patch(
			"press.press.doctype.incident.incident.prometheus_query",
			side_effect=[
				self.get_5_min_load_avg_prometheus_response(2.0),
				self.get_5_min_load_avg_prometheus_response(32.0),
				self.get_5_min_load_avg_prometheus_response(2.0),
			],
		):
			incident.identify_affected_resource()
		self.assertEqual(incident.resource, incident.server)
		self.assertEqual(incident.resource_type, "Server")

	def test_no_response_from_monitor_on_resource_makes_it_affected(self):
		create_test_alertmanager_webhook_log()
		incident: Incident = frappe.get_last_doc("Incident")
		incident.identify_affected_resource()
		self.assertEqual(
			incident.resource, frappe.get_value("Server", incident.server, "database_server")
		)  # database is checked first because history
		self.assertEqual(incident.resource_type, "Database Server")

	def sample_site_returns_500(self, down_site: str) -> ExitStack:
		stack = ExitStack()
		stack.enter_context(patch.object(Incident, "sites_down", new=[down_site]))
		stack.enter_context(
			patch(
				"press.press.doctype.incident.incident.requests.get",
				return_value=Mock(status_code=500, reason="Internal Server Error"),
			)
		)
		stack.enter_context(patch.object(DatabaseServer, "is_disk_full", return_value=False))
		stack.enter_context(
			patch.object(Incident, "take_grafana_screenshots", lambda self: self.add_description("<img>"))
		)
		return stack

	def test_500_from_sample_site_puts_web_error_log_of_its_bench_in_description_before_screenshots(self):
		site = create_test_site()
		create_test_alertmanager_webhook_log(site=site)
		incident: Incident = frappe.get_last_doc("Incident")
		incident.description = ""
		error = "ModuleNotFoundError: No module named 'missing_app' <frozen importlib>"
		with (
			self.sample_site_returns_500(site.name),
			patch.object(Agent, "raw_request", return_value={"web.error.log": error}) as raw_request,
		):
			incident.diagnose_sites_down()
		self.assertIn("lines=100", raw_request.call_args.args[1])
		self.assertIn(f"web.error.log for bench {site.bench}", incident.description)
		self.assertIn("&lt;frozen importlib&gt;", incident.description)
		self.assertLess(incident.description.index("missing_app"), incident.description.index("<img>"))

	def test_500_on_a_down_bench_puts_its_web_error_log_in_description_only_once(self):
		site = create_test_site()
		create_test_alertmanager_webhook_log(site=site)
		incident: Incident = frappe.get_last_doc("Incident")
		with (
			self.sample_site_returns_500(site.name),
			patch.object(Incident, "down_bench", new=site.bench),
			patch.object(Agent, "raw_request", return_value={"web.error.log": "Traceback"}) as raw_request,
		):
			incident.diagnose_sites_down()
		self.assertEqual(raw_request.call_count, 1)
		self.assertEqual(incident.description.count(f"web.error.log for bench {site.bench}"), 1)

	def test_web_error_log_timeout_does_not_block_agent_requests_to_the_server(self):
		site = create_test_site()
		create_test_alertmanager_webhook_log(site=site)
		incident: Incident = frappe.get_last_doc("Incident")
		with (
			self.sample_site_returns_500(site.name),
			patch("press.agent.requests.request", side_effect=requests.Timeout("read timed out")) as request,
		):
			incident.diagnose_sites_down()
		request.assert_called_once()
		self.assertIn("Error fetching web.error.log: read timed out", incident.description)
		self.assertFalse(frappe.db.exists("Agent Request Failure", {"server": site.server}))

	def test_500_from_site_without_a_record_still_confirms_incident_with_fetch_error_in_description(self):
		create_test_alertmanager_webhook_log()
		incident: Incident = frappe.get_last_doc("Incident")
		with self.sample_site_returns_500("no-such-site.frappe.cloud"):
			incident.confirm()
		incident.reload()
		self.assertEqual(incident.status, "Confirmed")
		self.assertIn("Error fetching web.error.log", incident.description)
		self.assertIn("<img>", incident.description)

	def get_incident_logs(self, incident: Incident, reason: str) -> list[str]:
		return frappe.get_all(
			"Server Activity",
			{
				"action": "Incident",
				"reason": reason,
				"document_name": ("in", [incident.server, incident.database_server]),
			},
			pluck="name",
		)

	def test_confirmation_of_incident_is_logged_on_server(self):
		create_test_alertmanager_webhook_log()
		incident: Incident = frappe.get_last_doc("Incident")

		incident.status = "Confirmed"
		incident.save()

		self.assertEqual(len(self.get_incident_logs(incident, "Sites Down reported")), 1)

	@patch(
		"press.press.doctype.incident.test_incident.MockTwilioCallList.create",
		wraps=MockTwilioCallList("busy").create,
	)  # nobody picks up, so the incident stays Confirmed and humans are called on every run
	def test_repeated_scheduler_runs_do_not_log_the_same_incident_again(self, mock_calls_create):
		create_test_alertmanager_webhook_log()
		incident: Incident = frappe.get_last_doc("Incident")
		investigator = frappe.get_last_doc("Incident Investigator")
		investigator.db_set("status", "Completed")

		incident.status = "Confirmed"
		incident.save()
		incident.db_set(
			"creation",
			incident.creation
			- timedelta(seconds=CONFIRMATION_THRESHOLD_SECONDS_NIGHT + CALL_THRESHOLD_SECONDS_NIGHT + 10),
		)  # time to call for help; humans get called on every run from now on

		resolve_incidents()
		resolve_incidents()

		incident.reload()
		self.assertEqual(incident.status, "Confirmed")
		self.assertEqual(len(self.get_incident_logs(incident, "Sites Down reported")), 1)

	def test_resolution_of_confirmed_incident_is_logged_on_server_once(self):
		create_test_alertmanager_webhook_log()
		incident: Incident = frappe.get_last_doc("Incident")

		incident.status = "Confirmed"
		incident.save()
		incident.resolve()

		self.assertEqual(incident.status, "Resolved")
		self.assertEqual(len(self.get_incident_logs(incident, "Sites Down resolved")), 1)

	def test_reopened_incident_is_not_logged_on_server_again(self):
		create_test_alertmanager_webhook_log()
		incident: Incident = frappe.get_last_doc("Incident")

		incident.status = "Confirmed"
		incident.save()
		incident.resolve()

		incident.status = "Confirmed"  # reopened by hand because the sites went down again
		incident.save()
		incident.resolve()

		self.assertEqual(len(self.get_incident_logs(incident, "Sites Down reported")), 1)
		self.assertEqual(len(self.get_incident_logs(incident, "Sites Down resolved")), 1)

	def test_incident_that_was_never_confirmed_is_not_logged_on_server(self):
		site = create_test_site()
		alert = create_test_prometheus_alert_rule()
		create_test_alertmanager_webhook_log(site=site, alert=alert, status="firing")
		incident: Incident = frappe.get_last_doc("Incident")

		create_test_alertmanager_webhook_log(site=site, alert=alert, status="resolved")
		resolve_incidents()

		incident.reload()
		self.assertEqual(incident.status, "Auto-Resolved")
		self.assertEqual(self.get_incident_logs(incident, "Sites Down resolved"), [])
		self.assertEqual(self.get_incident_logs(incident, "Sites Down reported"), [])

	def test_ignoring_incident_without_a_reason_is_rejected(self):
		create_test_alertmanager_webhook_log()
		incident: Incident = frappe.get_last_doc("Incident")

		with self.assertRaisesRegex(
			frappe.ValidationError, "Please give a reason for ignoring this incident."
		):
			incident.ignore("   ")
		self.assertFalse(frappe.db.get_value("Incident", incident.name, "ignored"))

	def test_stop_ignoring_clears_ignore_and_comments_the_reason(self):
		create_test_alertmanager_webhook_log()
		incident: Incident = frappe.get_last_doc("Incident")
		incident.ignore("Customer stopped their own benches")

		incident.stop_ignoring("Benches are running again but sites are still down")

		ignored, ignore_reason = frappe.db.get_value("Incident", incident.name, ["ignored", "ignore_reason"])
		self.assertFalse(ignored)
		self.assertIsNone(ignore_reason)
		self.assertTrue(
			frappe.db.exists(
				"Comment",
				{
					"reference_name": incident.name,
					"content": "Stopped ignoring incident: Benches are running again but sites are still down",
				},
			)
		)

	def test_stop_ignoring_without_a_reason_is_rejected(self):
		create_test_alertmanager_webhook_log()
		incident: Incident = frappe.get_last_doc("Incident")
		incident.ignore("Customer stopped their own benches")

		with self.assertRaisesRegex(
			frappe.ValidationError, "Please give a reason for no longer ignoring this incident."
		):
			incident.stop_ignoring("  ")
		self.assertTrue(frappe.db.get_value("Incident", incident.name, "ignored"))

	def test_stop_ignoring_an_incident_that_is_not_ignored_is_rejected(self):
		create_test_alertmanager_webhook_log()
		incident: Incident = frappe.get_last_doc("Incident")

		with self.assertRaisesRegex(frappe.ValidationError, "This incident is not being ignored."):
			incident.stop_ignoring("Calls should resume")

	def test_ignored_incident_keeps_new_incidents_from_opening_while_alert_fires(self):
		site = create_test_site()
		create_test_alertmanager_webhook_log(site=site)
		incident: Incident = frappe.get_last_doc("Incident")
		incident.ignore("Customer stopped their own benches")
		incident_count = frappe.db.count("Incident")

		create_test_alertmanager_webhook_log(site=site)
		self.assertEqual(frappe.db.count("Incident"), incident_count)

	@patch(
		"press.press.doctype.incident.test_incident.MockTwilioCallList.create",
		wraps=MockTwilioCallList("completed").create,
	)
	def test_ignored_incident_does_not_call_humans_even_when_calls_are_due(self, mock_calls_create):
		create_test_alertmanager_webhook_log()
		incident: Incident = frappe.get_last_doc("Incident")
		frappe.get_last_doc("Incident Investigator").db_set("status", "Completed")
		incident.db_set("status", "Acknowledged")
		incident.ignore("Customer stopped their own benches")
		incident.reload()
		incident.db_set(
			"modified",
			incident.modified - timedelta(seconds=CALL_REPEAT_INTERVAL_NIGHT + 10),
			update_modified=False,
		)

		resolve_incidents()
		incident.call_humans()  # a call that was queued before the incident was ignored
		mock_calls_create.assert_not_called()

	@patch(
		"press.press.doctype.incident.test_incident.MockTwilioCallList.create",
		wraps=MockTwilioCallList("completed").create,
	)
	def test_stop_ignoring_resumes_overdue_calls_without_waiting_again(self, mock_calls_create):
		create_test_alertmanager_webhook_log()
		incident: Incident = frappe.get_last_doc("Incident")
		frappe.get_last_doc("Incident Investigator").db_set("status", "Completed")
		incident.db_set("status", "Acknowledged")
		incident.ignore("Customer stopped their own benches")
		incident.reload()
		incident.db_set(
			"modified",
			incident.modified - timedelta(seconds=CALL_REPEAT_INTERVAL_NIGHT + 10),
			update_modified=False,
		)
		resolve_incidents()
		mock_calls_create.assert_not_called()

		incident.creation = str(incident.creation)  # the Desk form sends dates as strings
		incident.modified = str(incident.modified)
		incident.stop_ignoring("Benches are running again but sites are still down")
		mock_calls_create.assert_called_once()

	@patch(
		"press.press.doctype.incident.test_incident.MockTwilioCallList.create",
		wraps=MockTwilioCallList("completed").create,
	)
	def test_disk_full_incident_does_not_call_humans(self, mock_calls_create):
		create_test_alertmanager_webhook_log()
		incident: Incident = frappe.get_last_doc("Incident")
		incident.db_set("subtype", "Disk full")

		incident._call_humans()
		mock_calls_create.assert_not_called()

	@patch.object(Incident, "send_mail")
	def test_disk_full_incident_does_not_mail_that_engineers_are_on_it(self, mock_send_mail: Mock):
		frappe.db.set_single_value("Incident Settings", "email_alerts", 1)
		create_test_alertmanager_webhook_log()
		incident: Incident = frappe.get_last_doc("Incident")
		incident.subtype = "Disk full"
		mock_send_mail.reset_mock()  # the incident was announced when it opened

		incident.status = "Confirmed"
		incident.save()
		mock_send_mail.assert_not_called()

	@patch.object(Incident, "send_mail")
	def test_ignored_incident_still_emails_customers_and_stays_on_website(self, mock_send_mail: Mock):
		frappe.db.set_single_value("Incident Settings", "email_alerts", 1)
		create_test_alertmanager_webhook_log()
		incident: Incident = frappe.get_last_doc("Incident")
		shown_in_website = incident.show_in_website
		incident.ignore("Customer stopped their own benches")
		mock_send_mail.reset_mock()  # the incident was announced when it opened

		incident.resolve()
		mock_send_mail.assert_called_once()
		self.assertEqual(frappe.db.get_value("Incident", incident.name, "show_in_website"), shown_in_website)

	@patch(
		"press.press.doctype.incident.test_incident.MockTwilioCallList.create",
		wraps=MockTwilioCallList("completed").create,
	)
	def test_ignored_incident_still_calls_customers(self, mock_calls_create):
		create_test_alertmanager_webhook_log()
		incident: Incident = frappe.get_last_doc("Incident")
		incident.ignore("Customer stopped their own benches")

		incident._call_customer("+911234567893")
		mock_calls_create.assert_called_once()

	@patch("press.press.doctype.incident.incident.frappe.sendmail")
	@patch("press.press.doctype.incident.incident.get_communication_info", return_value=["ops@example.com"])
	def test_send_custom_email_mails_server_contacts_and_comments(self, _, mock_sendmail: Mock):
		create_test_alertmanager_webhook_log()
		incident: Incident = frappe.get_last_doc("Incident")

		incident.send_custom_email("Update on your incident", "<p>Your benches were stopped.</p>")

		mock_sendmail.assert_called_once()
		self.assertEqual(mock_sendmail.call_args.kwargs["recipients"], ["ops@example.com"])
		self.assertEqual(mock_sendmail.call_args.kwargs["subject"], "Update on your incident")
		self.assertTrue(
			frappe.db.exists(
				"Comment",
				{
					"reference_name": incident.name,
					"content": ("like", "%Update on your incident%"),
				},
			)
		)

	@patch("press.press.doctype.incident.incident.frappe.sendmail")
	def test_press_user_cannot_ignore_incident_or_send_email(self, mock_sendmail: Mock):
		create_test_alertmanager_webhook_log()
		incident: Incident = frappe.get_last_doc("Incident")
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": frappe.mock("email"),
				"first_name": "Customer",
				"send_welcome_email": 0,
				"roles": [{"role": "Press User"}],
			}
		).insert()

		frappe.set_user(user.name)
		try:
			for action in (
				lambda: incident.ignore("Customer stopped their own benches"),
				lambda: incident.send_custom_email("Update on your incident", "<p>Hello</p>"),
			):
				with self.assertRaises(frappe.PermissionError):
					action()
		finally:
			frappe.set_user("Administrator")
		self.assertFalse(frappe.db.get_value("Incident", incident.name, "ignored"))
		mock_sendmail.assert_not_called()

	@patch("press.press.doctype.incident.incident.frappe.sendmail")
	@patch("press.press.doctype.incident.incident.get_communication_info", return_value=[])
	def test_send_custom_email_without_recipients_is_rejected(self, _, mock_sendmail: Mock):
		create_test_alertmanager_webhook_log()
		incident: Incident = frappe.get_last_doc("Incident")

		with self.assertRaisesRegex(frappe.ValidationError, "No one is set up to receive emails"):
			incident.send_custom_email("Update on your incident", "<p>Hello</p>")
		mock_sendmail.assert_not_called()
