# Copyright (c) 2023, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import urllib.parse
from base64 import b64encode
from contextlib import suppress
from datetime import timedelta
from functools import cached_property
from typing import TYPE_CHECKING

import frappe
import requests
from frappe.types.DF import Phone
from frappe.utils import cint, escape_html
from frappe.utils.background_jobs import enqueue_doc
from frappe.utils.synchronization import filelock
from frappe.website.website_generator import WebsiteGenerator
from playwright.sync_api import Page, sync_playwright
from tenacity import RetryError, retry, stop_after_attempt, wait_fixed
from tenacity.retry import retry_if_not_result
from twilio.base.exceptions import TwilioRestException

from press.access.staff_roles import safe_for_readers
from press.agent import Agent, log_window
from press.api.server import prometheus_query
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.bench.bench import Bench
from press.press.doctype.communication_info.communication_info import get_communication_info
from press.press.doctype.database_server.database_server import DatabaseServer
from press.press.doctype.deploy_candidate.build_scheduler import STUCK_BUILDS_SUBJECT, has_stuck_builds
from press.press.doctype.server.server import MARIADB_DATA_MNT_POINT
from press.press.doctype.server.server_monitoring import (
	DEPLOY_FAILURE_SUBJECT_PREFIX,
	deploy_failure_subject,
	failing_deploy_rates,
)
from press.utils import log_error
from press.utils.raven import send_raven_message

if TYPE_CHECKING:
	from frappe.types import DF
	from twilio.rest.api.v2010.account.call import CallInstance

	from press.incident_management.doctype.incident_investigator.incident_investigator import (
		IncidentInvestigator,
	)
	from press.press.doctype.alertmanager_webhook_log.alertmanager_webhook_log import AlertmanagerWebhookLog
	from press.press.doctype.incident_settings.incident_settings import IncidentSettings
	from press.press.doctype.incident_settings_self_hosted_user.incident_settings_self_hosted_user import (
		IncidentSettingsSelfHostedUser,
	)
	from press.press.doctype.incident_settings_user.incident_settings_user import (
		IncidentSettingsUser,
	)
	from press.press.doctype.monitor_server.monitor_server import MonitorServer
	from press.press.doctype.press_settings.press_settings import PressSettings
	from press.press.doctype.server.server import Server


INCIDENT_ALERT = "Sites Down"  # TODO: make it a field or child table somewhere #
DISK_FULL_ALERT = "Disk Full"
BUILD_SERVER_DISK_FULL_ALERT = "Build Server Disk Full"
INCIDENT_SCOPE = (
	"server"  # can be bench, cluster, server, etc. Not site, minor code changes required for that
)

MIN_FIRING_INSTANCES = 15  # minimum instances that should have fired for an incident to be valid
MIN_FIRING_INSTANCES_FRACTION = (
	0.4  # 40%; minimum percentage of instances that should have fired for an incident to be valid
)

DAY_HOURS = range(9, 18)
MAX_ASSIGNED_CALLS_BEFORE_DEFAULT_AT_NIGHT = 10
CONFIRMATION_THRESHOLD_SECONDS_DAY = 5 * 60  # 5 minutes;time after which humans are called
CONFIRMATION_THRESHOLD_SECONDS_NIGHT = (
	10 * 60  # 10 minutes; time after which humans are called
)
CALL_THRESHOLD_SECONDS_DAY = 0  # 0 minutes;time after which humans are called
CALL_THRESHOLD_SECONDS_NIGHT = (
	15 * 60  # 15 minutes; time after confirmation after which humans are called
)
CALL_REPEAT_INTERVAL_DAY = 15 * 60
CALL_REPEAT_INTERVAL_NIGHT = 20 * 60
WAIT_TIME_POST_INVESTIGATOR_ACTIONS_SECONDS = 5 * 60

INCIDENT_BANNER_TITLE = "Incident on server: {0}"
INCIDENT_BANNER_MESSAGE = "There is an ongoing incident affecting sites on {0}."


