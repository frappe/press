# Copyright (c) 2025, Frappe and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase


def create_agent_update(status: str, no_of_servers: int):
	doc = frappe.get_doc(
		{
			"doctype": "Agent Update",
			"status": status,
			"app_server": 1,
			"repo": "github.com/frappe/agent",
			"branch": "master",
			"commit_hash": "abc",
			"servers": [
				{"server": f"f{i}.frappe.cloud", "server_type": "Server", "status": "Pending"}
				for i in range(no_of_servers)
			],
		}
	)
	doc.flags.in_group_split = True
	doc.flags.ignore_links = True
	doc.insert(ignore_permissions=True)
	return doc


class TestAgentUpdateSplit(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_split_moves_servers_to_new_updates(self):
		doc = create_agent_update("Pending", 4)
		doc._split_updates(2)

		batches = frappe.get_all("Agent Update", {"commit_hash": "abc"}, pluck="name")
		self.assertEqual(len(batches), 2)
		for name in batches:
			self.assertEqual(frappe.db.count("Agent Update Server", {"parent": name}), 2)

	def test_form_opened_before_split_cannot_save(self):
		doc = create_agent_update("Pending", 4)
		form = frappe.get_doc("Agent Update", doc.name)  # the form, loaded before the split
		form.flags.ignore_links = True

		frappe.get_doc("Agent Update", doc.name)._split_updates(2)

		# Start saves the form. Without the error, the save moves all 4 rows back.
		self.assertRaises(frappe.TimestampMismatchError, form.save)

	def test_paused_update_can_be_split(self):
		doc = create_agent_update("Paused", 4)
		doc._split_updates(2)
		self.assertEqual(frappe.db.count("Agent Update Server", {"parent": doc.name}), 2)

	def test_split_refused_while_a_server_update_runs(self):
		doc = create_agent_update("Paused", 4)
		doc.servers[0].db_set("status", "Running")
		doc.reload()
		self.assertRaises(frappe.ValidationError, doc._split_updates, 2)


class TestAgentUpdateKillRunningJobs(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def get_play_variable(self, restart_rq_workers: int, kill_running_jobs: int) -> str:
		"""The value of kill_running_jobs that the playbook gets"""
		doc = create_agent_update("Pending", 1)
		doc.restart_rq_workers = restart_rq_workers
		doc.kill_running_jobs = kill_running_jobs
		module = "press.press.doctype.agent_update.agent_update"
		with (
			patch(f"{module}.Ansible") as ansible,
			patch(f"{module}.frappe.get_doc"),
			patch(f"{module}.frappe.db.set_value"),
			patch(f"{module}.frappe.db.commit"),
		):
			doc._run_agent_update_play(doc.servers[0], is_rollback=False)
		return ansible.call_args.kwargs["variables"]["kill_running_jobs"]

	def test_playbook_kills_jobs_only_when_rq_workers_restart(self):
		self.assertEqual(self.get_play_variable(restart_rq_workers=1, kill_running_jobs=1), "true")
		self.assertEqual(self.get_play_variable(restart_rq_workers=1, kill_running_jobs=0), "false")
		# Without the restart, nothing starts the stopped workers again
		self.assertEqual(self.get_play_variable(restart_rq_workers=0, kill_running_jobs=1), "false")

	def test_split_keeps_kill_running_jobs(self):
		doc = create_agent_update("Pending", 4)
		doc.db_set("kill_running_jobs", 1)
		doc._split_updates(2)

		batches = frappe.get_all("Agent Update", {"commit_hash": "abc"}, pluck="kill_running_jobs")
		self.assertEqual(batches, [1, 1])


class TestAgentUpdateCommitInfo(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_reads_the_commit_with_the_token_of_the_agent_repository(self):
		frappe.db.set_single_value("Press Settings", "github_access_token", "other-token")
		frappe.db.set_single_value("Press Settings", "agent_github_access_token", "agent-token")
		doc = create_agent_update("Pending", 1)

		with patch("press.press.doctype.agent_update.agent_update.requests.get") as get:
			get.return_value.json.return_value = {"sha": "abc"}
			self.assertEqual(doc.fetch_commit_hash("master"), "abc")

		self.assertEqual(get.call_args.kwargs["headers"], {"Authorization": "Bearer agent-token"})
