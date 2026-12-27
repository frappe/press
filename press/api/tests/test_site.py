# Copyright (c) 2019, Frappe and Contributors
# See license.txt

import datetime
import json
from unittest.mock import MagicMock, Mock, call, patch

import frappe
import responses
from frappe.tests.utils import FrappeTestCase

from press.agent import Agent
from press.api.site import all, update_config
from press.press.doctype.agent_job.agent_job import AgentJob, poll_pending_jobs
from press.press.doctype.agent_job.test_agent_job import fake_agent_job
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.app_release.test_app_release import create_test_app_release
from press.press.doctype.app_source.test_app_source import create_test_app_source
from press.press.doctype.bench.test_bench import create_test_bench
from press.press.doctype.cluster.test_cluster import create_test_cluster
from press.press.doctype.database_server.test_database_server import (
	create_test_database_server,
)
from press.press.doctype.deploy_candidate_difference.test_deploy_candidate_difference import (
	create_test_deploy_candidate_differences,
)
from press.press.doctype.marketplace_app.test_marketplace_app import (
	create_test_marketplace_app,
)
from press.press.doctype.proxy_server.test_proxy_server import create_test_proxy_server
from press.press.doctype.release_group.test_release_group import (
	create_test_release_group,
	mock_image_size,
)
from press.press.doctype.remote_file.remote_file import RemoteFile
from press.press.doctype.remote_file.test_remote_file import create_test_remote_file
from press.press.doctype.root_domain.test_root_domain import create_test_root_domain
from press.press.doctype.server.test_server import create_test_server
from press.press.doctype.server_plan.test_server_plan import create_test_server_plan
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.site_backup.test_site_backup import create_test_site_backup
from press.press.doctype.site_plan.test_site_plan import create_test_plan
from press.press.doctype.team.test_team import create_test_press_admin_team


def create_site_with_secret(secret: str, team: str):
	frappe.get_doc({"doctype": "Site Config Key", "key": "test_secret", "type": "Password"}).insert()
	site = create_test_site(team=team)
	site.update_config({"test_secret": secret})
	return site


