from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.agent import log_window
from press.api import log_browser
from press.api.log_browser import list_logs, read_log
from press.api.tests.test_troubleshoot import sign_in
from press.mcp.test_bench_code import create_bench_record, create_group_record
from press.mcp.whitelisted_tools import api_tool
from press.press.doctype.team.test_team import create_test_team

AGENT = "press.press.doctype.bench.bench.Agent"
LOGS = [{"name": name, "size": 1.0} for name in ("worker.error.log", "ipython.log", "monitor.json.1")]


class TestLogTools(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_team()
		self.bench = create_bench_record(self.team.name, create_group_record(self.team.name))
		sign_in(self.team.user, self.team.name)
		frappe.flags.in_team_context = True

	def tearDown(self):
		frappe.flags.in_team_context = False
		if hasattr(frappe.local, "request"):
			del frappe.local.request
		frappe.set_user("Administrator")
		frappe.db.rollback()

	@patch(AGENT)
	def test_the_list_has_every_log_including_console_and_request_logs(self, agent):
		agent.return_value.get.return_value = LOGS

		logs = list_logs(log_type="bench", doc_name=self.bench)

		self.assertEqual([log["name"] for log in logs], ["worker.error.log", "ipython.log", "monitor.json.1"])

	@patch(AGENT)
	def test_a_read_asks_the_agent_for_the_last_lines_only(self, agent):
		agent.return_value.get.return_value = {"worker.error.log": "a\nb\n"}

		result = read_log(
			log_type="bench", doc_name=self.bench, log_name="worker.error.log", search="Traceback", lines=50
		)

		agent.return_value.get.assert_called_once_with(
			f"benches/{self.bench}/logs/worker.error.log?lines=50&search=Traceback"
		)
		self.assertEqual(result["log"], "worker.error.log")

	@patch(AGENT)
	def test_a_whole_log_from_an_older_agent_is_cut_to_the_last_matching_lines(self, agent):
		text = "".join(f"line {i}\n" if i % 2 else f"Traceback {i}\n" for i in range(1000))
		agent.return_value.get.return_value = {"worker.error.log": text}

		result = read_log(
			log_type="bench", doc_name=self.bench, log_name="worker.error.log", search="traceback", lines=2
		)

		self.assertEqual(result["text"], "Traceback 996\nTraceback 998")

	@patch(AGENT)
	def test_a_long_log_is_cut_to_fit(self, agent):
		agent.return_value.get.return_value = {"worker.error.log": ("x" * 999 + "\n") * 2000}

		result = read_log(log_type="bench", doc_name=self.bench, log_name="worker.error.log", lines=2000)

		self.assertTrue(result["cut_to_fit"])
		self.assertLessEqual(len(result["text"]), log_browser.MAX_LOG_CHARS)

	@patch(AGENT)
	def test_a_secret_typed_in_the_console_is_redacted_before_the_model(self, agent):
		line = 'frappe.db.set_single_value("Press Settings", "troubleshoot_api_key", "abc123")'
		agent.return_value.get.return_value = {"ipython.log": f"In [1]: {line}\n"}

		result = api_tool(read_log)(log_type="bench", doc_name=self.bench, log_name="ipython.log")

		self.assertNotIn("abc123", result["text"])

	@patch(AGENT)
	def test_another_teams_bench_is_refused(self, agent):
		other = create_bench_record(create_test_team().name, "elsewhere")

		with self.assertRaises(frappe.PermissionError):
			read_log(log_type="bench", doc_name=other, log_name="worker.error.log")
		with self.assertRaises(frappe.PermissionError):
			list_logs(log_type="bench", doc_name=other)
		agent.assert_not_called()

	def test_without_lines_or_search_the_agent_path_is_unchanged(self):
		self.assertEqual(log_window("benches/b/logs/x.log", None, None), "benches/b/logs/x.log")
		self.assertEqual(
			log_window("benches/b/logs/x.log", 5, "a b"), "benches/b/logs/x.log?lines=5&search=a+b"
		)
