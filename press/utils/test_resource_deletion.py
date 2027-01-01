from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.exceptions import ResourceDeletionBlocked
from press.press.doctype.remote_file.remote_file import delete_s3_files
from press.press.doctype.server.server import Server
from press.press.doctype.virtual_disk_snapshot.virtual_disk_snapshot import (
	VirtualDiskSnapshot,
	delete_old_snapshots,
)
from press.press.doctype.virtual_machine.virtual_machine import VirtualMachine


class TestResourceDeletion(FrappeTestCase):
	def setUp(self):
		frappe.db.set_single_value("Press Settings", "block_resource_deletion", 1)

	def tearDown(self):
		frappe.db.rollback()

	def test_block_stops_a_server_archive_before_it_changes_the_server(self):
		server = Mock(doctype="Server", status="Active", virtual_machine=None)
		server.name = "f1.frappe.cloud"

		with self.assertRaises(ResourceDeletionBlocked):
			Server.archive(server)

		server.archive_benches.assert_not_called()

	def test_block_stops_calls_to_the_cloud_provider(self):
		machine, snapshot = Mock(), Mock()

		with self.assertRaises(ResourceDeletionBlocked):
			VirtualMachine.terminate(machine)
		with self.assertRaises(ResourceDeletionBlocked):
			VirtualDiskSnapshot.delete_snapshot(snapshot)

		machine.client.assert_not_called()
		self.assertEqual(snapshot.client.mock_calls, [])

	@patch("boto3.resource")
	def test_block_stops_the_deletion_of_backup_files(self, resource: Mock):
		with self.assertRaises(ResourceDeletionBlocked):
			delete_s3_files({"backups.example.com": ["backup.sql.gz"]})

		resource.assert_not_called()

	@patch("press.press.doctype.virtual_disk_snapshot.virtual_disk_snapshot.frappe.get_all")
	def test_scheduled_cleanup_runs_only_when_there_is_no_block(self, get_all: Mock):
		get_all.return_value = []

		delete_old_snapshots()
		get_all.assert_not_called()

		frappe.db.set_single_value("Press Settings", "block_resource_deletion", 0)
		delete_old_snapshots()
		get_all.assert_called_once()