class Incident(WebsiteGenerator):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from press.press.doctype.incident_alerts.incident_alerts import IncidentAlerts
		from press.press.doctype.incident_suggestion.incident_suggestion import IncidentSuggestion
		from press.press.doctype.incident_updates.incident_updates import IncidentUpdates

		acknowledged_by: DF.Link | None
		alert: DF.Link | None
		alerts: DF.Table[IncidentAlerts]
		called_customer: DF.Check
		cluster: DF.Link | None
		confirmed_at: DF.Datetime | None
		corrective_suggestions: DF.Table[IncidentSuggestion]
		description: DF.TextEditor | None
		ignore_reason: DF.SmallText | None
		ignored: DF.Check
		investigation: DF.Link | None
		likely_cause: DF.Text | None
		phone_call: DF.Check
		preventive_suggestions: DF.Table[IncidentSuggestion]
		resolved_at: DF.Datetime | None
		resolved_by: DF.Link | None
		resource: DF.DynamicLink | None
		resource_type: DF.Link | None
		route: DF.Data | None
		server: DF.Link | None
		show_in_website: DF.Check
		sms_sent: DF.Check
		status: DF.Literal[
			"Validating",
			"Confirmed",
			"Acknowledged",
			"Investigating",
			"Resolved",
			"Auto-Resolved",
			"Press-Resolved",
		]
		subject: DF.Data | None
		subtype: DF.Literal["High CPU: user", "High CPU: iowait", "Disk full"]
		type: DF.Literal["Database Down", "Server Down", "Proxy Down"]
		updates: DF.Table[IncidentUpdates]
	# end: auto-generated types

	def validate(self):
		if not hasattr(self, "phone_call") and self.global_phone_call_enabled:
			self.phone_call = True

	def before_insert(self):
		if self.is_disk_full:
			self.subtype = "Disk full"
			self.categorize_disk_full_issue()
		elif self.is_build_server_disk_full:
			self.subject = f"Build server disk full: {self.server}"
			self.likely_cause = "Docker images and build cache filled the build disk"
			self.add_corrective_suggestion("Run Prune Docker system on the server")

	@property
	def is_disk_full(self) -> bool:
		return self.alert == DISK_FULL_ALERT

	@property
	def is_build_server_disk_full(self) -> bool:
		return self.alert == BUILD_SERVER_DISK_FULL_ALERT

	@property
	def is_deploy_failure(self) -> bool:
		return bool(self.subject and self.subject.startswith(DEPLOY_FAILURE_SUBJECT_PREFIX))

	@property
	def is_stuck_builds(self) -> bool:
		return self.subject == STUCK_BUILDS_SUBJECT

	@property
	def has_known_cause(self) -> bool:
		"""Needs no diagnosis, and affects no one customer"""
		return (
			self.is_disk_full
			or self.is_build_server_disk_full
			or self.is_deploy_failure
			or self.is_stuck_builds
		)

	@property
	def global_phone_call_enabled(self) -> bool:
		return bool(frappe.db.get_single_value("Incident Settings", "phone_call_alerts", cache=True))

	@property
	def global_email_alerts_enabled(self) -> bool:
		return bool(frappe.db.get_single_value("Incident Settings", "email_alerts", cache=True))

	def create_investigation_if_possible(self):
		"""Investigations have a cool off period of 5m therefore consecutive incidents on the same server might not trigger investigations"""
		with suppress(frappe.ValidationError):
			incident_investigator = frappe.get_doc(
				{"doctype": "Incident Investigator", "incident": self.name, "server": self.server}
			)
			incident_investigator.insert(ignore_permissions=True)
			self.investigation = incident_investigator.name
			self.save()

	def after_insert(self):
		"""
		Start investigating the incident since we have already waited 5m before creating it
		send sms and email notifications, also add a dashboard banner in case of insert taking users to the status page
		"""
		if not self.has_known_cause:
			self.create_investigation_if_possible()
		self.send_sms_via_twilio()
		self.send_email_notification()
		if not self.has_known_cause:
			self.identify_affected_resource()

	def on_update(self):
		if self.has_value_changed("status"):
			current_datetime = frappe.utils.now_datetime()
			self.send_email_notification()
			if self.status == "Resolved" or self.status == "Auto-Resolved":
				if self.confirmed_at and not self.resolved_at:  # reopened incidents resolve only once
					self.create_log_for_server(is_resolved=True)
				self.db_set("resolved_at", current_datetime)
			elif self.status == "Confirmed" and not self.confirmed_at:
				self.db_set("confirmed_at", current_datetime)
				self.create_log_for_server()
				if not (self.called_customer or self.has_known_cause):
					self.call_customers()

	def vcpu(self, server_type, server_name):
		vm_name = str(frappe.db.get_value(server_type, server_name, "virtual_machine"))
		return int(
			frappe.db.get_value("Virtual Machine", vm_name, "vcpu") or 16  # type: ignore
		)  # 16 as DO and Scaleway servers have high CPU; Add a CPU field everywhere later

	@cached_property
	def database_server(self):
		return str(frappe.db.get_value("Server", self.server, "database_server"))

	@cached_property
	def proxy_server(self):
		return str(frappe.db.get_value("Server", self.server, "proxy_server"))

	def get_load(self, name) -> float:
		timespan = get_confirmation_threshold_duration()
		load = prometheus_query(
			f"""avg_over_time(node_load5{{instance="{name}", job="node"}}[{timespan}s])""",
			lambda x: x,
			"Asia/Kolkata",
			timespan,
			timespan + 1,
		)["datasets"]
		if load:
			ret = load[0]["values"][-1]
		else:
			ret = -1  # no response
		self.add_description(f"{name} load avg(5m): {ret if ret != -1 else 'No data'}")
		return ret

	def check_high_load(self, resource_type: str, resource: str):
		load = self.get_load(resource)
		if load < 0:  # no response, likely down
			return resource_type, resource
		if load > 3 * self.vcpu(resource_type, resource):
			return resource_type, resource
		return False, False

	def get_sites_down_list(self):
		return "\n".join(self.sites_down)

	def identify_affected_resource(self):
		"""
		Identify the affected resource and set the resource field
		"""
		self.add_description(f"{len(self.sites_down)} / {self.total_instances} sites down:")
		self.add_description(self.get_sites_down_list())

		for resource_type, resource in [
			("Database Server", self.database_server),
			("Server", self.server),
			("Proxy Server", self.proxy_server),
		]:
			if self.check_high_load(resource_type, resource) != (False, False):
				self.resource_type = resource_type
				self.resource = resource
				return

	def confirm(self):
		self.status = "Confirmed"
		if not self.has_known_cause:
			self.diagnose_sites_down()
		self.save()

	def diagnose_sites_down(self):
		self.identify_affected_resource()  # assume 1 resource; Occam's razor
		self.identify_problem()
		if self.down_bench:
			self.add_bench_web_error_log(self.down_bench)
		self.take_grafana_screenshots()

	def get_last_n_lines_of_log(self, log: str, n: int = 100) -> str:
		# get last n lines of log
		lines = log.splitlines()
		return "\n".join(lines[-n:]) if len(lines) > n else log

	def add_bench_web_error_log(self, bench_name: str | None):
		heading = f"Last 100 lines of web.error.log for bench {bench_name}:"
		if heading in (self.description or ""):
			return
		try:  # ponytail: never let a log fetch stop the incident from saving
			log = self.fetch_bench_web_error_log(bench_name)
		except Exception as e:
			log = f"Error fetching web.error.log: {e!s}"

		self.add_description(heading)
		log_lines = escape_html(self.get_last_n_lines_of_log(log))
		self.description = f'{self.description}<pre class="ql-code-block-container">{log_lines}</pre>'

	def fetch_bench_web_error_log(self, bench_name: str | None) -> str:
		# raw_request: a timeout here must not log an Agent Request Failure and block the server's agent
		server = frappe.db.get_value("Bench", bench_name, "server") if bench_name else None
		if not server:
			raise frappe.DoesNotExistError(f"Bench {bench_name} not found")
		path = log_window(f"benches/{bench_name}/logs/web.error.log", 100, None)
		return Agent(server).raw_request("GET", path, timeout=(2, 10))["web.error.log"]

	@frappe.whitelist()
	def regather_info_and_screenshots(self):
		self.identify_affected_resource()
		self.identify_problem()
		self.take_grafana_screenshots()

	def get_cpu_state(self, resource: str) -> tuple[str, float]:
		"""
		Returns the prominent CPU state and its percentage
		"""
		timespan = get_confirmation_threshold_duration()
		cpu_info = prometheus_query(
			f"""avg by (mode)(rate(node_cpu_seconds_total{{instance="{resource}", job="node"}}[{timespan}s])) * 100""",
			lambda x: x["mode"],
			"Asia/Kolkata",
			timespan,
			timespan + 1,
		)["datasets"]
		mode_cpus: dict[str, int] = {x["name"]: x["values"][-1] for x in cpu_info} or {
			"user": -1,
			"idle": -1,
			"softirq": -1,
			"iowait": -1,
		}  # no info;
		max_mode: str = max(mode_cpus, key=lambda k: mode_cpus[k])
		max_cpu = mode_cpus[max_mode]
		self.add_description(f"CPU Usage: {max_mode} {max_cpu if max_cpu > 0 else 'No data'}")
		return max_mode, mode_cpus[max_mode]

	def add_description(self, description: str):
		if not self.description:
			self.description = ""
		self.description += "<p>" + description + "</p>"

	def add_corrective_suggestion(self, suggestion):
		self.append(
			"corrective_suggestions",
			{
				"suggestion": suggestion,
			},
		)

	def add_preventive_suggestion(self, suggestion):
		self.append(
			"preventive_suggestions",
			{
				"suggestion": suggestion,
			},
		)

	def update_user_db_issue(self):
		self.subtype = "High CPU: user"
		self.likely_causes = "Likely slow queries or many queries."
		self.add_corrective_suggestion("Kill long running queries")
		self.add_preventive_suggestion("Contact user to reduce queries")

	def update_high_io_db_issue(self):
		self.subtype = "High CPU: iowait"
		self.likely_causes = "Not enough memory"
		self.add_corrective_suggestion("Reboot Server")
		self.add_preventive_suggestion("Upgrade database server for more memory")

	def categorize_db_cpu_issues(self, cpu_state):
		self.type = "Database Down"
		if cpu_state == "user":
			self.update_user_db_issue()
		elif cpu_state == "iowait":
			self.update_high_io_db_issue()

	def update_user_server_issue(self):
		pass

	def update_high_io_server_issue(self):
		pass

	def categorize_server_cpu_issues(self, cpu_state):
		self.type = "Server Down"
		if cpu_state == "user":
			self.update_user_server_issue()
		elif cpu_state == "iowait":
			self.update_high_io_server_issue()

	def ping_sample_site(self):
		if not (site := self.get_down_site()):
			return None
		try:
			ret = requests.get(f"https://{site}/api/method/ping", timeout=10)
		except requests.RequestException as e:
			self.add_description(f"Error pinging sample site {site}: {e!s}")
			return None
		else:
			self.add_description(f"Ping response for sample site {site}: {ret.status_code} {ret.reason}")
			return ret.status_code

	def categorize_disk_full_issue(self):
		self.likely_cause = "Disk is full"
		self.add_corrective_suggestion("Add more storage")
		self.add_preventive_suggestion("Enable automatic addition of storage")

	def identify_problem(self):
		pong = self.ping_sample_site()
		if pong == 500:
			self.add_bench_web_error_log(frappe.db.get_value("Site", self.get_down_site(), "bench"))
		if not self.resource and pong and pong == 500:
			db: DatabaseServer = frappe.get_doc("Database Server", self.database_server)
			if db.is_disk_full(MARIADB_DATA_MNT_POINT):
				self.resource_type = "Database Server"
				self.resource = self.database_server
				self.type = "Database Down"
				self.subtype = "Disk full"
				self.categorize_disk_full_issue()
				self.send_disk_full_mail()
				return
			# TODO: Try more random shit if resource isn't identified
			# Eg: Check mysql up/ docker up/ container up
			# Ping site for error code to guess more accurately
			# 500 would mean mysql down or bug in app/config
			# 502 would mean server/bench down
			# 504 overloaded workers

		state, percent = self.get_cpu_state(self.resource)
		if state == "idle" or percent < 70:
			return

		if self.resource_type == "Database Server":
			self.categorize_db_cpu_issues(state)
		elif self.resource_type == "Server":
			self.categorize_server_cpu_issues(state)

		# TODO: categorize proxy issues #

	@property
	def other_resource(self):
		if self.resource_type == "Database Server":
			return str(self.server)
		if self.resource_type == "Server":
			return str(frappe.db.get_value("Server", self.resource, "database_server"))
		return None

	def add_node_exporter_screenshot(self, page: Page, instance: str | None):
		if not instance:
			return

		page.goto(
			f"https://{self.monitor_server.name}{self.monitor_server.node_exporter_dashboard_path}&refresh=5m&var-DS_PROMETHEUS=Prometheus&var-job=node&var-node={instance}&from=now-1h&to=now"
		)
		page.wait_for_load_state("networkidle")

		image = b64encode(page.screenshot()).decode("ascii")
		self.add_description(f'<img src="data:image/png;base64,{image}" alt="grafana-image">')

	@cached_property
	def monitor_server(self) -> MonitorServer:
		press_settings: PressSettings = frappe.get_cached_doc("Press Settings")
		if not (monitor_url := press_settings.monitor_server):
			frappe.throw(
				"Monitor Server is not set. Please configure the Monitor Server in Press Settings before continuing."
			)
		return frappe.get_cached_doc("Monitor Server", monitor_url)

	def get_grafana_auth_header(self):
		username = str(self.monitor_server.grafana_username)
		password = str(self.monitor_server.get_password("grafana_password"))
		token = b64encode(f"{username}:{password}".encode()).decode("ascii")
		return f"Basic {token}"

	@filelock("grafana_screenshots")  # prevent 100 chromes from opening
	def take_grafana_screenshots(self):
		if not frappe.db.get_single_value("Incident Settings", "grafana_screenshots"):
			return
		with sync_playwright() as p:
			browser = p.chromium.launch(headless=True, channel="chromium")
			page = browser.new_page(locale="en-IN", timezone_id="Asia/Kolkata")
			page.set_extra_http_headers({"Authorization": self.get_grafana_auth_header()})

			self.add_node_exporter_screenshot(page, self.resource or self.server)
			self.add_node_exporter_screenshot(page, self.other_resource)

		self.save()

	@frappe.whitelist()
	def reboot_database_server(self):
		db_server_name = frappe.db.get_value("Server", self.server, "database_server")
		if not db_server_name:
			frappe.throw(
				"No database server is linked to this server. Please ensure the server has an associated database server."
			)
		db_server = DatabaseServer("Database Server", db_server_name)
		try:
			db_server.reboot_with_serial_console()
		except NotImplementedError:
			db_server.reboot()
		self.add_likely_cause("Rebooted database server.")
		self.save()

	@frappe.whitelist()
	def ignore(self, reason: str):
		"""Stop calling the team for this incident; customers see and hear about it as usual"""
		self.check_permission("write")
		if not (reason := reason.strip()):
			frappe.throw("Please give a reason for ignoring this incident.")
		self.ignored = True
		self.ignore_reason = reason
		self.save()
		self.add_comment("Comment", f"Ignored incident: {reason}")

	@frappe.whitelist()
	def stop_ignoring(self, reason: str):
		"""Resume calling the team for this incident"""
		self.check_permission("write")
		if not (reason := reason.strip()):
			frappe.throw("Please give a reason for no longer ignoring this incident.")
		if not self.ignored:
			frappe.throw("This incident is not being ignored. Reload the page to see its current state.")
		# Repeat calls are timed from modified, which save() resets, so check before saving
		call_due = self.time_to_call_for_help or self.time_to_call_for_help_again
		self.ignored = False
		self.ignore_reason = None
		self.save()
		self.add_comment("Comment", f"Stopped ignoring incident: {reason}")
		if call_due and self.waited_enough_for_investigator_reactions:
			self.call_humans()

	@frappe.whitelist()
	def send_custom_email(self, subject: str, message: str):
		"""Email a hand-written update to the server's incident contacts"""
		self.check_permission("write")
		if not get_communication_info("Email", "Server Activity", "Server", self.server):
			frappe.throw(
				"No one is set up to receive emails for this server. "
				"Add a Server Activity email to the server's or its team's communication info."
			)
		self.send_mail(subject, message, raise_exception=True)
		self.add_comment("Comment", f"Sent email <b>{frappe.utils.escape_html(subject)}</b><br>{message}")

	@frappe.whitelist()
	def cancel_stuck_jobs(self):
		"""
		During db reboot/upgrade some jobs tend to get stuck. This is a hack to cancel those jobs
		"""
		stuck_jobs = frappe.get_all(
			"Agent Job",
			{
				"status": "Running",
				INCIDENT_SCOPE: self.incident_scope,
				"job_type": (
					"in",
					["Fetch Database Table Schema", "Backup Site", "Restore Site"],
				),  # to be safe
			},
			["name", "job_type"],
			limit=2,
		)  # only 2 workers
		for stuck_job in stuck_jobs:
			job = AgentJob("Agent Job", stuck_job.name)
			job.cancel_job()
			self.add_likely_cause(f"Cancelled stuck {stuck_job.job_type} job {stuck_job.name}")
		self.save()

	def add_likely_cause(self, cause: str):
		self.likely_cause = self.likely_cause + cause + "\n" if self.likely_cause else cause + "\n"

	@cached_property
	def down_bench(self):
		down_benches = self.monitor_server.get_benches_down_for_server(str(self.server))
		return down_benches[0] if down_benches else None

	@frappe.whitelist()
	def restart_down_benches(self):
		"""
		Restart all benches on the server that are down
		"""
		down_benches = self.monitor_server.get_benches_down_for_server(str(self.server))
		if not down_benches:
			frappe.throw("No down benches were found for this server. There may be nothing to act on.")
			return
		for bench_name in down_benches:
			bench: Bench = Bench("Bench", bench_name)
			bench.restart()
			self.add_likely_cause(f"Restarted bench {bench_name}")
		self.save()

	def call_humans(self):
		enqueue_doc(
			self.doctype,
			self.name,
			"_call_humans",
			queue="default",
			timeout=1800,
			enqueue_after_commit=True,
			at_front=True,
			job_id=f"call_humans:{self.name}",
			deduplicate=True,
		)

	def get_night_shift_humans(
		self,
		incident_settings: "IncidentSettings",
	) -> "list[IncidentSettingsUser | IncidentSettingsSelfHostedUser] | None":
		"""Returns night shift users for today mapped to their IncidentSettingsUser records, or None if no shift defined."""
		today = frappe.utils.now_datetime().strftime("%A")
		today_users = [row.user for row in incident_settings.night_shifts if row.day == today]
		if not today_users:
			return None

		# self_hosted_users entries overwrite users entries when the same person appears in both tables
		phone_by_user: dict[str, "IncidentSettingsUser | IncidentSettingsSelfHostedUser"] = {
			row.user: row for row in incident_settings.users
		}
		phone_by_user.update({row.user: row for row in incident_settings.self_hosted_users})

		matched = [phone_by_user[u] for u in today_users if u in phone_by_user]
		return matched or None

	def _round_robin_order(self, users: list) -> list:
		"""Rotate list so the user after acknowledged_by comes first."""
		for i, user in enumerate(users):
			if user.user == self.acknowledged_by:
				return users[i + 1 :] + users[: i + 1]
		return users

	def _priority_order(self, users: list) -> list:
		"""Put acknowledged_by first."""
		for user in users:
			if user.user == self.acknowledged_by:
				users = [user] + [u for u in users if u != user]
				break
		return users

	def get_humans(
		self,
	):
		"""
		Returns a list of users who are in the incident team
		"""
		incident_settings: IncidentSettings = frappe.get_cached_doc("Incident Settings")  # type: ignore
		is_night = frappe.utils.now_datetime().hour not in DAY_HOURS

		call_count = len(self.updates)
		max_assigned_calls = (
			incident_settings.night_shift_call_limit or MAX_ASSIGNED_CALLS_BEFORE_DEFAULT_AT_NIGHT
		)
		if (
			is_night
			and call_count < max_assigned_calls
			and (night_users := self.get_night_shift_humans(incident_settings))
		):
			if self.status == "Acknowledged":
				return self._round_robin_order(night_users)
			return night_users

		users = list(incident_settings.users)
		if frappe.db.exists("Self Hosted Server", {"server": self.server}) or frappe.db.get_value(
			"Server", self.server, "is_self_hosted"
		):
			users = list(incident_settings.self_hosted_users)

		if self.status == "Acknowledged":
			return self._priority_order(users)
		return users

	@property
	def twilio_phone_number(self):
		press_settings: PressSettings = frappe.get_cached_doc("Press Settings")
		return Phone(press_settings.twilio_phone_number)

	@property
	def twilio_client(self):
		press_settings: PressSettings = frappe.get_cached_doc("Press Settings")
		try:
			return press_settings.twilio_client
		except Exception:
			log_error("Twilio Client not configured in Press Settings")
			if not frappe.flags.in_test:
				frappe.db.commit()
			raise

	@retry(
		retry=retry_if_not_result(
			lambda result: result in ["canceled", "completed", "failed", "busy", "no-answer", "in-progress"]
		),
		wait=wait_fixed(1),
		stop=stop_after_attempt(30),
	)
	def wait_for_pickup(self, call: CallInstance):
		return call.fetch().status  # will eventually be no-answer

	def notify_unable_to_reach_twilio(self):
		send_raven_message(
			f"⚠️ **Unable to reach Twilio** for Incident in {self.server}. "
			"Likely due to insufficient balance or incorrect credentials.",
			frappe.db.get_single_value("Press Settings", "raven_incidents_channel"),
		)

	def call_human(self, human: IncidentSettingsUser | IncidentSettingsSelfHostedUser):
		try:
			return self.twilio_client.calls.create(
				url="http://demo.twilio.com/docs/voice.xml",
				to=human.phone,
				from_=self.twilio_phone_number,
			)
		except TwilioRestException as e:
			error = e
		# Outside the except, so a Raven error log does not carry the Twilio traceback
		self.notify_unable_to_reach_twilio()
		raise error

	def _attempt_call_human(self, human) -> bool:
		"""Returns True if call was picked up (stop calling), False to continue to next human."""
		call = self.call_human(human)
		acknowledged = False
		status = str(call.status)
		try:
			status = str(self.wait_for_pickup(call))
		except RetryError:
			status = "timeout"  # not Twilio's status; mostly translates to no-answer
		else:
			if status in ["in-progress", "completed"]:  # call was picked up
				acknowledged = True
				self.status = "Acknowledged"
				self.acknowledged_by = human.user
		finally:
			self.add_acknowledgment_update(human, acknowledged=acknowledged, call_status=status)
		return acknowledged

	def _call_humans(self):
		if self.ignored or not self.phone_call or not self.global_phone_call_enabled:
			return
		# The customer adds storage, and the disk full mail tells them how. Public servers are ours to fix
		if self.subtype == "Disk full" and not frappe.db.get_value("Server", self.server, "public"):
			return
		if (
			ignore_till := frappe.db.get_value("Server", self.server, "ignore_incidents_till")
		) and ignore_till > frappe.utils.now_datetime():
			return
		if not self.is_ongoing:
			self.resolve()
			return
		for human in self.get_humans():
			if self._attempt_call_human(human):
				break

	def send_sms_via_twilio(self):
		"""
		Sends an SMS to the members in the Incident team
		Uses Twilio for sending the SMS.
		Fetches all the Numbers and makes it a generator object for memory efficiency and
		Runs them through a loop since Twilio Requires a single API call for
		Sending one SMS to one number
		Ref: https://support.twilio.com/hc/en-us/articles/223181548-Can-I-set-up-one-API-call-to-send-messages-to-a-list-of-people-
		"""
		if (
			ignore_since := frappe.db.get_value("Server", self.server, "ignore_incidents_till")
		) and ignore_since < frappe.utils.now_datetime():
			return
		domain = frappe.db.get_value("Press Settings", None, "domain")
		incident_link = f"https://{domain}{self.get_url()}"
		message = f"{self.subject or f'Incident on server: {self.server}'}\n\nURL: {incident_link}\n\nID: {self.name}"
		for human in self.get_humans():
			self.twilio_client.messages.create(to=human.phone, from_=self.twilio_phone_number, body=message)
		self.reload()  # In case the phone call status is modified by the investigator before the sms is sent
		self.sms_sent = 1
		self.save()

	def send_disk_full_mail(self):
		title = str(frappe.db.get_value("Server", self.server, "title"))
		if self.resource_type:
			title = str(frappe.db.get_value(self.resource_type, self.resource, "title"))
		subject = f"Disk Full Incident on {title}"
		message = f"""
		<p>Dear User,</p>
		<p>You are receiving this mail as the storage has been filled up on your server: <strong>{self.resource}</strong> and you have <a href="https://docs.frappe.io/cloud/storage-addons#steps-to-disable-auto-increase-storage">automatic addition</a> of storage disabled.</p>
		<p>Please enable automatic addition of storage or <a href="https://docs.frappe.io/cloud/storage-addons#steps-to-add-storage-manually">add more storage manually</a> to resolve the issue.</p>
		<p>Best regards,<br/>Frappe Cloud Team</p>
		"""
		self.send_mail(subject, message)

	def send_mail(self, subject: str, message: str, raise_exception: bool = False):
		try:
			frappe.sendmail(
				recipients=get_communication_info("Email", "Server Activity", "Server", self.server),
				subject=subject,
				reference_doctype=self.doctype,
				reference_name=self.name,
				template="incident",
				args={
					"message": message,
					"link": f"dashboard/servers/{self.server}/analytics/",
				},
				now=True,
			)

		except Exception:
			if raise_exception:
				raise
			# Swallow the exception to avoid breaking the Incident creation
			log_error("Incident Notification Email Failed")

	def send_email_notification(self):
		if not self.global_email_alerts_enabled:
			return

		if self.status == "Investigating" or self.has_known_cause:  # the messages are about sites being down
			return

		if self.subtype == "Disk full":  # The disk full mail is enough. No engineer works on it
			return

		# Notifications are only meaningful for incidents that are linked to a server and a team
		team = frappe.db.get_value("Server", self.server, "team")
		if (not self.server) or (not team):
			return
		subject = self.get_email_subject()
		message = self.get_email_message()
		self.send_mail(subject, message)

	@frappe.whitelist()
	@safe_for_readers
	def get_email_subject(self):
		title = str(frappe.db.get_value("Server", self.server, "title"))
		name = title.removesuffix(" - Application") or self.server
		return f"Incident on {name} - {self.alert}"

	def get_email_message(self):
		acknowledged_by = "An engineer"
		if self.acknowledged_by:
			acknowledged_by = frappe.db.get_value("User", self.acknowledged_by, "first_name")
		return {
			"Validating": "We are noticing some issues with sites on your server. We are giving it a few minutes to confirm before escalating this incident to our engineers.",
			"Auto-Resolved": "Your sites are now up! This incident has resolved on its own. We will keep monitoring your sites for any further issues.",
			"Confirmed": "We are still noticing issues with your sites. We are escalating this incident to our engineers.",
			"Acknowledged": f"{acknowledged_by} from our team has acknowledged the incident and is actively investigating. Please allow them some time to diagnose and address the issue.",
			"Resolved": f"Your sites are now up! {acknowledged_by} has resolved this incident. We will keep monitoring your sites for any further issues",
		}[self.status]

	def call_customers(self):
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"_call_customers",
			queue="default",
			enqueue_after_commit=True,
			at_front=True,
			job_id=f"incident||call_customers||{self.name}",
			deduplicate=True,
		)

	def _call_customers(self):
		if not self.phone_call:
			return

		phone_nos = get_communication_info("Phone Call", "Incident", "Server", self.server)
		if not phone_nos:
			return

		for phone_no in phone_nos:
			frappe.enqueue_doc(
				self.doctype,
				self.name,
				"_call_customer",
				queue="default",
				timeout=1800,
				enqueue_after_commit=True,
				phone_no=phone_no,
			)

		self.add_comment("Comment", f"Called customers at {', '.join(phone_nos)}")

		self.called_customer = 1
		self.save()

	def _call_customer(self, phone_no: str):
		twilio_client = self.twilio_client
		if not twilio_client:
			return
		from_phone = self.twilio_phone_number
		server_title = frappe.db.get_value("Server", self.server, "title") or self.server
		if not from_phone or not server_title:
			return

		server_title_encoded = urllib.parse.quote(server_title)

		# TODO Better message for Disk Full incidents

		press_public_base_url = frappe.utils.get_url()
		twilio_client.calls.create(
			url=f"{press_public_base_url}/api/method/press.api.message.confirmed_incident?server_title={server_title_encoded}",
			to=phone_no,
			from_=from_phone,
		)

	def add_acknowledgment_update(
		self,
		human: IncidentSettingsUser | IncidentSettingsSelfHostedUser,
		call_status: str | None = None,
		acknowledged=False,
	):
		"""
		Adds a new update to the Incident Document
		"""
		if acknowledged:
			update_note = f"Acknowledged by {human.user}"
		else:
			update_note = f"Acknowledgement failed for {human.user}"
		if call_status:
			update_note += f" with call status {call_status}"
		self.append(
			"updates",
			{
				"update_note": update_note,
				"update_time": frappe.utils.now(),
			},
		)
		self.save()

	def set_acknowledgement(self, acknowledged_by):
		"""
		Sets the Incident status to Acknowledged
		"""
		self.status = "Acknowledged"
		self.acknowledged_by = acknowledged_by
		self.save()

	@property
	def incident_scope(self):
		return getattr(self, INCIDENT_SCOPE)

	@property
	def total_instances(self) -> int:
		return frappe.db.count(
			"Site",
			{"status": "Active", INCIDENT_SCOPE: self.incident_scope},
		)

	@property
	def is_ongoing(self) -> bool:
		from press.press.doctype.alertmanager_webhook_log.alertmanager_webhook_log import disk_full_servers

		if self.is_disk_full:
			return self.server in disk_full_servers()
		if self.is_build_server_disk_full:
			return self.server in disk_full_servers(BUILD_SERVER_DISK_FULL_ALERT)
		if self.is_deploy_failure:
			return any(self.subject == deploy_failure_subject(rate) for rate in failing_deploy_rates())
		if self.is_stuck_builds:
			return has_stuck_builds()
		return bool(self.monitor_server.get_sites_down_for_server(str(self.server)))

	def check_resolved(self):
		if self.has_known_cause:
			if not self.is_ongoing:
				self.resolve()
			return
		try:
			last_resolved: AlertmanagerWebhookLog = frappe.get_last_doc(
				"Alertmanager Webhook Log",
				{
					"status": "Resolved",
					"group_key": ("like", f"%{self.incident_scope}%"),
					"alert": self.alert,
				},
			)
		except frappe.DoesNotExistError:
			return
		else:
			if not last_resolved.is_enough_firing:
				self.resolve()

	def resolve(self):
		if self.status == "Validating":
			self.status = "Auto-Resolved"
		else:
			self.status = "Resolved"
		self.save()

	def create_log_for_server(self, is_resolved: bool = False):
		"""We will create a incident log on the server activity for confirmed incidents and their resolution"""
		try:
			incidence_server: Server | DatabaseServer = frappe.get_cached_doc(
				self.resource_type, self.resource
			)
		except Exception:
			if not self.server:
				return
			incidence_server = frappe.get_cached_doc("Server", self.server)

		incidence_server.create_log(
			"Incident",
			f"{self.alert} resolved" if is_resolved else f"{self.alert} reported",
		)

	@property
	def waited_enough_for_investigator_reactions(self) -> bool:
		"""Check if the investigator has taken any action"""
		if not self.investigation:
			return True
		investigator: IncidentInvestigator = frappe.get_doc("Incident Investigator", {"incident": self.name})
		wait_time = get_wait_time_post_investigator_actions()
		if investigator.status != "Completed":
			return False

		# A database that did not come back after the reboot needs a human now
		if investigator.database_did_not_recover:
			return True

		# Investigation is completed and actions are taken wait before calling
		if (
			investigator.status == "Completed"
			and investigator.action_steps
			and (investigator.modified > frappe.utils.now_datetime() - timedelta(seconds=wait_time))
		):
			return False

		return True

	@property
	def time_to_call_for_help(self) -> bool:
		creation = frappe.utils.get_datetime(self.creation)  # a str when the doc comes from the Desk form
		return self.status == "Confirmed" and frappe.utils.now_datetime() - creation > timedelta(
			seconds=get_confirmation_threshold_duration() + get_call_threshold_duration()
		)

	@property
	def time_to_call_for_help_again(self) -> bool:
		modified = frappe.utils.get_datetime(self.modified)  # a str when the doc comes from the Desk form
		return self.status == "Acknowledged" and frappe.utils.now_datetime() - modified > timedelta(
			seconds=get_call_repeat_interval()
		)

	@cached_property
	def sites_down(self) -> list[str]:
		return self.monitor_server.get_sites_down_for_server(str(self.server))

	@frappe.whitelist()
	@safe_for_readers
	def get_down_site(self):
		return self.sites_down[0] if self.sites_down else None


