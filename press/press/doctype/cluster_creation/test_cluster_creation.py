# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.cluster.test_cluster import create_test_cluster
from press.press.doctype.cluster_creation.cluster_creation import ClusterCreation


def create_test_cluster_creation(source_cluster: str, new_cluster_name: str) -> ClusterCreation:
	return frappe.get_doc(
		{
			"doctype": "Cluster Creation",
			"source_cluster": source_cluster,
			"new_cluster_name": new_cluster_name,
		}
	).insert()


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
