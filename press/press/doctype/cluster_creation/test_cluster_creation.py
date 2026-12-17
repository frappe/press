# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from unittest.mock import MagicMock, patch

import frappe
from frappe.desk.notifications import get_external_links
from frappe.tests.utils import FrappeTestCase
from moto import mock_aws

from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.cluster.cluster import Cluster
from press.press.doctype.cluster.test_cluster import create_test_cluster
from press.press.doctype.cluster_creation.cluster_creation import ClusterCreation
from press.press.doctype.press_job.press_job import PressJob
from press.press.doctype.proxy_server.proxy_server import ProxyServer
from press.press.doctype.release_group.release_group import ReleaseGroup
from press.press.doctype.release_group.test_release_group import create_test_release_group
from press.press.doctype.root_domain.test_root_domain import create_test_root_domain
from press.press.doctype.server_plan.test_server_plan import create_test_server_plan
from press.press.doctype.virtual_machine_image.test_virtual_machine_image import (
	create_test_virtual_machine_image,
)
from press.press.doctype.virtual_machine_image.virtual_machine_image import VirtualMachineImage
from press.utils.test import foreground_enqueue, foreground_enqueue_doc
from press.workflow_engine.doctype.press_workflow.press_workflow import PressWorkflow


def create_test_cluster_creation(
	source_cluster: str, new_cluster_name: str, app_server_count: int = 2
) -> ClusterCreation:
	return frappe.get_doc(
		{
			"doctype": "Cluster Creation",
			"source_cluster": source_cluster,
			"new_cluster_name": new_cluster_name,
			"app_server_count": app_server_count,
		}
	).insert()


def workflow_traceback(creation: ClusterCreation) -> str | None:
	"""Why the workflow of `creation` failed, to explain a failed status assertion."""
	workflow = frappe.db.get_value(
		"Press Workflow", {"linked_doctype": creation.doctype, "linked_docname": str(creation.name)}
	)
	return frappe.db.get_value(
		"Press Workflow Task", {"workflow": workflow, "status": "Failure"}, "traceback"
	)


def finish_press_job_with(status: str):
	"""Fake a server job that ends with `status` the moment it is created."""

	def after_insert(job: PressJob):
		job.db_set("status", status)

	return after_insert


def finish_proxy_setup(flag: str):
	"""Fake a successful Ansible play for a proxy setup step."""

	def setup(proxy: ProxyServer):
		proxy.db_set(flag, 1)

	return setup


