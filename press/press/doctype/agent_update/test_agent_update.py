# Copyright (c) 2025, Frappe and Contributors
# See license.txt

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
