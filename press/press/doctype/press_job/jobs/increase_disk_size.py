from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING

import frappe
from frappe.utils import add_to_date

from press.press.doctype.press_job.press_job import PressJob
from press.workflow_engine.doctype.press_workflow.decorators import flow, task

if TYPE_CHECKING:
	from press.press.doctype.database_server.database_server import DatabaseServer
	from press.press.doctype.server.server import Server

WARNING_INTERVAL_HOURS = 24


class IncreaseDiskSizeJob(PressJob):
	@classmethod
	def should_react_to_alert(cls, server: Server | DatabaseServer, labels: dict) -> bool:
		mountpoint = labels.get("mountpoint")
		if server.can_auto_increase_storage(mountpoint):
			return True

		# Without auto increase the job only warns the team, so do that once a day
		# per mountpoint instead of on every re-fire of the alert.
		link_field = "server" if server.doctype == "Server" else "database_server"
		return not frappe.db.exists(
			"Add On Storage Log",
			{
				link_field: server.name,
				# Same fallback the warning log is written with
				"mountpoint": mountpoint or server.guess_data_disk_mountpoint(),
				"is_warning": True,
				"creation": (">", add_to_date(None, hours=-WARNING_INTERVAL_HOURS)),
			},
		)

	@flow
	def execute(self):
		if not self.increase_disk_size():
			# Nothing was resized, so skip the partition wait and avoid restarting
			# every bench, which would interrupt running jobs and backups.
			return

		provider = self.server_doc.provider
		if provider == "AWS EC2":
			self.wait_for_partition_to_resize_for_aws_ec2()

		elif provider == "OCI":
			self.wait_for_server_to_start_start_oci()
			self.wait_for_server_to_be_accessible_oci()
			self.add_glass_file_oci()

		self.restore_truncated_configs()

		# The Docker volume grows online, and a shared server would restart every customer bench
		if self.server_type == "Server" and not self.server_doc.is_docker_volume(
			self.arguments_dict.labels.get("mountpoint")
		):
			self.restart_active_benches()

	@task
	def increase_disk_size(self) -> bool:
		mountpoint = self.arguments_dict.labels.get("mountpoint")
		return self.server_doc.calculated_increase_disk_size(mountpoint=mountpoint)

	@task
	def wait_for_partition_to_resize_for_aws_ec2(self):
		"""Wait for partition to resize (AWS)"""
		if self.server_doc.provider != "AWS EC2":
			return

		status = frappe.db.get_value(
			"Ansible Play",
			# Only this job's play counts; one from an earlier resize would skip the wait
			{"server": self.server, "play": "Extend EC2 Volume", "creation": (">=", self.creation)},
			"status",
			order_by="creation desc",
		)
		if status == "Success":
			return

		if status == "Failure":
			raise Exception("Failed to extend EC2 volume")

		self.defer_current_task()

	@task
	def wait_for_server_to_start_start_oci(self):
		"""Wait for server to start (OCI)"""
		if self.server_doc.provider != "OCI":
			return

		with suppress(Exception):
			self.virtual_machine_doc.sync()

		if self.virtual_machine_doc.status == "Running":
			return

		self.defer_current_task()

	@task(queue="long", timeout=600)
	def wait_for_server_to_be_accessible_oci(self):
		"""Wait for server to be accessible (OCI)"""
		if self.server_doc.provider != "OCI":
			return

		play = self.server_doc.ping_ansible()
		if play and play.status == "Success":
			return

		self.defer_current_task()

	@task
	def add_glass_file_oci(self):
		"""Add glass file back (OCI)"""
		if self.server_doc.provider != "OCI":
			return

		self.server_doc._add_glass_file()

	@task(queue="long", timeout=3600)
	def restore_truncated_configs(self):
		self.server_doc.restore_truncated_configs()

	@task
	def restart_active_benches(self):
		if self.server_type != "Server":
			return

		self.server_doc._start_active_benches(
			benches=frappe.get_all(
				"Bench",
				{
					"server": self.server,
					"status": "Active",
				},
				pluck="name",
			)
		)