def get_confirmation_threshold_duration():
	if frappe.utils.now_datetime().hour in DAY_HOURS:
		return (
			cint(frappe.db.get_value("Incident Settings", None, "confirmation_threshold_day"))
			or CONFIRMATION_THRESHOLD_SECONDS_DAY
		)
	return (
		cint(frappe.db.get_value("Incident Settings", None, "confirmation_threshold_night"))
		or CONFIRMATION_THRESHOLD_SECONDS_NIGHT
	)


def get_wait_time_post_investigator_actions() -> int:
	"""Seconds to wait after the investigator acts, before a call. Night falls back to day."""
	day = (
		cint(frappe.db.get_single_value("Incident Settings", "wait_time_post_investigator_actions"))
		or WAIT_TIME_POST_INVESTIGATOR_ACTIONS_SECONDS
	)
	if frappe.utils.now_datetime().hour in DAY_HOURS:
		return day
	return (
		cint(frappe.db.get_single_value("Incident Settings", "wait_time_post_investigator_actions_night"))
		or day
	)


def get_call_threshold_duration():
	if frappe.utils.now_datetime().hour in DAY_HOURS:
		return (
			cint(frappe.db.get_value("Incident Settings", None, "call_threshold_day"))
			or CALL_THRESHOLD_SECONDS_DAY
		)
	return (
		cint(frappe.db.get_value("Incident Settings", None, "call_threshold_night"))
		or CALL_THRESHOLD_SECONDS_NIGHT
	)


