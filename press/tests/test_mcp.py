# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import importlib
import sys
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

import press.mcp
from press.mcp import MCPNotInstalled

DASHBOARD = "press.mcp.dashboard"


def reload_press_mcp_without_frappe_mcp():
	with patch.dict(sys.modules, {"frappe_mcp": None}):
		return importlib.reload(press.mcp)


class TestMCPNotInstalled(FrappeTestCase):
	def setUp(self):
		# A reload makes a new `dashboard_mcp`, so keep the one that the tools are registered on
		self.modules = {
			module: vars(module).copy() for module in (press.mcp, importlib.import_module(DASHBOARD))
		}

	def tearDown(self):
		for module, attributes in self.modules.items():
			vars(module).update(attributes)

	def test_tool_keeps_the_function(self):
		def tool():
			return "result"

		self.assertIs(MCPNotInstalled().tool()(tool), tool)

	def test_register_keeps_the_function(self):
		def handler():
			return "result"

		self.assertIs(MCPNotInstalled().register()(handler), handler)

	def test_press_mcp_falls_back_when_frappe_mcp_is_missing(self):
		module = reload_press_mcp_without_frappe_mcp()

		self.assertIsInstance(module.dashboard_mcp, module.MCPNotInstalled)

	def test_handler_is_not_an_endpoint_when_frappe_mcp_is_missing(self):
		module = reload_press_mcp_without_frappe_mcp()

		self.assertNotIn(module.handler, frappe.whitelisted)

	def test_tear_down_restores_the_mcp_of_the_tools(self):
		original = press.mcp.dashboard_mcp
		reload_press_mcp_without_frappe_mcp()
		self.tearDown()

		self.assertIs(press.mcp.dashboard_mcp, original)

	def test_tools_import_when_frappe_mcp_is_missing(self):
		reload_press_mcp_without_frappe_mcp()

		dashboard = importlib.reload(importlib.import_module(DASHBOARD))

		self.assertTrue(callable(dashboard.list_doctypes))