@patch("press.press.doctype.site.site._change_dns_record", new=Mock())
class TestAPISite(FrappeTestCase):
	def setUp(self):
		super().setUp()

		self.team = create_test_press_admin_team()
		self.team.allocate_credit_amount(1000, source="Prepaid Credits", remark="Test")
		self.team.payment_mode = "Prepaid Credits"
		self.team.save()

		self.domain = frappe.db.get_single_value("Press Settings", "domain")
		self.plan = create_test_plan("Site").name

	def tearDown(self):
		frappe.db.rollback()
		frappe.set_user("Administrator")

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_options_contains_only_public_groups_when_private_group_is_not_given(
		self,
	):
		from press.api.site import get_new_site_options

		app = create_test_app()

		group12 = create_test_release_group([app], public=True, frappe_version="Version 12")
		group13 = create_test_release_group([app], public=True, frappe_version="Version 13")
		group14 = create_test_release_group([app], public=True, frappe_version="Version 14")

		server = create_test_server()
		create_test_bench(group=group12, server=server.name)
		create_test_bench(group=group13, server=server.name)
		create_test_bench(group=group14, server=server.name)
		frappe.set_user(self.team.user)
		private_group = create_test_release_group([app], public=False, frappe_version="Version 14")
		create_test_bench(group=private_group, server=server.name)

		options = get_new_site_options()

		for version in options["versions"]:
			if version["name"] == "Version 14":
				self.assertEqual(version["group"]["name"], group14.name)

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_new_fn_creates_site_and_subscription(self):
		from press.api.site import new

		app = create_test_app()
		cluster = create_test_cluster("Default", public=True)
		server = create_test_server(cluster=cluster.name, public=True)
		group = create_test_release_group([app], public=True, servers=[server.name])
		bench = create_test_bench(group=group, server=server.name)
		plan = create_test_plan("Site")

		frappe.set_user(self.team.user)
		new_site = new(
			{
				"name": "testsite",
				"group": group.name,
				"plan": plan.name,
				"apps": [app.name],
				"cluster": bench.cluster,
				"domain": self.domain,
			}
		)

		created_site = frappe.get_last_doc("Site")
		subscription = frappe.get_last_doc("Subscription")
		self.assertEqual(new_site["site"], created_site.name)
		self.assertEqual(subscription.document_name, created_site.name)
		self.assertEqual(subscription.plan, plan.name)
		self.assertTrue(subscription.enabled)
		self.assertEqual(created_site.team, self.team.name)
		self.assertEqual(created_site.bench, bench.name)
		self.assertEqual(created_site.status, "Pending")

	@patch("press.press.doctype.site.site.Site.sync_apps", new=Mock())
	def test_new_site_on_dedicated_server_becomes_active_on_a_dedicated_plan_without_a_rate_limit(self):
		from press.api.site import new

		app = create_test_app()
		server = create_test_server(team=self.team.name)
		create_test_plan("Site", cpu_time=10, dedicated_server_plan=True)
		shared_plan = create_test_plan("Site", cpu_time=2, private_benches=True)
		group = create_test_release_group([app], user=self.team.user, servers=[server.name])
		create_test_bench(group=group, server=server.name)
		frappe.set_user(self.team.user)

		with fake_agent_job(
			{
				"New Site": {"status": "Success"},
				"Update Site Configuration": {"status": "Success"},
				"Add Site to Upstream": {"status": "Success"},
			}
		):
			new(
				{
					"name": "dedicated-site",
					"version": group.version,
					"plan": shared_plan.name,
					"apps": [app.name],
					"cluster": server.cluster,
					"domain": self.domain,
					"server": server.name,
				}
			)
			poll_pending_jobs()

		site = frappe.get_last_doc("Site", {"subdomain": "dedicated-site"})
		new_site_job = frappe.get_last_doc("Agent Job", {"job_type": "New Site", "site": site.name})
		self.assertEqual(site.status, "Active")
		self.assertTrue(frappe.db.get_value("Site Plan", site.plan, "dedicated_server_plan"))
		self.assertEqual(json.loads(site.config)["rate_limit"], {})
		self.assertEqual(json.loads(new_site_job.request_data)["config"]["rate_limit"], {})

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_creating_new_site_with_customized_site_plan_should_allow_only_specified_apps(
		self,
	):
		from press.api.site import new

		frappe_app = create_test_app(name="frappe")
		allowed_app = create_test_app(name="allowed_app")
		disallowed_app = create_test_app(name="disallowed_app")

		cluster = create_test_cluster("Default", public=True)
		root_domain = create_test_root_domain("local.fc.frappe.dev")
		frappe.db.set_single_value("Press Settings", "domain", root_domain.name)

		n1_server = create_test_proxy_server(cluster=cluster.name, domain=root_domain.name)
		f1_server = create_test_server(cluster=cluster.name, proxy_server=n1_server.name, public=True)

		group = create_test_release_group(
			[frappe_app, allowed_app, disallowed_app],
			public=True,
			frappe_version="Version 15",
			servers=[f1_server.name],
		)
		create_test_bench(group=group, server=f1_server.name)

		plan = create_test_plan("Site", allowed_apps=[frappe_app.name, allowed_app.name])

		self.assertRaisesRegex(
			frappe.exceptions.ValidationError,
			f"you can't deploy site with {disallowed_app.name} app",
			new,
			{
				"name": "testsite1",
				"group": group.name,
				"plan": plan.name,
				"apps": [frappe_app.name, allowed_app.name, disallowed_app.name],
				"cluster": cluster.name,
				"domain": self.domain,
			},
		)

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_creating_new_site_with_site_plan_having_no_specified_apps_should_allow_to_install_any_app(
		self,
	):
		from press.api.site import new

		frappe_app = create_test_app(name="frappe")
		another_app = create_test_app(name="another_app")

		cluster = create_test_cluster("Default", public=True)
		root_domain = create_test_root_domain("local.fc.frappe.dev")
		frappe.db.set_single_value("Press Settings", "domain", root_domain.name)

		n1_server = create_test_proxy_server(cluster=cluster.name, domain=root_domain.name)
		f1_server = create_test_server(cluster=cluster.name, proxy_server=n1_server.name, public=True)

		group = create_test_release_group(
			[frappe_app, another_app],
			public=True,
			frappe_version="Version 15",
			servers=[f1_server.name],
		)
		create_test_bench(group=group, server=f1_server.name)

		plan = create_test_plan("Site", allowed_apps=[])

		site = new(
			{
				"name": "testsite",
				"group": group.name,
				"plan": plan.name,
				"apps": [frappe_app.name, another_app.name],
				"cluster": cluster.name,
				"domain": self.domain,
			}
		)
		self.assertEqual(site["site"], "testsite.fc.dev")

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_creating_new_site_with_specified_release_groups_should_deploy_site_on_some_bench_which_is_configured_in_site_plan(
		self,
	):
		from press.api.site import new

		cluster = create_test_cluster("Default", public=True)
		root_domain = create_test_root_domain("local.fc.frappe.dev")
		frappe.db.set_single_value("Press Settings", "domain", root_domain.name)

		frappe_app = create_test_app(name="frappe")

		n1_server = create_test_proxy_server(cluster=cluster.name, domain=root_domain.name)
		f1_server = create_test_server(cluster=cluster.name, proxy_server=n1_server.name, public=True)
		n2_server = create_test_proxy_server(cluster=cluster.name, domain=root_domain.name)
		f2_server = create_test_server(cluster=cluster.name, proxy_server=n2_server.name, public=True)

		rg1 = create_test_release_group(
			[frappe_app], public=True, frappe_version="Version 15", servers=[f1_server.name]
		)
		create_test_bench(group=rg1, server=f1_server.name)

		rg2 = create_test_release_group(
			[frappe_app], public=True, frappe_version="Version 15", servers=[f2_server.name]
		)
		rg2_bench = create_test_bench(group=rg2, server=f2_server.name)

		plan = create_test_plan("Site", allowed_apps=[], release_groups=[rg2.name])

		"""
		Try to deploy the site in rg1
		But, due to restrictions on Site Plan, it should deploy on rg2
		"""

		site_name = new(
			{
				"name": "testsite1",
				"group": rg1.name,
				"plan": plan.name,
				"apps": [frappe_app.name],
				"cluster": cluster.name,
				"domain": self.domain,
				"version": "Version 15",
			}
		)["site"]
		site = frappe.get_doc("Site", site_name)

		self.assertEqual(site.group, rg2.name)
		self.assertEqual(site.bench, rg2_bench.name)

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_creating_new_site_with_no_specified_release_group_should_deploy_site_on_some_bench_which_is_not_used_for_customized_site_plan(
		self,
	):
		from press.api.site import new

		cluster = create_test_cluster("Default", public=True)
		root_domain = create_test_root_domain("local.fc.frappe.dev")
		frappe.db.set_single_value("Press Settings", "domain", root_domain.name)

		frappe_app = create_test_app(name="frappe")

		n1_server = create_test_proxy_server(cluster=cluster.name, domain=root_domain.name)
		f1_server = create_test_server(cluster=cluster.name, proxy_server=n1_server.name, public=True)
		n2_server = create_test_proxy_server(cluster=cluster.name, domain=root_domain.name)
		f2_server = create_test_server(cluster=cluster.name, proxy_server=n2_server.name, public=True)

		rg1 = create_test_release_group(
			[frappe_app], public=True, frappe_version="Version 15", servers=[f1_server.name]
		)
		rg1_bench = create_test_bench(group=rg1, server=f1_server.name)

		rg2 = create_test_release_group(
			[frappe_app], public=True, frappe_version="Version 15", servers=[f2_server.name]
		)
		create_test_bench(group=rg2, server=f2_server.name)

		plan = create_test_plan("Site", allowed_apps=[], release_groups=[], plan_title="Unlimited Plan")
		create_test_plan("Site", allowed_apps=[], release_groups=[rg2.name], plan_title="Tiny Plan")

		"""
		Try to deploy the site in rg1
		It should deploy on rg1 benches
		"""

		site_name = new(
			{
				"name": "testsite1",
				"group": rg1.name,
				"plan": plan.name,
				"apps": [frappe_app.name],
				"cluster": cluster.name,
				"domain": self.domain,
			}
		)["site"]
		site = frappe.get_doc("Site", site_name)

		self.assertEqual(site.group, rg1.name)
		self.assertEqual(site.bench, rg1_bench.name)

		"""
		Try to deploy the site in rg2
		It should raise error
		"""
		self.assertRaisesRegex(
			frappe.exceptions.ValidationError,
			f"Site can't be deployed on this release group {rg2.name} due to restrictions",
			new,
			{
				"name": "testsite2",
				"group": rg2.name,
				"plan": plan.name,
				"apps": [frappe_app.name],
				"cluster": cluster.name,
				"domain": self.domain,
			},
		)

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_get_fn_returns_site_details(self):
		from press.api.site import get

		bench = create_test_bench()
		group = frappe.get_last_doc("Release Group", {"name": bench.group})
		frappe.set_user(self.team.user)
		site = create_test_site(bench=bench.name, subscription_plan=self.plan)
		site.reload()
		site_details = get(site.name)
		self.assertEqual(site_details["name"], site.name)
		self.assertDictEqual(
			{
				"name": site.name,
				"host_name": site.host_name,
				"status": site.status,
				"archive_failed": bool(site.archive_failed),
				"trial_end_date": site.trial_end_date,
				"setup_wizard_complete": site.setup_wizard_complete,
				"group": None,  # because group is public
				"team": site.team,
				"frappe_version": group.version,
				"latest_frappe_version": frappe.db.get_value(
					"Frappe Version", {"status": "Stable"}, order_by="name desc"
				),
				"group_public": group.public,
				"server": site.server,
				"server_region_info": frappe.db.get_value(
					"Cluster", site.cluster, ["title", "image"], as_dict=True
				),
				"can_change_plan": True,
				"hide_config": site.hide_config,
				"communication_infos": [],
				"info": {
					"auto_updates_enabled": True,
					"created_on": site.creation,
					"last_deployed": None,
					"owner": {
						"first_name": "Frappe",
						"last_name": None,
						"user_image": None,
					},
				},
				"ip": frappe.get_last_doc("Proxy Server").ip,
				"site_tags": [{"name": x.tag, "tag": x.tag_name} for x in site.tags],
				"tags": frappe.get_all(
					"Press Tag",
					{"team": self.team.name, "doctype_name": "Site"},
					["name", "tag"],
				),
				"pending_for_long": False,
				"site_migration": None,
				"version_upgrade": None,
			},
			site_details,
		)

	@patch(
		"press.press.doctype.app_release_difference.app_release_difference.Github",
		new=MagicMock(),
	)
	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def _setup_site_update(self):
		version = "Version 13"
		app = create_test_app()
		group = create_test_release_group([app], frappe_version=version)
		self.bench1 = create_test_bench(group=group)

		create_test_app_release(
			app_source=frappe.get_doc("App Source", group.apps[0].source),
		)  # creates pull type release diff only but args are same

		self.bench2 = create_test_bench(group=group, server=self.bench1.server)

		self.assertNotEqual(self.bench1, self.bench2)
		# No need to create app release differences as it'll get autofilled by geo.json
		create_test_deploy_candidate_differences(self.bench2.candidate)  # for site update to be available

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_check_for_updates_shows_update_available_when_site_update_available(self):
		from press.api.site import check_for_updates

		self._setup_site_update()
		frappe.set_user(self.team.user)
		site = create_test_site(bench=self.bench1.name, subscription_plan=self.plan)
		out = check_for_updates(site.name)
		self.assertEqual(out["update_available"], True)

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_check_for_updates_shows_update_unavailable_when_no_new_bench(self):
		from press.api.site import check_for_updates

		bench = create_test_bench()

		frappe.set_user(self.team.user)
		site = create_test_site(bench=bench.name, subscription_plan=self.plan)
		out = check_for_updates(site.name)
		self.assertEqual(out["update_available"], False)

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_installed_apps_returns_installed_apps_of_site(self):
		from press.api.site import installed_apps

		app1 = create_test_app()
		app2 = create_test_app("erpnext", "ERPNext")
		group = create_test_release_group([app1, app2])
		bench = create_test_bench(group=group)

		frappe.set_user(self.team.user)
		site = create_test_site(bench=bench.name, subscription_plan=self.plan)
		out = installed_apps(site.name)
		self.assertEqual(len(out), 2)
		self.assertEqual(out[0]["name"], group.apps[0].source)
		self.assertEqual(out[1]["name"], group.apps[1].source)
		self.assertEqual(out[0]["app"], group.apps[0].app)
		self.assertEqual(out[1]["app"], group.apps[1].app)

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_available_apps_shows_apps_installed_in_bench_but_not_in_site(self):
		from press.api.site import available_apps

		app1 = create_test_app()
		app2 = create_test_app("erpnext", "ERPNext")
		app3 = create_test_app("insights", "Insights")
		group = create_test_release_group([app1, app2])
		bench = create_test_bench(group=group)

		group2 = create_test_release_group([app1, app3])
		create_test_bench(group=group2, server=bench.server)  # app3 shouldn't show in available_apps

		frappe.set_user(self.team.user)
		site = create_test_site(bench=bench.name, apps=[app1.name], subscription_plan=self.plan)
		out = available_apps(site.name)
		self.assertEqual(len(out), 1)
		self.assertEqual(out[0]["name"], group.apps[1].source)
		self.assertEqual(out[0]["app"], group.apps[1].app)

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	@patch.object(Agent, "get", mock_image_size(0))
	def test_available_apps_marks_apps_on_a_newer_bench_of_the_group_as_needs_update(self):
		from press.api.site import available_apps

		app1 = create_test_app()
		app2 = create_test_app("insights", "Insights")
		group = create_test_release_group([app1])
		old_bench = create_test_bench(
			group=group, creation=frappe.utils.add_days(frappe.utils.now_datetime(), -1)
		)
		group.append("apps", {"app": app2.name, "source": create_test_app_source(group.version, app2).name})
		group.save()
		create_test_bench(group=group, server=old_bench.server)

		frappe.set_user(self.team.user)
		site = create_test_site(bench=old_bench.name, apps=[app1.name], subscription_plan=self.plan)
		out = available_apps(site.name)

		self.assertEqual([row["app"] for row in out], [app2.name])
		self.assertTrue(out[0]["needs_update"])

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	@patch.object(Agent, "get", mock_image_size(0))
	def test_available_apps_ignores_apps_on_an_older_bench_of_the_group(self):
		from press.api.site import available_apps

		app1 = create_test_app()
		app2 = create_test_app("insights", "Insights")
		group = create_test_release_group([app1, app2])
		older_bench = create_test_bench(
			group=group, creation=frappe.utils.add_days(frappe.utils.now_datetime(), -1)
		)
		group.remove(group.apps[1])
		group.save()
		bench = create_test_bench(group=group, server=older_bench.server)

		frappe.set_user(self.team.user)
		site = create_test_site(bench=bench.name, apps=[app1.name], subscription_plan=self.plan)

		self.assertEqual(available_apps(site.name), [])

	def test_get_backup_link_scopes_backup_to_site(self):
		from press.api.site import get_backup_link

		frappe.set_user("Administrator")
		attacker_site = create_test_site(team=self.team.name)
		victim_team = create_test_press_admin_team()
		victim_site = create_test_site(team=victim_team.name)
		victim_backup = create_test_site_backup(site=victim_site.name)
		frappe.set_user(self.team.user)
		# protected loads the team with get_doc, so load it before get_doc is faked
		frappe.local._current_team = None
		frappe.local.team()

		def fake_get_doc(doctype, name):
			self.assertEqual(doctype, "Remote File")
			if not name:
				raise frappe.DoesNotExistError
			return Mock(download_link="http://test.com")

		with (
			self.assertRaises(frappe.DoesNotExistError),
			patch("press.api.site.frappe.get_doc", side_effect=fake_get_doc),
			patch("press.api.site.frappe.db.get_value", wraps=frappe.db.get_value) as mock_get_value,
		):
			get_backup_link(attacker_site.name, victim_backup.name, "database")

		mock_get_value.assert_any_call(
			"Site Backup",
			{"name": victim_backup.name, "site": attacker_site.name},
			"remote_database_file",
		)

	def test_get_backup_link_rejects_invalid_file_type(self):
		from press.api.site import get_backup_link

		frappe.set_user("Administrator")
		site = create_test_site(team=self.team.name)
		backup = create_test_site_backup(site=site.name)
		frappe.set_user(self.team.user)

		with self.assertRaisesRegex(frappe.ValidationError, "Invalid file type"):
			get_backup_link(site.name, backup.name, "logs")

	def test_check_dns_(self):
		pass

	@patch("press.agent.Agent.get_site_apps")
	def test_install_app_adds_to_app_list_only_on_successful_job(self, mock_get_site_apps):
		from press.api.site import install_app

		app = create_test_app()
		app2 = create_test_app("erpnext", "ERPNext")
		group = create_test_release_group([app, app2])
		bench = create_test_bench(group=group)

		frappe.set_user(self.team.user)
		site = create_test_site(bench=bench.name, apps=[app.name], subscription_plan=self.plan)
		with fake_agent_job("Install App on Site", "Success"):
			install_app(site.name, app2.name)
			mock_get_site_apps.return_value = [app.name, app2.name]
			poll_pending_jobs()
		site.reload()
		self.assertEqual(len(site.apps), 2)
		self.assertEqual(site.status, "Active")

		site = create_test_site(bench=bench.name, apps=[app.name], subscription_plan=self.plan)
		with fake_agent_job("Install App on Site", "Failure"):
			install_app(site.name, app2.name)
			mock_get_site_apps.return_value = [app.name]
			poll_pending_jobs()
		site.reload()
		self.assertEqual(len(site.apps), 1)
		self.assertEqual(site.status, "Active")

	@patch("press.agent.Agent.get_site_apps")
	def test_uninstall_app_removes_from_list_only_on_success(self, mock_get_site_apps):
		from press.api.site import uninstall_app

		app = create_test_app()
		app2 = create_test_app("erpnext", "ERPNext")
		group = create_test_release_group([app, app2])
		bench = create_test_bench(group=group)

		frappe.set_user(self.team.user)
		site = create_test_site(bench=bench.name, apps=[app.name, app2.name], subscription_plan=self.plan)
		with fake_agent_job("Uninstall App from Site", "Success"):
			uninstall_app(site.name, app2.name)
			mock_get_site_apps.return_value = [app.name]
			poll_pending_jobs()

		site.reload()
		self.assertEqual(len(site.apps), 1)
		self.assertEqual(site.status, "Active")

		site = create_test_site(bench=bench.name, apps=[app.name, app2.name], subscription_plan=self.plan)
		with fake_agent_job("Uninstall App from Site", "Failure"):
			uninstall_app(site.name, app2.name)
			mock_get_site_apps.return_value = [app.name, app2.name]
			poll_pending_jobs()
		site.reload()
		self.assertEqual(len(site.apps), 2)
		self.assertEqual(site.status, "Active")

	@patch.object(RemoteFile, "exists", new=Mock(return_value=True))
	@patch.object(RemoteFile, "download_link", new="http://test.com")
	def test_restore_job_updates_apps_table_with_output_from_job(self):
		from press.api.site import restore

		app = create_test_app()
		app2 = create_test_app("erpnext", "ERPNext")
		app3 = create_test_app("insights", "Insights")
		group = create_test_release_group([app, app2, app3])
		bench = create_test_bench(group=group)

		frappe.set_user(self.team.user)
		site = create_test_site(bench=bench.name, apps=[app.name, app2.name], subscription_plan=self.plan)
		database = create_test_remote_file(site.name).name
		public = create_test_remote_file(site.name).name
		private = create_test_remote_file(site.name).name

		self.assertEqual(len(site.apps), 2)
		self.assertEqual(site.apps[0].app, "frappe")
		self.assertEqual(site.apps[1].app, "erpnext")
		self.assertEqual(site.status, "Active")

		with fake_agent_job(
			"Restore Site",
			"Success",
			data=frappe._dict(
				output="""frappe	15.0.0-dev HEAD
insights 0.8.3	    HEAD
"""
			),
		):
			restore(
				site.name,
				{
					"database": database,
					"public": public,
					"private": private,
				},
			)
			poll_pending_jobs()

		site.reload()
		self.assertEqual(len(site.apps), 2)
		self.assertEqual(site.apps[0].app, "frappe")
		self.assertEqual(site.apps[1].app, "insights")
		self.assertEqual(site.status, "Active")

	@patch.object(RemoteFile, "exists", new=Mock(return_value=True))
	@patch.object(RemoteFile, "download_link", new="http://test.com")
	def test_restore_job_updates_apps_table_when_only_frappe_is_installed(self):
		from press.api.site import restore

		app = create_test_app()
		app2 = create_test_app("erpnext", "ERPNext")
		group = create_test_release_group([app, app2])
		bench = create_test_bench(group=group)

		frappe.set_user(self.team.user)
		site = create_test_site(bench=bench.name, apps=[app.name, app2.name], subscription_plan=self.plan)
		database = create_test_remote_file(site.name).name
		public = create_test_remote_file(site.name).name
		private = create_test_remote_file(site.name).name

		self.assertEqual(len(site.apps), 2)
		self.assertEqual(site.apps[0].app, "frappe")
		self.assertEqual(site.apps[1].app, "erpnext")
		self.assertEqual(site.status, "Active")

		with fake_agent_job(
			"Restore Site", "Success", data=frappe._dict(output="""frappe 15.0.0-dev HEAD""")
		):
			restore(
				site.name,
				{
					"database": database,
					"public": public,
					"private": private,
				},
			)
			poll_pending_jobs()

		site.reload()
		self.assertEqual(len(site.apps), 1)
		self.assertEqual(site.apps[0].app, "frappe")
		self.assertEqual(site.status, "Active")

	@patch.object(RemoteFile, "exists", new=Mock(return_value=True))
	@patch.object(RemoteFile, "download_link", new="http://test.com")
	def test_restore_of_deactivated_site_turns_off_maintenance_mode_and_activates_it_on_proxy(self):
		from press.api.site import restore

		bench = create_test_bench(group=create_test_release_group([create_test_app()]))
		frappe.set_user(self.team.user)
		site = create_test_site(bench=bench.name, subscription_plan=self.plan)
		database = create_test_remote_file(site.name).name
		with fake_agent_job(
			{
				"Update Site Configuration": {"status": "Success"},
				"Update Site Status": {"status": "Success"},
				"Restore Site": {"status": "Success", "data": frappe._dict(output="frappe 15.0.0-dev HEAD")},
			}
		):
			site.deactivate()
			site.save()
			restore(site.name, {"database": database})
			poll_pending_jobs()

		site.reload()
		self.assertEqual(site.status, "Active")
		self.assertEqual(site.get_config_value_for_key("maintenance_mode"), 0)
		proxy_statuses = frappe.get_all(
			"Agent Job",
			{"job_type": "Update Site Status", "site": site.name},
			pluck="request_data",
			order_by="creation asc",
		)
		self.assertEqual(
			[json.loads(data)["status"] for data in proxy_statuses], ["deactivated", "activated"]
		)

	@patch.object(RemoteFile, "exists", new=Mock(return_value=True))
	@patch.object(RemoteFile, "download_link", new="http://test.com")
	def test_restore_of_suspended_site_by_support_keeps_it_suspended_and_unbilled(self):
		from press.api.site import restore

		bench = create_test_bench(group=create_test_release_group([create_test_app()]))
		site = create_test_site(bench=bench.name, subscription_plan=create_test_plan("Site").name)
		subscription = {"document_type": "Site", "document_name": site.name}
		database = create_test_remote_file(site.name).name
		with fake_agent_job(
			{
				"Update Site Configuration": {"status": "Success"},
				"Update Site Status": {"status": "Success"},
				"Restore Site": {"status": "Success", "data": frappe._dict(output="frappe 15.0.0-dev HEAD")},
			}
		):
			site.suspend()
			site.save()
			restore(site.name, {"database": database})
			self.assertTrue(frappe.db.get_value("Subscription", subscription, "enabled"))
			poll_pending_jobs()

		site.reload()
		self.assertEqual(site.status, "Suspended")
		self.assertEqual(site.get_config_value_for_key("maintenance_mode"), 1)
		self.assertFalse(frappe.db.get_value("Subscription", subscription, "enabled"))
		proxy_statuses = frappe.get_all(
			"Agent Job",
			{"job_type": "Update Site Status", "site": site.name},
			pluck="request_data",
		)
		self.assertEqual([json.loads(data)["status"] for data in proxy_statuses], ["suspended"])

	def test_restore_that_never_reached_the_server_keeps_a_deactivated_site_inactive(self):
		from press.press.doctype.site.site import process_restore_job_update

		bench = create_test_bench(group=create_test_release_group([create_test_app()]))
		site = create_test_site(bench=bench.name)
		with fake_agent_job(
			{
				"Update Site Configuration": {"status": "Success"},
				"Update Site Status": {"status": "Success"},
			}
		):
			site.deactivate()
			site.save()
		site.db_set("status", "Pending")  # as restore_site does

		process_restore_job_update(frappe._dict(site=site.name, status="Delivery Failure"))

		self.assertEqual(frappe.db.get_value("Site", site.name, "status"), "Inactive")

	def test_restore_that_never_reached_the_server_keeps_a_suspended_site_suspended_and_unbilled(self):
		from press.press.doctype.site.site import process_restore_job_update

		bench = create_test_bench(group=create_test_release_group([create_test_app()]))
		site = create_test_site(bench=bench.name, subscription_plan=create_test_plan("Site").name)
		subscription = {"document_type": "Site", "document_name": site.name}
		with fake_agent_job(
			{
				"Update Site Configuration": {"status": "Success"},
				"Update Site Status": {"status": "Success"},
			}
		):
			site.suspend()
			site.save()
		site.status = "Pending"  # as restore_site does
		site.save()
		self.assertTrue(frappe.db.get_value("Subscription", subscription, "enabled"))

		process_restore_job_update(frappe._dict(site=site.name, status="Delivery Failure"))

		self.assertEqual(frappe.db.get_value("Site", site.name, "status"), "Suspended")
		self.assertFalse(frappe.db.get_value("Subscription", subscription, "enabled"))

	@patch.object(RemoteFile, "exists", new=Mock(return_value=True))
	@patch.object(RemoteFile, "download_link", new="http://test.com")
	@patch("press.press.doctype.site.site.marketplace_app_hook")
	def test_restore_job_runs_marketplace_hooks_for_apps_found_in_backup(
		self, mock_marketplace_app_hook: Mock
	):
		from press.api.site import restore

		app = create_test_app()
		app2 = create_test_app("erpnext", "ERPNext")
		create_test_marketplace_app("erpnext")
		app3 = create_test_app("insights", "Insights")
		create_test_marketplace_app("insights")
		group = create_test_release_group([app, app2, app3])
		bench = create_test_bench(group=group)

		frappe.set_user(self.team.user)
		site = create_test_site(bench=bench.name, apps=[app.name, app2.name], subscription_plan=self.plan)
		database = create_test_remote_file(site.name).name
		public = create_test_remote_file(site.name).name
		private = create_test_remote_file(site.name).name

		self.assertEqual(len(site.apps), 2)
		self.assertEqual(site.apps[0].app, "frappe")
		self.assertEqual(site.apps[1].app, "erpnext")
		self.assertEqual(site.status, "Active")

		with fake_agent_job(
			"Restore Site",
			"Success",
			data=frappe._dict(
				output="""frappe	15.0.0-dev HEAD
insights 0.8.3	    HEAD
"""
			),
		):
			restore(
				site.name,
				{
					"database": database,
					"public": public,
					"private": private,
				},
			)
			poll_pending_jobs()

		mock_marketplace_app_hook.assert_has_calls(
			[
				call(app="insights", site=site, op="install"),
				call(app="erpnext", site=site, op="uninstall"),
			]
		)

	@patch.object(RemoteFile, "exists", new=Mock(return_value=True))
	@patch.object(RemoteFile, "download_link", new="http://test.com")
	def test_new_site_from_backup_job_updates_apps_table_with_output_from_job(self):
		from press.api.site import new

		app = create_test_app()
		app2 = create_test_app("erpnext", "ERPNext")
		group = create_test_release_group([app, app2])
		plan = create_test_plan("Site")
		create_test_bench(group=group, public_server=True)
		subdomain = "testsite"

		# frappe.set_user(self.team.user) # can't this due to weird perm error with ignore_perimssions in new site
		database = create_test_remote_file().name
		public = create_test_remote_file().name
		private = create_test_remote_file().name
		with (
			fake_agent_job(
				"New Site from Backup",
				"Success",
				data=frappe._dict(
					output="""frappe	15.0.0-dev HEAD
erpnext 0.8.3	    HEAD
"""
				),
			),
			fake_agent_job(
				"Add Site to Upstream",
				"Success",
			),
		):
			new(
				{
					"name": subdomain,
					"group": group.name,
					"plan": plan.name,
					"apps": [app.name],  # giving 1 app only
					"files": {
						"database": database,
						"public": public,
						"private": private,
					},
					"cluster": "Default",
					"domain": self.domain,
				}
			)
			poll_pending_jobs()

		site = frappe.get_last_doc("Site", {"subdomain": subdomain})
		self.assertEqual(len(site.apps), 2)
		self.assertEqual(site.apps[0].app, "frappe")
		self.assertEqual(site.apps[1].app, "erpnext")
		self.assertEqual(site.status, "Active")

	def test_version_upgrade_api_upgrades_site(self):
		from press.api.site import get_private_groups_for_upgrade, version_upgrade
		from press.press.doctype.site_update.site_update import process_update_site_job_update

		app = create_test_app()
		server = create_test_server()

		v14_group = create_test_release_group([app], frappe_version="Version 14")
		v14_group.append(
			"servers",
			{
				"server": server.name,
			},
		)
		v14_group.save()

		v15_group = create_test_release_group([app], frappe_version="Version 15")
		v15_group.append(
			"servers",
			{
				"server": server.name,
			},
		)
		v15_group.save()

		v14_bench = create_test_bench(group=v14_group, server=server.name)
		create_test_bench(group=v15_group, server=server.name)
		site = create_test_site(bench=v14_bench.name)

		self.assertEqual(
			get_private_groups_for_upgrade(site.name, v14_group.version),
			[
				{"name": v15_group.name, "title": v15_group.title},
			],
		)

		with fake_agent_job(
			"Update Site Migrate",
			"Success",
			steps=[{"name": "Move Site", "status": "Success"}],
		):
			version_upgrade(site.name, v15_group.name)

			responses.get(
				f"https://{site.host_name}/",
				status=200,
			)
			poll_pending_jobs()

			site_update = frappe.get_last_doc("Site Update")
			job = frappe.get_doc("Agent Job", site_update.update_job)

			process_update_site_job_update(job)

		site.reload()
		site_version = frappe.db.get_value("Release Group", site.group, "version")
		self.assertEqual(site_version, v15_group.version)

	def test_private_bench_for_site_upgrade_keeps_the_app_order_of_the_current_group(self):
		from press.api.site import create_private_bench_for_site_upgrade

		frappe_app = create_test_app()
		erpnext = create_test_app("erpnext", "ERPNext")
		custom_app = create_test_app("custom_app", "Custom App")
		group = create_test_release_group([frappe_app, erpnext, custom_app])
		# The child doctype sorts by modified desc, so a newer row moves ahead of erpnext
		frappe.db.set_value(
			"Release Group App", group.apps[2].name, "modified", frappe.utils.add_days(None, 1)
		)
		site = create_test_site(bench=create_test_bench(group=group).name)

		compatible_sources = {app.app: app.source for app in group.apps}
		with (
			patch(
				"press.api.site.get_compatible_public_apps_and_sources", return_value=({}, compatible_sources)
			),
			patch(
				"press.press.doctype.release_group.release_group.new_release_group",
				side_effect=Exception("stop before the deploy"),
			) as new_release_group,
			self.assertRaises(frappe.ValidationError),
		):
			create_private_bench_for_site_upgrade(site.name, group.version, "Next version")

		self.assertEqual(
			[app["app"] for app in new_release_group.call_args.kwargs["apps"]],
			["frappe", "erpnext", "custom_app"],
		)

	@patch(
		"press.press.doctype.agent_job.agent_job.process_site_migration_job_update",
		new=Mock(),
	)
	@patch("press.press.doctype.site_migration.site_migration.frappe.db.commit", new=MagicMock)
	@patch.object(Agent, "get", mock_image_size(3))
	def test_site_change_server(self):
		from press.api.site import (
			change_server,
			change_server_options,
			is_server_added_in_group,
		)
		from press.utils import get_current_team

		app = create_test_app()
		team = get_current_team()
		server = create_test_server(team=team)

		group = create_test_release_group([app])
		group.append(
			"servers",
			{
				"server": server.name,
			},
		)
		group.save()

		bench = create_test_bench(group=group, server=server.name)
		other_server = create_test_server(team=team)
		create_test_bench(group=group, server=other_server.name)

		group.append(
			"servers",
			{
				"server": other_server.name,
			},
		)
		group.save()

		site = create_test_site(bench=bench.name)

		self.assertEqual(
			change_server_options(site.name),
			{"servers": [{"name": other_server.name, "title": None}], "estimated_duration": None},
		)

		self.assertEqual(
			is_server_added_in_group(site.name, other_server.name),
			True,
		)

		with fake_agent_job("Update Site Migrate") and fake_agent_job("Backup Site"):
			responses.post(
				f"https://{site.server}:443/agent/benches/{site.bench}/sites/{site.host_name}/config",
				json={"jobs": []},
				status=200,
			)

			change_server(site.name, other_server.name)
			site_migration = frappe.get_last_doc("Site Migration")
			site_migration.update_site_record_fields()

		site.reload()
		self.assertEqual(site.server, other_server.name)

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_update_config_masks_password_values_in_its_response(self):
		site = create_site_with_secret("s3cret", self.team.name)

		response = update_config(site.name, [{"key": "test_secret", "value": "*******", "type": "Password"}])

		self.assertEqual({row.key: row.value for row in response}["test_secret"], "*******")
		site.reload()
		self.assertEqual(json.loads(site.config)["test_secret"], "s3cret")

	def test_uploaded_backup_info_rejects_path_outside_team_prefix(self):
		from press.api.site import uploaded_backup_info
		from press.press.doctype.remote_file.remote_file import get_team_prefix

		frappe.db.set_single_value("Press Settings", "remote_uploads_bucket", "test-remote-uploads")
		frappe.set_user(self.team.user)

		with self.assertRaises(frappe.PermissionError) as context:
			uploaded_backup_info(
				file="database.sql.gz",
				path=f"{get_team_prefix('victim@example.com')}/1_2/database.sql.gz",
				type="application/x-gzip",
				size=1024,
			)

		self.assertIn("is not under this team's upload prefix", str(context.exception))

	def test_uploaded_backup_info_accepts_path_under_own_prefix(self):
		from press.api.site import uploaded_backup_info
		from press.press.doctype.remote_file.remote_file import get_team_prefix

		frappe.db.set_single_value("Press Settings", "remote_uploads_bucket", "test-remote-uploads")
		frappe.set_user(self.team.user)

		file_path = f"{get_team_prefix(self.team.name)}/1_2/database.sql.gz"
		name = uploaded_backup_info(
			file="database.sql.gz", path=file_path, type="application/x-gzip", size=1024
		)

		self.assertEqual(frappe.db.get_value("Remote File", name, "file_path"), file_path)

	def test_uploaded_backup_info_rejects_url_that_fails_the_url_check(self):
		from press.api.site import uploaded_backup_info
		from press.utils.test_ssrf import resolve_to

		frappe.set_user(self.team.user)
		with (
			patch("press.utils.ssrf.socket.getaddrinfo", return_value=resolve_to("10.0.0.5")),
			self.assertRaisesRegex(frappe.ValidationError, "private or internal"),
		):
			uploaded_backup_info(
				file="config.json", url="http://files.example.com/config.json", type="config"
			)

	def test_get_backup_links_shows_a_generic_message_when_the_fetch_fails(self):
		"""The full error goes to the log."""
		from press.api.site import get_backup_links
		from press.utils.test_ssrf import resolve_to

		frappe.set_user(self.team.user)
		with (
			patch("press.utils.ssrf.socket.getaddrinfo", return_value=resolve_to("127.0.0.1")),
			patch("requests.adapters.HTTPAdapter.send") as send,
			# log_error re-raises in tests
			patch("press.api.site.log_error") as log_error,
			self.assertRaises(frappe.ValidationError) as context,
		):
			get_backup_links("http://site.example.com", "user@example.com", "password")

		send.assert_not_called()
		log_error.assert_called_once()
		self.assertEqual(
			str(context.exception),
			"Could not fetch backups from the site. Please check the site URL and try again.",
		)

	def test_new_site_rejects_backup_of_another_team_for_dashboard_user(self):
		from press.api.site import validate_files_for_new_site

		other_team = create_test_press_admin_team()
		remote_file = create_test_remote_file(file_path="somewhere/database.sql.gz")
		frappe.db.set_value("Remote File", remote_file.name, "team", other_team.name)

		frappe.set_user(self.team.user)
		with self.assertRaises(frappe.PermissionError) as context:
			validate_files_for_new_site({"database": remote_file.name}, self.team.name)

		self.assertIn("does not belong to site's team", str(context.exception))

	def test_new_site_allows_backup_of_another_team_for_system_user(self):
		"""Site Replication runs from desk, under the operator's own team."""
		from press.api.site import validate_files_for_new_site

		other_team = create_test_press_admin_team()
		remote_file = create_test_remote_file(file_path="somewhere/database.sql.gz")
		frappe.db.set_value("Remote File", remote_file.name, "team", other_team.name)

		frappe.set_user("Administrator")
		validate_files_for_new_site({"database": remote_file.name}, self.team.name)

	def test_restore_rejects_remote_file_with_no_team(self):
		"""A file with no team has no owner to check against."""
		from press.api.site import restore

		site = create_test_site(team=self.team.name)
		remote_file = create_test_remote_file(file_path="somewhere/database.sql.gz")
		frappe.db.set_value("Remote File", remote_file.name, "team", None)

		frappe.set_user(self.team.user)
		with self.assertRaises(frappe.PermissionError) as context:
			restore(site.name, {"database": remote_file.name})

		self.assertIn("does not belong to site's team", str(context.exception))
		self.assertFalse(frappe.db.get_value("Site", site.name, "remote_database_file"))

	def test_restore_rejects_remote_file_of_another_team(self):
		from press.api.site import restore

		other_team = create_test_press_admin_team()
		site = create_test_site(team=self.team.name)
		remote_file = create_test_remote_file(file_path="somewhere/database.sql.gz")
		frappe.db.set_value("Remote File", remote_file.name, "team", other_team.name)

		frappe.set_user(self.team.user)
		with self.assertRaises(frappe.PermissionError) as context:
			restore(site.name, {"database": remote_file.name})

		self.assertIn("does not belong to site's team", str(context.exception))
		self.assertFalse(frappe.db.get_value("Site", site.name, "remote_database_file"))

	def test_archive_site_job_with_backup_step_failed_and_archive_skipped_doesnt_archive_site(self):
		site = create_test_site()
		with (
			fake_agent_job(
				"Archive Site",
				"Failure",
				steps=[
					{"name": "Backup Site", "status": "Failure"},
					{"name": "Archive Site", "status": "Skipped"},
				],
			),
			fake_agent_job("Remove Site from Upstream", "Success"),
		):
			site.archive()
			poll_pending_jobs()
			poll_pending_jobs()
		self.assertFalse(
			frappe.db.exists("Site", f"{site.name}.archived"),
			msg="Site got marked archived even when backup failed",
		)
		site.reload()
		self.assertEqual(site.status, "Broken")

	def test_archive_site_job_with_successful_backup_and_archive_step_archives_site(self):
		site = create_test_site()
		with (
			fake_agent_job(
				"Archive Site",
				"Success",
				steps=[
					{"name": "Backup Site", "status": "Success"},
					{"name": "Archive Site", "status": "Success"},
				],
			),
			fake_agent_job("Remove Site from Upstream", "Success"),
		):
			site.archive()
			poll_pending_jobs()
			poll_pending_jobs()

		site_name = frappe.db.exists("Site", f"{site.name}.archived")
		self.assertTrue(
			site_name,
			msg="Site didn't get marked archived even when backup & archive was successful",
		)
		self.assertEqual(frappe.db.get_value("Site", site_name, "status"), "Archived")

	def test_archive_site_job_with_backup_step_successful_but_archive_step_failed_doesnt_archive_site(self):
		site = create_test_site()
		with (
			fake_agent_job(
				"Archive Site",
				"Failure",
				steps=[
					{"name": "Backup Site", "status": "Success"},
					{"name": "Archive Site", "status": "Failure"},
				],
			),
			fake_agent_job("Remove Site from Upstream", "Success"),
		):
			site.archive()
			poll_pending_jobs()
			poll_pending_jobs()
		self.assertFalse(
			frappe.db.exists("Site", f"{site.name}.archived"),
			msg="Site got marked archived even when archive step failed",
		)
		site.reload()
		self.assertEqual(site.status, "Broken")


