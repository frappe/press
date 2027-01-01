# Copyright (c) 2021, Frappe and Contributors
# See license.txt

import json
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.root_domain.root_domain import RootDomain


@patch.object(RootDomain, "after_insert", new=Mock())
def create_test_root_domain(
	name: str,
	default_cluster: str = "Default",
):
	root_domain = frappe.get_doc(
		{
			"doctype": "Root Domain",
			"name": name,
			"default_cluster": default_cluster,
			"aws_access_key_id": "a",
			"aws_secret_access_key": "b",
		}
	).insert(ignore_if_duplicate=True)
	root_domain.reload()
	return root_domain


@patch.object(AgentJob, "after_insert", new=Mock())
class TestRootDomain(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def _create_fake_rename_job(self, site_name: str, creation=None):
		from press.press.doctype.database_server.test_database_server import (
			create_test_database_server,
		)
		from press.press.doctype.proxy_server.test_proxy_server import (
			create_test_proxy_server,
		)
		from press.press.doctype.server.test_server import create_test_server

		creation = creation or frappe.utils.now_datetime()
		server = create_test_server(create_test_proxy_server().name, create_test_database_server().name)

		job = frappe.get_doc(
			{
				"doctype": "Agent Job",
				"job_type": "Rename Site",
				"request_data": json.dumps({"new_name": site_name}),
				"server_type": "Server",
				"server": server.name,
				"request_path": "fake/rename/path",
			}
		).insert(ignore_if_duplicate=True)
		job.db_set("creation", creation)

	def test_sites_being_renamed_are_considered_active(self):
		new_site_name = "new_site.frappe.cloud"
		old_site_name = "old_site.frappe.cloud"
		root_domain = create_test_root_domain("frappe.dev")

		self._create_fake_rename_job(new_site_name)
		self._create_fake_rename_job(old_site_name, datetime.now() - timedelta(hours=2))

		self.assertIn(new_site_name, root_domain.get_active_domains())
		self.assertNotIn(old_site_name, root_domain.get_active_domains())

	def test_cname_cleanup_deletes_only_in_own_hosted_zone(self):
		from press.press.doctype.proxy_server.test_proxy_server import create_test_proxy_server

		proxy = create_test_proxy_server(cluster="Mumbai")
		root_domain = create_test_root_domain("sub.parent.test")
		client = root_domain._boto3_client = Mock()
		stale = {"Name": "gone.sub.parent.test.", "Type": "CNAME", "ResourceRecords": [{"Value": proxy.name}]}
		client.get_paginator.return_value.paginate.return_value = [{"ResourceRecordSets": [stale]}]

		# Only the parent zone exists: every record in it would look unused
		client.list_hosted_zones_by_name.return_value = {
			"HostedZones": [{"Name": "parent.test.", "Id": "/hostedzone/PARENT"}]
		}
		root_domain.remove_unused_cname_records()
		client.change_resource_record_sets.assert_not_called()

		client.list_hosted_zones_by_name.return_value = {
			"HostedZones": [{"Name": "sub.parent.test.", "Id": "/hostedzone/OWN"}]
		}
		root_domain.remove_unused_cname_records()
		client.change_resource_record_sets.assert_called_once()
		kwargs = client.change_resource_record_sets.call_args.kwargs
		self.assertEqual(kwargs["HostedZoneId"], "/hostedzone/OWN")
		self.assertEqual(
			kwargs["ChangeBatch"]["Changes"][0]["ResourceRecordSet"]["Name"], "gone.sub.parent.test"
		)
