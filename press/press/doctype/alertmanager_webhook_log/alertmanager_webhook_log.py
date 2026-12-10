# Copyright (c) 2021, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

import json
import math
from functools import cached_property
from typing import TYPE_CHECKING, Literal

import frappe
from frappe.core.utils import find
from frappe.model.document import Document
from frappe.utils import get_url_to_form
from frappe.utils.background_jobs import enqueue_doc
from frappe.utils.data import add_to_date
from frappe.utils.synchronization import filelock

from press.exceptions import AlertRuleNotEnabled
from press.press.doctype.incident.incident import (
	DISK_FULL_ALERT,
	INCIDENT_ALERT,
	INCIDENT_SCOPE,
	MIN_FIRING_INSTANCES,
	MIN_FIRING_INSTANCES_FRACTION,
	Incident,
)
from press.press.doctype.telegram_message.telegram_message import TelegramMessage
from press.utils import log_error
from press.utils.raven import send_raven_message

if TYPE_CHECKING:
	from press.press.doctype.prometheus_alert_rule.prometheus_alert_rule import (
		PrometheusAlertRule,
	)

RAVEN_ALERTS_CHANNEL = "Frappe Cloud-alerts"
# Alertmanager re-sends a firing alert every repeat interval (1h for this rule), so an
# alert we haven't heard about in this long has either resolved or stopped being reported.
DISK_FULL_ALERT_WINDOW_HOURS = 6

TELEGRAM_NOTIFICATION_TEMPLATE = """
*{{ status }}* - *{{ severity }}*: {{ rule.name }} on {{ combined_alerts }} instances

{{ rule.description }}

Instances:
{%- for instance in instances %}
	- [{{ instance["name"] }}]({{ instance["link"] }}) [→]({{ instance["name"] }})
{%- if instance["failed_volume_extend_play"] %} [resize blocked: Extend EC2 Volume failed]({{ instance["failed_volume_extend_play"] }}){% endif %}
{%- endfor %}

{% if labels -%}
Labels:
{%- for key, value in labels.items() %}
	- {{ key }}: {{ value }}
{%- endfor %}
{%- endif %}

"""


