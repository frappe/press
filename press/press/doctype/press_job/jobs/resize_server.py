from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING

import frappe
import requests

from press.agent import AgentRequestSkippedException
from press.press.doctype.agent_job.agent_job import Agent, handle_polled_jobs, poll_random_jobs
from press.press.doctype.press_job.press_job import PressJob
from press.workflow_engine.doctype.press_workflow.decorators import flow, task

if TYPE_CHECKING:
	from press.press.doctype.database_server.database_server import DatabaseServer
	from press.press.doctype.plan_change.plan_change import PlanChange
	from press.press.doctype.server.server import Server
	from press.press.doctype.server_plan.server_plan import ServerPlan
	from press.workflow_engine.doctype.press_workflow.press_workflow import PressWorkflow


class ResizeServerJob(PressJob):
	@flow
	def execute(self):
		self.halt_agent_jobs()
		# self.wait_for_recent_pending_agent_jobs_to_complete()
		self.stop_virtual_machine()
		self.wait_for_virtual_machine_to_stop()

		self.resize_virtual_machine()

		self.start_virtual_machine()
		self.wait_for_virtual_machine_to_start()

		self.wait_for_server_to_be_accessible()
		self.start_agent_jobs()
		self.set_additional_config()
		self.increase_disk_size()
		self.restore_truncated_configs()

	@task
	def halt_agent_jobs(self):
		frappe.db.set_value(self.server_type, self.server_doc.name, "halt_agent_jobs", True)

	@task
	def wait_for_recent_pending_agent_jobs_to_complete(self):
		pending_jobs = frappe.get_all(
			"Agent Job",
			fields=["name", "job_id", "status", "callback_failure_count"],
			filters={
				"status": ("in", ["Pending", "Running"]),
				"job_id": ("!=", 0),
				"server": self.server_doc.name,
				"creation": (">", frappe.utils.add_to_date(None, days=-2)),
				"job_type": ("not in", ("Backup Site", "Fetch Database Table Schema")),
			},
			order_by="job_id",
			ignore_ifnull=True,
		)

		if not pending_jobs:
			return

		agent = Agent(self.server_doc.name, server_type=self.server_type)
		pending_ids = [j.job_id for j in pending_jobs]

		try:
			polled_jobs = poll_random_jobs(agent, pending_ids)
		except (AgentRequestSkippedException, requests.RequestException):
			# Agent is down. Retry a few times, then skip the wait and resize anyway.
			failures = (self.kv.get("agent_poll_failures") or 0) + 1
			self.kv.set("agent_poll_failures", failures)
			if failures < 5:
				self.defer_current_task()
			print(f"Agent unreachable after {failures} attempts, skipping wait\n{frappe.get_traceback()}")
			return

		if not polled_jobs:
			self.defer_current_task()

		handle_polled_jobs(polled_jobs, pending_jobs)
		self.defer_current_task()

	@task
	def start_agent_jobs(self):
		frappe.db.set_value(self.server_type, self.server_doc.name, "halt_agent_jobs", False)

	@task
	def stop_virtual_machine(self):
		with suppress(Exception):
			self.virtual_machine_doc.sync()

		if self.virtual_machine_doc.status == "Stopped":
			return

		self.virtual_machine_doc.stop()

	@task
	def wait_for_virtual_machine_to_stop(self):
		with suppress(Exception):
			self.virtual_machine_doc.sync()

		if self.virtual_machine_doc.status == "Stopped":
			return

		self.defer_current_task()

	@task
	def resize_virtual_machine(self):
		with suppress(Exception):
			self.virtual_machine_doc.sync()

		if (
			self.arguments_dict.get("upgrade_disk", False)
			and self.virtual_machine_doc.machine_type == self.arguments_dict.machine_type
			and self.virtual_machine_doc.root_disk_size >= self.arguments_dict.get("disk", 0)
		):
			return

		self.virtual_machine_doc.resize(
			self.arguments_dict.machine_type, self.arguments_dict.get("upgrade_disk", False)
		)

	@task
	def start_virtual_machine(self):
		with suppress(Exception):
			self.virtual_machine_doc.sync()

			if self.virtual_machine_doc.status == "Running":
				return

		try:
			self.virtual_machine_doc.start()
		except Exception:
			self.defer_current_task()

	@task
	def wait_for_virtual_machine_to_start(self):
		with suppress(Exception):
			self.virtual_machine_doc.sync()

		if self.virtual_machine_doc.status == "Running":
			return

		self.defer_current_task()

	@task
	def wait_for_server_to_be_accessible(self):
		play = self.server_doc.ping_ansible()
		if not play or play.status != "Success":
			self.defer_current_task()

	@task
	def set_additional_config(self):
		if self.server_type not in ["Server", "Database Server"]:
			return

		if self.server_type == "Server" and self.server_doc.is_unified_server:
			server_doc: Server = frappe.get_doc("Server", self.server)
			server_doc.auto_scale_workers()
			db_doc: DatabaseServer = frappe.get_doc("Database Server", self.server)
			db_doc.adjust_memory_config()
		else:
			if self.server_type == "Database Server":
				self.server_doc.adjust_memory_config()
			elif self.server_type == "Server":
				self.server_doc.auto_scale_workers()

	@task(queue="long", timeout=3600)
	def restore_truncated_configs(self):
		self.server_doc.restore_truncated_configs()

	@task
	def increase_disk_size(self):
		if not self.server_doc.plan:
			return

		plan_disk_size = frappe.db.get_value("Server Plan", self.server_doc.plan, "disk")
		if not plan_disk_size or plan_disk_size <= self.virtual_machine_doc.disk_size:
			return

		with suppress(Exception):
			self.server_doc.increase_disk_size(increment=plan_disk_size - self.virtual_machine_doc.disk_size)

	@property
	def machine_is_resized(self) -> bool:
		with suppress(Exception):
			self.virtual_machine_doc.sync()

		return self.virtual_machine_doc.machine_type == self.arguments_dict.machine_type

	def on_press_job_failure(self, workflow: PressWorkflow):
		self.start_virtual_machine()
		self.start_agent_jobs()

		# A later step failed, not the resize. Reverting the plan would bill the
		# team for a size the machine no longer has.
		if self.machine_is_resized:
			return

		# Find out the last plan change of the server
		self.server_doc.reload()

		plan_changes = frappe.get_all(
			"Plan Change",
			{
				"document_type": self.server_type,
				"document_name": self.server,
				"to_plan": self.server_doc.plan,
				"type": ("in", ["Upgrade", "Downgrade"]),
			},
			order_by="timestamp desc",
			limit=1,
		)
		if not plan_changes:
			return

		plan_change: PlanChange = frappe.get_doc("Plan Change", plan_changes[0].name)

		from_plan: ServerPlan = frappe.get_doc("Server Plan", plan_change.from_plan)
		self.server_doc._change_plan(from_plan)
