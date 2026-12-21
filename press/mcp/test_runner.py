# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import datetime
import json
import unittest
from unittest.mock import patch

from frappe.tests.utils import FrappeTestCase

from press.agent import AgentRequestSkippedException
from press.mcp import frappe_mcp
from press.mcp.runner import AGENT_PAUSED, call_tool


@unittest.skipUnless(frappe_mcp, "the tool registry needs frappe-mcp")
class TestRunner(FrappeTestCase):
	def test_a_result_with_dates_goes_to_the_model_as_text(self):
		result = {"datasets": [{"values": [1.5]}], "labels": [datetime.datetime(2026, 12, 18, 10, 0)]}
		with (
			patch("press.mcp.runner.registry", return_value={"metrics": {}}),
			patch("frappe_mcp.server.tools.run_tool", return_value=result),
		):
			content = call_tool("metrics", "{}")

		self.assertEqual(json.loads(content)["labels"], ["2026-12-18 10:00:00"])

	def test_a_paused_agent_tells_the_model_not_to_retry(self):
		skipped = AgentRequestSkippedException("Previous 1 requests have failed. Try again later.")
		with (
			patch("press.mcp.runner.registry", return_value={"read_bench_code": {}}),
			patch("frappe_mcp.server.tools.run_tool", side_effect=skipped),
		):
			content = call_tool("read_bench_code", "{}")

		self.assertEqual(content, AGENT_PAUSED)
		self.assertIn("Retrying won't help", content)