class TestAPISiteList(FrappeTestCase):
	def setUp(self):
		from press.press.doctype.press_tag.test_press_tag import create_and_add_test_tag
		from press.press.doctype.site.test_site import create_test_site

		super().setUp()

		app = create_test_app()
		group = create_test_release_group([app])
		bench = create_test_bench(group=group)

		broken_site = create_test_site(bench=bench.name)
		broken_site.status = "Broken"
		broken_site.save()
		self.broken_site_dict = {
			"name": broken_site.name,
			"cluster": broken_site.cluster,
			"group": broken_site.group,
			"plan": None,
			"public": 0,
			"server_region_info": {"image": None, "title": None},
			"tags": [],
			"host_name": broken_site.host_name,
			"status": broken_site.status,
			"creation": broken_site.creation,
			"bench": broken_site.bench,
			"current_cpu_usage": broken_site.current_cpu_usage,
			"current_database_usage": broken_site.current_database_usage,
			"current_disk_usage": broken_site.current_disk_usage,
			"trial_end_date": broken_site.trial_end_date,
			"team": broken_site.team,
			"title": group.title,
			"version": group.version,
		}

		trial_site = create_test_site(bench=bench.name)
		trial_site.trial_end_date = datetime.datetime.now()
		trial_site.save()

		self.trial_site_dict = {
			"name": trial_site.name,
			"cluster": trial_site.cluster,
			"group": trial_site.group,
			"plan": None,
			"public": 0,
			"server_region_info": {"image": None, "title": None},
			"tags": [],
			"host_name": trial_site.host_name,
			"status": trial_site.status,
			"creation": trial_site.creation,
			"bench": trial_site.bench,
			"current_cpu_usage": trial_site.current_cpu_usage,
			"current_database_usage": trial_site.current_database_usage,
			"current_disk_usage": trial_site.current_disk_usage,
			"trial_end_date": trial_site.trial_end_date.date(),
			"team": trial_site.team,
			"title": group.title,
			"version": group.version,
		}

		tagged_site = create_test_site(bench=bench.name)
		create_and_add_test_tag(tagged_site.name, "Site")

		self.tagged_site_dict = {
			"name": tagged_site.name,
			"cluster": tagged_site.cluster,
			"group": tagged_site.group,
			"plan": None,
			"public": 0,
			"server_region_info": {"image": None, "title": None},
			"tags": ["test_tag"],
			"host_name": tagged_site.host_name,
			"status": tagged_site.status,
			"creation": tagged_site.creation,
			"bench": tagged_site.bench,
			"current_cpu_usage": tagged_site.current_cpu_usage,
			"current_database_usage": tagged_site.current_database_usage,
			"current_disk_usage": tagged_site.current_disk_usage,
			"trial_end_date": tagged_site.trial_end_date,
			"team": tagged_site.team,
			"title": group.title,
			"version": group.version,
		}

	def tearDown(self):
		frappe.db.rollback()

	def test_list_all_sites(self):
		self.assertCountEqual(all(), [self.broken_site_dict, self.trial_site_dict, self.tagged_site_dict])

	def test_list_broken_sites(self):
		self.assertEqual(all(site_filter={"status": "Broken", "tag": ""}), [self.broken_site_dict])

	def test_list_trial_sites(self):
		self.assertEqual(all(site_filter={"status": "Trial", "tag": ""}), [self.trial_site_dict])

	def test_list_tagged_sites(self):
		self.assertEqual(all(site_filter={"status": "", "tag": "test_tag"}), [self.tagged_site_dict])