class AlertmanagerWebhookLog(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from press.press.doctype.alertmanager_webhook_log_reaction_job.alertmanager_webhook_log_reaction_job import (
			AlertmanagerWebhookLogReactionJob,
		)

		alert: DF.Link
		combined_alerts: DF.Int
		common_labels: DF.Code
		external_url: DF.Data
		group_key: DF.Code
		group_labels: DF.Code
		payload: DF.Code
		reaction_jobs: DF.Table[AlertmanagerWebhookLogReactionJob]
		severity: DF.Literal["Critical", "Warning", "Information"]
		status: DF.Literal["Firing", "Resolved"]
		truncated_alerts: DF.Int
	# end: auto-generated types

	@staticmethod
	def clear_old_logs(days=10):
		from frappe.query_builder import Interval
		from frappe.query_builder.functions import Now

		table = frappe.qb.DocType("Alertmanager Webhook Log")
		frappe.db.delete(table, filters=(table.modified < (Now() - Interval(days=days))))

	def validate(self):
		self.parsed = json.loads(self.payload)
		self.alert = self.parsed["groupLabels"].get("alertname")
		if not self.alert:
			raise AlertRuleNotEnabled("No alertname found in groupLabels")
		self.status = self.parsed["status"].capitalize()
		self.severity = self.parsed["commonLabels"]["severity"].capitalize()
		self.group_key = self.parsed["groupKey"]
		self.external_url = self.parsed["externalURL"]
		self.truncated_alerts = self.parsed["truncatedAlerts"]
		self.combined_alerts = len(self.parsed["alerts"])
		self.common_labels = json.dumps(self.parsed["commonLabels"], indent=2, sort_keys=True)
		self.common_annotations = json.dumps(self.parsed["commonAnnotations"], indent=2, sort_keys=True)
		self.group_labels = json.dumps(self.parsed["groupLabels"], indent=2, sort_keys=True)
		self.common_labels = json.dumps(self.parsed["commonLabels"], indent=2, sort_keys=True)

		self.payload = json.dumps(self.parsed, indent=2, sort_keys=True)

	@property
	def incident_scope(self):
		return self.parsed_group_labels.get(INCIDENT_SCOPE)

	def after_insert(self):
		if self.alert in (INCIDENT_ALERT, DISK_FULL_ALERT):
			enqueue_doc(
				self.doctype,
				self.name,
				"validate_and_create_incident",
				enqueue_after_commit=True,
			)
		if not frappe.get_cached_value("Prometheus Alert Rule", self.alert, "silent"):
			send_telegram_notifs = frappe.db.get_single_value("Press Settings", "send_telegram_notifications")
			if send_telegram_notifs:
				enqueue_doc(self.doctype, self.name, "send_telegram_notification", enqueue_after_commit=True)

			send_email_notifs = frappe.db.get_single_value("Press Settings", "send_email_notifications")
			if send_email_notifs:
				enqueue_doc(self.doctype, self.name, "send_email_notification", enqueue_after_commit=True)

			if frappe.get_cached_value("Prometheus Alert Rule", self.alert, "send_to_raven"):
				enqueue_doc(self.doctype, self.name, "send_raven_notification", enqueue_after_commit=True)

		if self.status == "Firing" and frappe.get_cached_value(
			"Prometheus Alert Rule", self.alert, "press_job_type"
		):
			enqueue_doc(
				self.doctype,
				self.name,
				"react",
				enqueue_after_commit=True,
				job_id=f"react:{self.alert}:{self.server}",
				deduplicate=True,
			)

	def react_for_instance(self, instance) -> dict:
		instance_type = self.guess_doctype(instance)
		if not instance_type:
			# Prometheus is monitoring instances we don't know about
			return {}
		rule: "PrometheusAlertRule" = frappe.get_doc("Prometheus Alert Rule", self.alert)
		labels = self.get_labels_for_instance(instance)
		job = rule.react(instance_type, instance, labels)
		if job:
			return {"press_job_type": job.job_type, "press_job": job.name}
		return {}

	def react(self):
		for instance in instances_in_payload(self.payload):
			reaction_job = self.react_for_instance(instance)
			if reaction_job:
				self.append("reaction_jobs", reaction_job)
		self.save()

	def get_labels_for_instance(self, instance: str) -> dict:
		# Find first alert that matches the instance
		payload = json.loads(self.payload)
		alert = find(payload["alerts"], lambda x: x["labels"]["instance"] == instance)
		if alert:
			return alert["labels"]
		return {}

	def past_alert_instances(self, status: Literal["Firing", "Resolved"]) -> set[str]:
		past_alerts = frappe.get_all(
			self.doctype,
			fields=["payload"],
			filters={
				"alert": self.alert,
				"severity": self.severity,
				"status": status,
				"group_key": ("like", f"%{self.incident_scope}%"),
				"modified": [
					">",
					add_to_date(frappe.utils.now(), hours=-self.get_repeat_interval()),
				],
			},
			group_by="group_key",
			ignore_ifnull=True,
		)  # get site down alerts grouped by benches

		instances: list[str] = []
		for alert in past_alerts:
			instances.extend(instances_in_payload(alert["payload"]))
		return set(instances)

	@property
	def total_instances(self) -> int:
		return frappe.db.count(
			"Site",
			{"status": "Active", INCIDENT_SCOPE: self.incident_scope},
		)

	@property
	def is_enough_firing(self):
		if self.status == "Resolved":
			firing_instances = len(
				self.past_alert_instances("Firing") - self.past_alert_instances("Resolved")
			)
		else:
			firing_instances = len(self.past_alert_instances("Firing"))

		return firing_instances > min(
			math.floor(MIN_FIRING_INSTANCES_FRACTION * self.total_instances), MIN_FIRING_INSTANCES
		)

	def validate_and_create_incident(self):
		if not frappe.db.get_single_value("Incident Settings", "enable_incident_detection"):
			return
		if not (self.severity == "Critical" and self.status == "Firing"):
			return
		if self.alert == DISK_FULL_ALERT:
			self.create_disk_full_incidents()
		elif self.alert == INCIDENT_ALERT and not self.is_ignored_on(self.server) and self.is_enough_firing:
			self.create_incident(self.server)

	def create_disk_full_incidents(self):
		for server in app_servers_of(instances_in_payload(self.payload)):
			if frappe.db.get_value("Server", server, "public") and not self.is_ignored_on(server):
				self.create_incident(server)

	def is_ignored_on(self, server: str) -> bool:
		cluster = frappe.get_value("Server", server, "cluster")
		rule: PrometheusAlertRule = frappe.get_doc("Prometheus Alert Rule", self.alert)
		return bool(find(rule.ignore_on_clusters, lambda x: x.cluster == cluster))

	def get_repeat_interval(self):
		repeat_interval = str(frappe.db.get_value("Prometheus Alert Rule", self.alert, "repeat_interval"))
		assert repeat_interval.endswith("h"), f"Repeat interval not in hours: {repeat_interval}"
		hours = repeat_interval.split("h")[0]  # only handles hours
		return int(hours)

	def generate_telegram_message(self):
		context = self.as_dict()
		rule = frappe.get_doc("Prometheus Alert Rule", self.alert)

		self.parsed = json.loads(self.payload)
		self.instances = [
			{
				"name": alert["labels"]["instance"],
				"doctype": alert["labels"].get("doctype", self.guess_doctype(alert["labels"]["instance"])),
			}
			for alert in self.parsed["alerts"][:20]
		]

		labels = self.parsed["groupLabels"]
		labels.pop("alertname", None)

		for instance in self.instances:
			if instance["doctype"]:
				instance["link"] = get_url_to_form(instance["doctype"], instance["name"])
			if rule.press_job_type == "Increase Disk Size":
				instance["failed_volume_extend_play"] = failed_volume_extend_play_url(instance)

		context.update({"instances": self.instances, "labels": labels, "rule": rule})
		return frappe.render_template(TELEGRAM_NOTIFICATION_TEMPLATE, context)

	def guess_doctype(self, name):
		doctypes = [
			"Site",
			"Bench",
			"Server",
			"Proxy Server",
			"Database Server",
			"Monitor Server",
			"Log Server",
			"Registry Server",
			"Analytics Server",
			"Site Domain",
			"Trace Server",
			"NFS Server",
		]
		for doctype in doctypes:
			if frappe.db.exists(doctype, name):
				return doctype
		return None

	def send_telegram_notification(self):
		message = self.generate_telegram_message()
		TelegramMessage.enqueue(message=message, topic=self.severity)

	def send_raven_notification(self):
		send_raven_message(self.generate_telegram_message(), RAVEN_ALERTS_CHANNEL)

	def send_email_notification(self):
		message = self.generate_telegram_message()
		recipient_emails = frappe.db.get_single_value("Press Settings", "email_recipients")
		email_list = [email.strip() for email in recipient_emails.split(",")]
		frappe.sendmail(
			recipients=email_list,
			subject=self.alert,
			message=message,
		)

	@property
	def bench(self):
		return self.parsed_group_labels.get("bench")

	@property
	def cluster(self):
		return self.parsed_group_labels.get("cluster")

	@property
	def server(self):
		return self.parsed_group_labels.get("server")

	@cached_property
	def parsed_group_labels(self) -> dict:
		return json.loads(self.group_labels)

	def ongoing_incident_exists(self, server: str) -> bool:
		ongoing_incident_status = frappe.db.get_value(
			"Incident",
			{
				INCIDENT_SCOPE: server,  # one incident per server, so a full disk and the sites it takes down call once
				"status": ("in", ["Validating", "Confirmed", "Acknowledged"]),
			},
			"status",
			for_update=True,  # To get latest incidents already committed; required because 2 jobs can start at the same time
		)
		return bool(ongoing_incident_status)

	def create_incident(self, server: str):
		try:
			with filelock(f"incident_creation_{server}"):
				if self.ongoing_incident_exists(server):
					return
				incident: Incident = frappe.new_doc("Incident")
				incident.alert = self.alert
				incident.server = server
				incident.cluster = frappe.db.get_value("Server", server, "cluster")
				incident.save()
				frappe.db.commit()  # commit inside filelock to avoid deadlock when inserting in gap
		except Exception:
			log_error("Incident creation failed")


def failed_volume_extend_play_url(instance: dict) -> str | None:
	if instance["doctype"] not in ("Server", "Database Server"):
		return None
	play = frappe.get_doc(instance["doctype"], instance["name"]).failed_volume_extend_play()
	return get_url_to_form("Ansible Play", play) if play else None


def instances_in_payload(payload: str) -> set[str]:
	return {alert["labels"]["instance"] for alert in json.loads(payload)["alerts"]}


def disk_full_servers() -> set[str]:
	"""App servers whose disk is currently full, as of the alerts we've been sent.

	Derived from the webhook log on every read instead of kept as state, so a
	dropped resolved alert can't leave a server marked full forever.
	"""
	logs = frappe.get_all(
		"Alertmanager Webhook Log",
		filters={
			"alert": DISK_FULL_ALERT,
			"creation": (">", add_to_date(frappe.utils.now(), hours=-DISK_FULL_ALERT_WINDOW_HOURS)),
		},
		fields=["status", "payload"],
		order_by="creation asc",
	)

	instances: set[str] = set()
	for log in logs:
		alerted = instances_in_payload(log.payload)
		instances = instances | alerted if log.status == "Firing" else instances - alerted
	return app_servers_of(instances)


def app_servers_of(instances: set[str]) -> set[str]:
	"""Sites live on app servers, so map database servers to the servers they serve.

	A unified server is its own database server, so both matches are made in one
	query to return it only once.
	"""
	if not instances:
		return set()

	names = list(instances)
	return set(
		frappe.get_all(
			"Server",
			or_filters={"name": ("in", names), "database_server": ("in", names)},
			pluck="name",
		)
	)