@patch.object(ClusterCreation, "after_insert", new=MagicMock())  # don't start provisioning
class TestClusterCreation(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.source = create_test_cluster()

	def tearDown(self):
		frappe.db.rollback()

	def test_creation_is_rejected_when_the_new_cluster_name_is_already_taken(self):
		self.assertRaisesRegex(
			frappe.ValidationError,
			f"Cluster {self.source.name} already exists",
			create_test_cluster_creation,
			self.source.name,
			self.source.name,
		)

	def test_second_creation_from_a_source_cluster_is_rejected_while_one_is_in_progress(self):
		in_progress = create_test_cluster_creation(self.source.name, "Mumbai 2")

		self.assertRaisesRegex(
			frappe.ValidationError,
			f"Cluster Creation {in_progress.name} is already in progress for {self.source.name}",
			create_test_cluster_creation,
			self.source.name,
			"Mumbai 3",
		)

	def test_creation_from_a_source_cluster_is_allowed_after_the_previous_one_finished(self):
		create_test_cluster_creation(self.source.name, "Mumbai 2").db_set("status", "Failure")

		creation = create_test_cluster_creation(self.source.name, "Mumbai 3")

		self.assertEqual(creation.status, "Pending")
		self.assertEqual(creation.app_server_count, 2)

	@patch.object(Cluster, "after_insert", new=MagicMock())  # don't provision on insert
	def test_new_cluster_gets_the_given_name_and_the_settings_of_the_source_cluster(self):
		creation = create_test_cluster_creation(self.source.name, "Mumbai 2")

		creation.create_cluster_record()

		new_cluster = Cluster("Cluster", "Mumbai 2")
		self.assertEqual(creation.new_cluster, "Mumbai 2")
		self.assertEqual(new_cluster.region, self.source.region)
		self.assertEqual(new_cluster.backup_bucket, self.source.backup_bucket)
		self.assertEqual(new_cluster.public, 0)

	@patch.object(PressWorkflow, "after_insert", new=MagicMock())  # don't run the workflow
	def test_connections_show_only_the_workflow_of_the_creation_and_not_of_a_press_job_with_the_same_name(
		self,
	):
		creation = create_test_cluster_creation(self.source.name, "Mumbai 2")
		creation.execute.run_as_workflow()
		frappe.get_doc(
			{
				"doctype": "Press Workflow",
				"linked_doctype": "Press Job",
				"linked_docname": str(creation.name),
				"main_method_name": "execute",
				"main_method_title": "Execute",
			}
		).insert(ignore_links=True)

		connections = get_external_links(
			"Press Workflow", str(creation.name), creation.meta.get_dashboard_data()
		)

		self.assertEqual(connections["count"], 1)


@patch("frappe.enqueue_doc", new=foreground_enqueue_doc)
@patch("frappe.enqueue", new=foreground_enqueue)
@patch("frappe.db.commit", new=lambda: None)  # keep the workflow inside the test transaction
@patch("press.press.doctype.cluster.cluster.boto3.client", new=MagicMock())
@patch.object(Cluster, "check_quota", new=MagicMock(return_value=True))
@patch.object(VirtualMachineImage, "after_insert", new=MagicMock())
@patch.object(ProxyServer, "validate_domains", new=MagicMock())  # avoid TLS certificate validation
@patch.object(ProxyServer, "_setup_ssh_proxy", new=finish_proxy_setup("is_ssh_proxy_setup"))
@patch.object(ProxyServer, "_setup_proxysql", new=finish_proxy_setup("is_proxysql_setup"))
@patch.object(ReleaseGroup, "deploy_on_server", new=MagicMock())  # don't build and deploy benches
class TestClusterCreationWorkflow(FrappeTestCase):
	@mock_aws
	def setUp(self):
		super().setUp()
		root_domain = create_test_root_domain("local.fc.frappe.dev")
		frappe.db.set_single_value("Press Settings", "domain", root_domain.name)
		frappe.db.set_single_value("Press Settings", "ssh_certificate_authority", "Test CA")
		self.source = create_test_cluster(name="Chennai", public=True)
		for series in ("n", "m", "f"):
			create_test_virtual_machine_image(cluster=self.source, series=series)

	def tearDown(self):
		frappe.db.rollback()

	@mock_aws
	@patch.object(PressJob, "after_insert", new=finish_press_job_with("Success"))
	def test_creation_provisions_a_proxy_and_server_pairs_and_keeps_the_new_cluster_private(self):
		frappe.get_doc(
			{"doctype": "Cloud Provider", "name": "AWS EC2", "title": "AWS", "image": "/assets/press/aws.png"}
		).insert(ignore_if_duplicate=True)
		source_plan = create_test_server_plan("Server")
		source_plan.db_set("cluster", self.source.name)
		public_group = create_test_release_group([create_test_app()], public=True)

		creation = create_test_cluster_creation(self.source.name, "Mumbai 2", app_server_count=2)

		creation.reload()
		self.assertEqual(creation.status, "Success", workflow_traceback(creation))
		self.assertEqual(creation.new_cluster, "Mumbai 2")
		# The workflow does not mark the new cluster public for now (89e5559ca)
		self.assertEqual(frappe.db.get_value("Cluster", "Mumbai 2", "public"), 0)
		self.assertEqual(frappe.db.count("Proxy Server", {"cluster": "Mumbai 2"}), 1)
		self.assertEqual(frappe.db.count("Database Server", {"cluster": "Mumbai 2"}), 2)
		app_servers = frappe.get_all(
			"Server",
			{"cluster": "Mumbai 2"},
			["name", "public", "use_for_new_benches", "use_for_new_sites"],
		)
		self.assertEqual(len(app_servers), 2)
		for server in app_servers:
			self.assertEqual((server.public, server.use_for_new_benches, server.use_for_new_sites), (1, 1, 1))
		public_group.reload()
		self.assertCountEqual(
			[row.server for row in public_group.servers], [server.name for server in app_servers]
		)
		self.assertTrue(frappe.db.exists("Server Plan", f"{source_plan.name} - Mumbai 2"))

	@mock_aws
	@patch.object(PressJob, "after_insert", new=finish_press_job_with("Failure"))
	def test_creation_fails_and_keeps_the_new_cluster_private_when_a_server_job_fails(self):
		creation = create_test_cluster_creation(self.source.name, "Mumbai 2")

		creation.reload()
		self.assertEqual(creation.status, "Failure")
		self.assertIn("Proxy server creation job", workflow_traceback(creation))
		self.assertEqual(frappe.db.get_value("Cluster", "Mumbai 2", "public"), 0)
		self.assertEqual(frappe.db.count("Server", {"cluster": "Mumbai 2"}), 0)
