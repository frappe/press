# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from press.api.callbacks import callback, handle_job_updates
from press.press.doctype.agent_job.test_agent_job import create_test_agent_job
from press.press.doctype.server.test_server import create_test_server

# Server.ip is fetched from the virtual machine, and the test machine has no public IP
SERVER_IP = "198.51.100.7"


class TestAgentJobCallback(IntegrationTestCase):
	def setUp(self):
		self.server = create_test_server()
		frappe.db.set_value("Server", self.server.name, "ip", SERVER_IP)
		self.job = create_test_agent_job(server=self.server.name, job_id=4242)

	def tearDown(self):
		frappe.local.request_ip = None
		frappe.db.rollback()

	def test_callback_from_an_address_that_is_not_a_server_is_not_permitted(self):
		frappe.local.request_ip = "203.0.113.9"
		with self.assertRaisesRegex(frappe.ValidationError, "Not permitted"):
			callback(job_id=str(self.job.job_id))

	def test_callback_from_the_server_ip_queues_the_job_update(self):
		frappe.local.request_ip = SERVER_IP
		with patch("press.api.callbacks.frappe.enqueue") as enqueue:
			callback(job_id=str(self.job.job_id))
		enqueue.assert_called_once_with(
			handle_job_updates, server=self.server.name, job_identifier=str(self.job.job_id)
		)