class TestAPISiteDomain(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()
		frappe.set_user("Administrator")

	def test_check_dns_blocks_system_domain(self):
		"""check_dns should throw for system reserved domains without making a DNS query."""
		from press.api.site import check_dns

		site = create_test_site()
		with (
			patch("press.api.site.get_matching_domain", return_value="test-system.io"),
			patch("press.api.site.check_dns_cname_a") as mock_dns,
		):
			self.assertRaisesRegex(
				frappe.ValidationError,
				"system reserved domain",
				check_dns,
				site.name,
				"sub.test-system.io",
			)
			mock_dns.assert_not_called()

	def test_check_dns_returns_dns_result_for_custom_domain(self):
		"""check_dns should return DNS check result for non-system domains."""
		from press.api.site import check_dns

		site = create_test_site()
		dns_result = {"matched": True, "valid": True, "type": "A", "CNAME": {}, "A": {}}
		with (
			patch("press.api.site.get_matching_domain", return_value=None),
			patch("press.api.site.check_dns_cname_a", return_value=dns_result) as mock_dns,
		):
			result = check_dns(site.name, "example.com")
			mock_dns.assert_called_once_with(site.name, "example.com")
		self.assertEqual(result, dns_result)

	def test_add_domain_blocks_system_domain(self):
		"""add_domain should throw for system reserved domains without making a DNS query."""
		from press.api.site import add_domain

		site = create_test_site()
		with (
			patch("press.press.doctype.site.site.get_matching_domain", return_value="test-system.io"),
			patch("press.press.doctype.site.site.check_dns_cname_a") as mock_dns,
		):
			self.assertRaisesRegex(
				frappe.ValidationError,
				"system reserved domain",
				add_domain,
				site.name,
				"sub.test-system.io",
			)
			mock_dns.assert_not_called()

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	@patch("press.press.doctype.site_domain.site_domain.SiteDomain.create_tls_certificate", new=Mock())
	def test_add_domain_creates_site_domain_when_dns_matches(self):
		"""add_domain should create a Site Domain record when DNS check passes."""
		from press.api.site import add_domain

		site = create_test_site()
		with (
			patch("press.press.doctype.site.site.get_matching_domain", return_value=None),
			patch(
				"press.press.doctype.site.site.check_dns_cname_a",
				return_value={"matched": True, "type": "A"},
			),
		):
			add_domain(site.name, "example.com")
		self.assertTrue(frappe.db.exists("Site Domain", {"site": site.name, "domain": "example.com"}))


class TestCheckWarrantyRestrictions(FrappeTestCase):
	"""Tests for _check_warranty_restrictions.

	Enabling support is gated only by the server quota (it consumes a slot) and is
	allowed irrespective of the cooldown, so a site can reclaim a free slot any
	time. Disabling support is gated only by the cooldown, which deters freeing a
	slot only to rotate it onto another site.
	"""

	def _check(self, *, current_supported, new_supported, quota_available=0, cooldown_active=False):
		from press.api.site import _check_warranty_restrictions

		now = datetime.datetime.now()
		next_change = now + datetime.timedelta(days=1) if cooldown_active else now
		with (
			patch(
				"press.api.site.is_product_warranty_enabled_for_plan_",
				return_value=new_supported,
			),
			patch(
				"press.api.site.get_next_allowed_dedicated_product_warranty_change_date",
				return_value=next_change,
			),
			patch(
				"press.api.site.get_available_warranty_quota_for_server",
				return_value={"available": quota_available},
			),
		):
			_check_warranty_restrictions(
				site="test-site.frappe.cloud",
				server="test-server",
				new_plan="test-plan",
				is_new=False,
				is_system_user=False,
				is_current_dedicated_server_plan=True,
				is_current_plan_supported=current_supported,
			)

	def test_disabling_warranty_allowed_even_when_quota_exhausted(self):
		"""Disabling support on a server with no quota left must not throw."""
		self._check(current_supported=True, new_supported=False, quota_available=0)

	def test_enabling_warranty_blocked_when_quota_exhausted(self):
		"""Enabling support on a server with no quota left must throw."""
		self.assertRaisesRegex(
			frappe.ValidationError,
			"exhausted the site warranty quota",
			self._check,
			current_supported=False,
			new_supported=True,
			quota_available=0,
		)

	def test_enabling_warranty_allowed_when_quota_available(self):
		"""Enabling support with quota left must not throw."""
		self._check(current_supported=False, new_supported=True, quota_available=1)

	def test_enabling_warranty_allowed_during_cooldown_when_quota_available(self):
		"""Reclaiming a free slot is allowed even while the cooldown is active."""
		self._check(
			current_supported=False,
			new_supported=True,
			quota_available=1,
			cooldown_active=True,
		)

	def test_enabling_warranty_blocked_when_quota_exhausted_during_cooldown(self):
		"""Enabling with no free slot must throw on quota, not silently pass."""
		self.assertRaisesRegex(
			frappe.ValidationError,
			"exhausted the site warranty quota",
			self._check,
			current_supported=False,
			new_supported=True,
			quota_available=0,
			cooldown_active=True,
		)

	def test_disabling_warranty_blocked_during_cooldown(self):
		"""Disabling support is still subject to the cooldown window."""
		self.assertRaisesRegex(
			frappe.ValidationError,
			"Cannot change product warranty for this site before",
			self._check,
			current_supported=True,
			new_supported=False,
			cooldown_active=True,
		)


class TestDedicatedServerPrice(FrappeTestCase):
	"""The product-warranty plan gate compares a dedicated server's cost against
	`minimum_server_price_usd`. That cost is the app server plan plus its paired
	database server plan, not the app server plan alone."""

	def tearDown(self):
		frappe.db.rollback()

	def _make_server(self, app_price, db_price=None):
		app_plan = create_test_server_plan(server_type="Server")
		frappe.db.set_value("Server Plan", app_plan.name, "price_usd", app_price)

		database_server = create_test_database_server()
		if db_price is not None:
			db_plan = create_test_server_plan(server_type="Database Server")
			frappe.db.set_value("Server Plan", db_plan.name, "price_usd", db_price)
			frappe.db.set_value("Database Server", database_server.name, "plan", db_plan.name)

		return create_test_server(plan=app_plan.name, database_server=database_server.name)

	def test_price_is_sum_of_app_and_database_server_plans(self):
		from press.api.site import get_dedicated_server_price

		server = self._make_server(app_price=200, db_price=150)
		self.assertEqual(get_dedicated_server_price(server.name), 350)

	def test_price_falls_back_to_app_server_plan_when_database_has_no_plan(self):
		from press.api.site import get_dedicated_server_price

		server = self._make_server(app_price=200)
		self.assertEqual(get_dedicated_server_price(server.name), 200)