def get_call_repeat_interval():
	if frappe.utils.now_datetime().hour in DAY_HOURS:
		return (
			cint(frappe.db.get_value("Incident Settings", None, "call_repeat_interval_day"))
			or CALL_REPEAT_INTERVAL_DAY
		)
	return (
		cint(frappe.db.get_value("Incident Settings", None, "call_repeat_interval_night"))
		or CALL_REPEAT_INTERVAL_NIGHT
	)


def validate_incidents():
	validating_incidents = frappe.get_all(
		"Incident",
		filters={
			"status": "Validating",
		},
		fields=["name", "creation"],
	)
	for incident_dict in validating_incidents:
		if frappe.utils.now_datetime() - incident_dict.creation > timedelta(
			seconds=get_confirmation_threshold_duration()
		):
			incident = Incident("Incident", incident_dict.name)
			incident.confirm()


def resolve_incidents():
	ongoing_incidents = frappe.get_all(
		"Incident",
		filters={
			"status": ("in", ["Validating", "Confirmed", "Acknowledged"]),
		},
		pluck="name",
	)
	for incident_name in ongoing_incidents:
		incident = Incident("Incident", incident_name)
		incident.check_resolved()
		if incident.ignored:
			continue
		if (
			incident.time_to_call_for_help or incident.time_to_call_for_help_again
		) and incident.waited_enough_for_investigator_reactions:
			incident.call_humans()


def on_doctype_update():
	frappe.db.add_index("Incident", ["alert", "server", "status"])
