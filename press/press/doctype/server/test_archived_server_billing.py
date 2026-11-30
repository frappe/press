# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.database_server.database_server import DatabaseServer
from press.press.doctype.database_server.test_database_server import create_test_database_server
from press.press.doctype.server.server import BaseServer, Server
from press.press.doctype.server.test_server import create_test_server
from press.press.doctype.server_plan.test_server_plan import create_test_server_plan
from press.press.doctype.subscription.subscription import Subscription
from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.virtual_machine.virtual_machine import VirtualMachine


def create_billed_server() -> Server:
	plan = create_test_server_plan()
	server = create_test_server(plan=plan.name)  # inserting with a plan creates its subscription
	return Server("Server", server.name)


def create_billed_database_server() -> DatabaseServer:
	server = create_test_database_server()
	server.plan = create_test_server_plan("Database Server").name
	server.team = create_test_team().name
	server.save()  # a team change subscribes the server to its plan
	return DatabaseServer("Database Server", server.name)


def add_on_storage_subscription(server: Server | DatabaseServer) -> Subscription:
	return frappe.get_doc(
		doctype="Subscription",
		team=server.team,
		document_type=server.doctype,
		document_name=server.name,
		plan_type="Server Storage Plan",
		plan=frappe.db.get_value("Server Storage Plan", {"enabled": 1}),
		additional_storage=10,
	).insert()


def subscriptions_of(server: Server | DatabaseServer) -> list[Subscription]:
	return [
		Subscription("Subscription", name)
		for name in frappe.get_all(
			"Subscription", {"document_type": server.doctype, "document_name": server.name}, pluck="name"
		)
	]


def archive(server: Server | DatabaseServer):
	server.status = "Archived"
	server.save()


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
@patch.object(BaseServer, "create_dns_record", new=Mock())
class TestArchivedServerBilling(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_active_server_is_charged(self):
		server = create_billed_server()

		self.assertTrue(server.can_charge_for_subscription())
		self.assertIsNotNone(subscriptions_of(server)[0].create_usage_record())

	def test_archiving_a_server_disables_every_subscription_on_it(self):
		server = create_billed_server()
		other_plan = create_test_server_plan()
		other = frappe.get_doc(  # a leftover subscription on another plan and team
			doctype="Subscription",
			team=create_test_team().name,
			document_type="Server",
			document_name=server.name,
			plan_type="Server Plan",
			plan=other_plan.name,
		).insert()
		server.reload()  # Subscription.on_update saved the server

		archive(server)

		self.assertEqual([s.enabled for s in subscriptions_of(server)], [0, 0])
		self.assertEqual(frappe.db.get_value("Subscription", other.name, "enabled"), 0)

	def test_terminated_virtual_machine_archives_the_server_and_disables_its_subscription(self):
		server = create_billed_server()
		machine = VirtualMachine("Virtual Machine", server.virtual_machine)

		machine.status = "Terminated"
		machine.update_servers()

		self.assertEqual(frappe.db.get_value("Server", server.name, "status"), "Archived")
		self.assertEqual([s.enabled for s in subscriptions_of(server)], [0])

	def test_enabled_subscription_on_archived_server_makes_no_usage_record(self):
		server = create_billed_server()
		archive(server)
		subscription = subscriptions_of(server)[0]
		subscription.db_set("enabled", 1)

		self.assertFalse(Server("Server", server.name).can_charge_for_subscription())
		self.assertIsNone(subscription.create_usage_record())

	def test_team_change_on_archived_server_keeps_its_subscription_disabled(self):
		server = create_billed_server()
		add_on_storage_subscription(server)  # re-enabled by update_subscription whatever the plan
		server.reload()  # Subscription.on_update saved the server
		archive(server)

		server.reload()
		server.team = create_test_team().name
		server.save()

		self.assertEqual([s.enabled for s in subscriptions_of(server)], [0, 0])

	def test_plan_change_on_archived_server_is_refused(self):
		server = create_billed_server()
		archive(server)

		with self.assertRaisesRegex(frappe.ValidationError, "Cannot change the plan of archived Server"):
			frappe.get_doc(
				doctype="Plan Change",
				document_type="Server",
				document_name=server.name,
				from_plan=server.plan,
				to_plan=create_test_server_plan().name,
			).insert()

		self.assertEqual([s.enabled for s in subscriptions_of(server)], [0])

	def test_existing_plan_change_of_archived_server_can_still_be_saved(self):
		server = create_billed_server()
		archive(server)
		plan_change = frappe.get_last_doc("Plan Change", {"document_name": server.name})

		plan_change.save()

		self.assertEqual(plan_change.type, "Initial Plan")

	def test_terminated_virtual_machine_archives_the_database_server_and_disables_its_subscription(self):
		server = create_billed_database_server()
		machine = VirtualMachine("Virtual Machine", server.virtual_machine)

		machine.status = "Terminated"
		machine.update_servers()

		self.assertEqual(frappe.db.get_value("Database Server", server.name, "status"), "Archived")
		self.assertEqual([(s.plan_type, s.enabled) for s in subscriptions_of(server)], [("Server Plan", 0)])

	def test_team_change_on_archived_database_server_keeps_its_subscriptions_disabled(self):
		server = create_billed_database_server()
		add_on_storage_subscription(server)  # re-enabled by update_subscription whatever the plan
		archive(server)

		server.reload()
		server.team = create_test_team().name
		server.save()

		self.assertEqual([s.enabled for s in subscriptions_of(server)], [0, 0])

	def test_archived_database_server_disables_and_stops_billing_its_audit_log_storage(self):
		server = create_billed_database_server()
		server.create_audit_log_subscription()
		audit_log = Subscription("Subscription", server.audit_log_subscription)

		archive(server)
		audit_log.reload()
		self.assertEqual(audit_log.enabled, 0)

		audit_log.db_set("enabled", 1)
		self.assertIsNone(audit_log.create_usage_record())
