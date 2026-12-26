# Copyright (c) 2026, Frappe and Contributors
# See license.txt
from __future__ import annotations

import sys
from types import ModuleType
from unittest.mock import Mock, patch

from frappe.tests.utils import FrappeTestCase

from press.utils import raven


class BridgeError(Exception):
	pass


class TestRaven(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.bridge = ModuleType("bridge")
		self.bridge.call = Mock()
		errors = ModuleType("bridge.core.errors")
		errors.BridgeError = BridgeError
		modules = {
			"bridge": self.bridge,
			"bridge.core": ModuleType("bridge.core"),
			"bridge.core.errors": errors,
		}
		for patcher in (patch.dict(sys.modules, modules), patch.object(raven, "log_error")):
			started = patcher.start()
			self.addCleanup(patcher.stop)
		self.log_error = started
		post = patch.object(raven.requests, "post")
		post.start()
		self.addCleanup(post.stop)

	def send(self, apps: list[str]):
		with patch.object(raven.frappe, "get_installed_apps", return_value=apps):
			raven.send_raven_message("Disk is full", "frappe-cloud-server-alerts")

	def test_message_goes_through_bridge_and_not_with_the_api_key(self):
		self.send(["frappe", "press", "bridge"])
		self.bridge.call.assert_called_once_with(
			"frappe_io", "raven.send_message", channel="frappe-cloud-server-alerts", text="Disk is full"
		)
		raven.requests.post.assert_not_called()

	def test_failed_message_is_logged_and_does_not_stop_the_caller(self):
		self.bridge.call.side_effect = BridgeError("frappe_io did not answer")
		self.send(["frappe", "press", "bridge"])
		self.log_error.assert_called_once()

	def test_site_without_bridge_uses_the_api_key(self):
		with patch.object(raven, "send_with_api_key") as send_with_api_key:
			self.send(["frappe", "press"])
		send_with_api_key.assert_called_once_with("Disk is full", "frappe-cloud-server-alerts")
		self.bridge.call.assert_not_called()
