# Copyright (c) 2019, Frappe and Contributors
# See license.txt
from __future__ import annotations

import json
import typing
from contextlib import contextmanager
from unittest.mock import Mock, patch

import frappe
import frappe.utils
import responses
from cryptography.fernet import Fernet
from frappe.model.naming import make_autoname
from frappe.tests.utils import FrappeTestCase

from press.agent import MAXIMUM_AGENT_JOB_TIMEOUT, MINIMUM_RESTORE_TIMEOUT, Agent
from press.exceptions import CannotChangePlan, InsufficientSpaceOnServer
from press.press.doctype.agent_job.agent_job import AgentJob, poll_pending_jobs
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.app_source.app_source import AppSource
from press.press.doctype.bench.bench import Bench
from press.press.doctype.database_server.test_database_server import (
	create_test_database_server,
)
from press.press.doctype.deploy_candidate_build.deploy_candidate_build import DeployCandidateBuild
from press.press.doctype.release_group.test_release_group import (
	create_test_release_group,
)
from press.press.doctype.remote_file.remote_file import RemoteFile
from press.press.doctype.remote_file.test_remote_file import (
	create_test_remote_file,
)
from press.press.doctype.server.server import BaseServer, Server, notice_message_id
from press.press.doctype.site.site import (
	ARCHIVE_AFTER_SUSPEND_DAYS,
	ENCRYPTION_KEYS,
	NOTIFY_BEFORE_ARCHIVAL_DAYS,
	Site,
	archive_suspended_sites,
	get_remove_step_status,
	notify_sites_before_archival,
	notify_teams_nearing_storage_limits,
	process_archive_site_job_update,
	process_new_site_job_update,
	process_rename_site_job_update,
	process_restore_job_update,
	send_storage_limit_early_warning,
	send_warning_mail_regarding_sites_exceeding_disk_usage,
	suspend_sites_exceeding_disk_usage,
)
from press.press.doctype.site_activity.site_activity import log_site_activity
from press.press.doctype.site_migration.site_migration import SiteMigration
from press.press.doctype.site_plan.test_site_plan import create_test_plan
from press.press.doctype.team.test_team import create_test_team
from press.utils import get_current_team

if typing.TYPE_CHECKING:
	from datetime import datetime

	from press.press.doctype.release_group.release_group import ReleaseGroup


@patch.object(DeployCandidateBuild, "pre_build", new=Mock())
def create_test_bench(
	user: str | None = None,
	group: ReleaseGroup | None = None,
	server: str | None = None,
	apps: list[dict] | None = None,
	creation: datetime | None = None,
	public_server: bool = False,
) -> Bench:
	"""
	Create test Bench doc.

	API call to agent will be faked when creating the doc.
	"""
	from press.press.doctype.proxy_server.test_proxy_server import create_test_proxy_server
	from press.press.doctype.server.test_server import create_test_server

	creation = creation or frappe.utils.now_datetime()
	user = user or frappe.session.user
	if not server:
		proxy_server = create_test_proxy_server()
		database_server = create_test_database_server()
		server = create_test_server(proxy_server.name, database_server.name, public=public_server).name

	if not group:
		app = create_test_app()
		group = create_test_release_group([app], user)

	name = frappe.mock("name")
	candidate = group.create_deploy_candidate()
	deploy_candidate_build = candidate.build()
	bench = frappe.get_doc(
		{
			"name": f"Test Bench{name}",
			"doctype": "Bench",
			"status": "Active",
			"background_workers": 1,
			"gunicorn_workers": 2,
			"group": group.name,
			"apps": apps,
			"candidate": candidate.name,
			"build": deploy_candidate_build["message"],
			"server": server,
			"docker_image": frappe.mock("url"),
		}
	).insert(ignore_if_duplicate=True)
	bench.db_set("creation", creation)
	bench.reload()
	return bench


@patch.object(Site, "sync_apps", new=Mock())
def create_test_site(
	subdomain: str = "",
	new: bool = False,
	creation: datetime | None = None,
	bench: str | None = None,
	server: str | None = None,
	team: str | None = None,
	standby_for_product: str | None = None,
	apps: list[str] | None = None,
	remote_database_file=None,
	remote_public_file=None,
	remote_private_file=None,
	remote_config_file=None,
	fake_agent_jobs: bool = False,
	**kwargs,
) -> Site:
	"""Create test Site doc.

	Installs all apps present in bench.
	"""
	from press.press.doctype.agent_job.test_agent_job import fake_agent_job

	if fake_agent_jobs:
		context = fake_agent_job(
			{
				"New Site": {"status": "Success"},
				"Update Site Configuration": {"status": "Success"},
				"Add Site to Upstream": {"status": "Success"},
			}
		)

	else:
		context = patch.object(AgentJob, "enqueue_http_request", new=Mock())

	with context:
		creation = creation or frappe.utils.now_datetime()
		subdomain = subdomain or make_autoname("test-site-.#####")
		apps_li_di: list[dict] | None = [{"app": app} for app in apps] if apps else None
		if not bench:
			bench_doc = create_test_bench(server=server, public_server=kwargs.get("public_server", False))
		else:
			bench_doc = Bench("Bench", bench)
		group = frappe.get_doc("Release Group", bench_doc.group)

		status = "Pending" if new else "Active"
		# on_update checks won't be triggered if not Active

		site = frappe.get_doc(
			{
				"doctype": "Site",
				"status": status,
				"subdomain": subdomain,
				"server": bench_doc.server,
				"bench": bench_doc.name,
				"team": team or get_current_team(),
				"apps": apps_li_di or [{"app": app.app} for app in group.apps],
				"admin_password": "admin",
				"standby_for_product": standby_for_product,
				"remote_database_file": remote_database_file,
				"remote_public_file": remote_public_file,
				"remote_private_file": remote_private_file,
				"remote_config_file": remote_config_file,
			}
		)
		site.update(kwargs)
		frappe.clear_document_cache("Site", site.name)
		site.insert()
		site.db_set("creation", creation)
		site.reload()
		if fake_agent_jobs:
			poll_pending_jobs()
			site.reload()
		return site


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
@patch("press.press.doctype.site.site._change_dns_record", new=Mock())
class TestSite(FrappeTestCase):
	"""Tests for Site Document methods."""

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_get_doc_reports_commit_time_of_the_frappe_release_on_the_bench(self):
		site = create_test_site()
		release = frappe.db.get_value("Bench App", {"parent": site.bench, "app": "frappe"}, "release")
		commit_time = frappe.utils.add_days(frappe.utils.now_datetime(), -45)
		frappe.db.set_value("App Release", release, "timestamp", commit_time)

		doc = frappe._dict()
		site.get_doc(doc)
		self.assertEqual(doc.frappe_updated_on, commit_time)

	def test_get_doc_reports_server_price_for_a_site_on_a_dedicated_server(self):
		from press.press.doctype.server_plan.test_server_plan import create_test_server_plan

		site = create_test_site()
		server_plan = create_test_server_plan(server_type="Server")
		frappe.db.set_value("Server Plan", server_plan.name, "price_usd", 120)
		frappe.db.set_value("Server", site.server, {"public": 0, "plan": server_plan.name})
		frappe.db.set_value("Database Server", Server("Server", site.server).database_server, "plan", None)

		doc = frappe._dict()
		site.get_doc(doc)
		self.assertEqual(doc.dedicated_server_price_usd, 120)

	def test_get_doc_does_not_report_server_price_for_a_site_on_a_shared_server(self):
		site = create_test_site()
		frappe.db.set_value("Server", site.server, "public", 1)

		doc = frappe._dict()
		site.get_doc(doc)
		self.assertNotIn("dedicated_server_price_usd", doc)

	def test_empty_creation_failed_lets_the_team_run_site_actions_again(self):
		site = create_test_site()
		site.db_set("creation_failed", frappe.utils.now())
		team_user = frappe.db.get_value("Team", site.team, "user")
		frappe.db.set_value("User", team_user, "user_type", "Website User")
		frappe.clear_cache(doctype="User")

		frappe.set_user(team_user)
		self.assertRaisesRegex(frappe.ValidationError, "site creation has failed", site.migrate)

		frappe.set_user("Administrator")
		site.empty_creation_failed()

		self.assertIsNone(frappe.db.get_value("Site", site.name, "creation_failed"))
		frappe.set_user(team_user)
		site.migrate()

	def test_restore_site_from_files_rejects_remote_file_of_another_team(self):
		from press.press.doctype.remote_file.test_remote_file import create_test_remote_file
		from press.press.doctype.team.test_team import create_test_team

		team = create_test_team()
		other_team = create_test_team()
		site = create_test_site("testsubdomain", team=team.name)
		remote_file = create_test_remote_file(file_path="somewhere/database.sql.gz")
		frappe.db.set_value("Remote File", remote_file.name, "team", other_team.name)

		with self.assertRaises(frappe.PermissionError) as context:
			site.restore_site_from_files({"database": remote_file.name, "public": "", "private": ""})

		self.assertIn("does not belong to site's team", str(context.exception))
		site.reload()
		self.assertFalse(site.remote_database_file)

	def test_host_name_updates_perform_checks_on_host_name(self):
		"""Ensure update of host name triggers verification of host_name."""
		site = create_test_site("testsubdomain")
		site.host_name = "balu.codes"  # domain that doesn't exist
		self.assertRaises(frappe.exceptions.ValidationError, site.save)

	def test_deactivate_on_trial_plan_names_the_site_in_the_error(self):
		site = create_test_site("trial-site")
		site.db_set("plan", create_test_plan("Site", is_trial_plan=True).name)

		with self.assertRaises(frappe.ValidationError) as context:
			site.deactivate()

		self.assertIn(f"The site {site.name} is currently on a trial plan", str(context.exception))

	def test_upi_autopay_team_with_active_mandate_can_change_from_trial_plan(self):
		site = create_test_site("upi-trial-site")
		site.db_set("plan", create_test_plan("Site", is_trial_plan=True).name)
		team = frappe.get_doc("Team", site.team)
		team.db_set("payment_mode", "UPI Autopay")
		team.db_set("razorpay_customer_id", "cust_test_upi_trial")
		team_user = team.user
		frappe.db.set_value("User", team_user, "user_type", "Website User")
		frappe.clear_cache(doctype="User")

		frappe.set_user(team_user)
		self.assertRaises(CannotChangePlan, site.can_change_plan, False)

		frappe.set_user("Administrator")
		frappe.get_doc(
			{
				"doctype": "Razorpay Mandate",
				"team": team.name,
				"token_id": "token_test_upi_trial",
				"status": "Active",
				"method": "emandate",
				"auth_type": "upi",
				"max_amount": 5000,
				"is_default": 1,
			}
		).insert(ignore_permissions=True)

		frappe.set_user(team_user)
		site.can_change_plan(False)

	def test_db_server_restore_space_includes_app_space_on_unified_server(self):
		"""On a unified server (shared disk) the db requirement must include app space."""
		site = frappe.new_doc("Site")
		app = frappe._dict(private_ip="10.0.0.1")
		unified_db = frappe._dict(private_ip="10.0.0.1")
		split_db = frappe._dict(private_ip="10.0.0.2")

		self.assertEqual(site.db_server_restore_space(app, unified_db, db_required=100, app_required=30), 130)
		self.assertEqual(site.db_server_restore_space(app, split_db, db_required=100, app_required=30), 100)

	def test_recent_failed_migration_servers_lists_only_recent_failure_destinations(self):
		site = create_test_site("testsubdomain")
		self.assertEqual(site.recent_failed_migration_servers(), [])

		bench = create_test_bench()
		with patch.object(SiteMigration, "after_insert"):
			migration = frappe.get_doc(
				{"doctype": "Site Migration", "site": site.name, "destination_bench": bench.name}
			).insert()

		frappe.db.set_value("Site Migration", migration.name, "status", "Failure")
		self.assertEqual(site.recent_failed_migration_servers(), [bench.server])

		frappe.db.set_value(
			"Site Migration", migration.name, "creation", frappe.utils.add_to_date(None, days=-2)
		)
		self.assertEqual(site.recent_failed_migration_servers(), [])

	def test_site_has_default_site_domain_on_create(self):
		"""Ensure site has default site domain on create."""
		site = create_test_site("testsubdomain")
		self.assertEqual(site.name, site.host_name)
		self.assertTrue(frappe.db.exists("Site Domain", {"domain": site.name}))

	def test_new_sites_set_host_name_in_site_config(self):
		"""Ensure new sites set host_name in site config in f server."""
		with patch.object(Site, "_update_configuration") as mock_update_config:
			site = create_test_site("testsubdomain", new=True)
		mock_update_config.assert_called_with({"host_name": f"https://{site.name}"}, save=False)

	def test_rename_updates_name(self):
		"""Ensure rename changes name of site."""
		domain = frappe.db.get_single_value("Press Settings", "domain")
		site = create_test_site("old-name")
		new_name = f"new-name.{domain}"
		site.rename(new_name)

		rename_job = self._fake_succeed_rename_jobs()
		process_rename_site_job_update(rename_job)

		self.assertFalse(frappe.db.exists("Site", {"name": f"old-name.{domain}"}))
		self.assertTrue(frappe.db.exists("Site", {"name": new_name}))

	def test_rename_creates_2_agent_jobs(self):
		"""Ensure rename creates 2 agent jobs (for f & n)."""
		domain = frappe.db.get_single_value("Press Settings", "domain")
		site = create_test_site("old-name")
		new_name = f"new-name.{domain}"

		rename_jobs_count_before = frappe.db.count("Agent Job", {"job_type": "Rename Site"})
		rename_upstream_jobs_count_before = frappe.db.count(
			"Agent Job", {"job_type": "Rename Site on Upstream"}
		)

		site.rename(new_name)

		rename_jobs_count_after = frappe.db.count("Agent Job", {"job_type": "Rename Site"})
		rename_upstream_jobs_count_after = frappe.db.count(
			"Agent Job", {"job_type": "Rename Site on Upstream"}
		)

		self.assertEqual(rename_jobs_count_after - rename_jobs_count_before, 1)
		self.assertEqual(rename_upstream_jobs_count_after - rename_upstream_jobs_count_before, 1)

	def test_subdomain_update_renames_site(self):
		"""Ensure updating subdomain renames site."""
		site = create_test_site("old-name")
		new_subdomain_name = "new-name"

		rename_jobs_count_before = frappe.db.count("Agent Job", {"job_type": "Rename Site"})
		rename_upstream_jobs_count_before = frappe.db.count(
			"Agent Job", {"job_type": "Rename Site on Upstream"}
		)

		site.subdomain = new_subdomain_name
		site.save()

		rename_jobs_count_after = frappe.db.count("Agent Job", {"job_type": "Rename Site"})
		rename_upstream_jobs_count_after = frappe.db.count(
			"Agent Job", {"job_type": "Rename Site on Upstream"}
		)

		self.assertEqual(rename_jobs_count_after - rename_jobs_count_before, 1)
		self.assertEqual(rename_upstream_jobs_count_after - rename_upstream_jobs_count_before, 1)

	def _fake_succeed_rename_jobs(self):
		rename_step_name_map = {
			"Rename Site": "Rename Site",
			"Rename Site on Upstream": "Rename Site File in Upstream Directory",
		}
		rename_job = frappe.get_last_doc("Agent Job", {"job_type": "Rename Site"})
		rename_upstream_job = frappe.get_last_doc("Agent Job", {"job_type": "Rename Site on Upstream"})
		frappe.db.set_value(
			"Agent Job Step",
			{
				"step_name": rename_step_name_map[rename_job.job_type],
				"agent_job": rename_job.name,
			},
			"status",
			"Success",
		)
		frappe.db.set_value(
			"Agent Job Step",
			{
				"step_name": rename_step_name_map[rename_upstream_job.job_type],
				"agent_job": rename_upstream_job.name,
			},
			"status",
			"Success",
		)
		return rename_job

	def test_default_domain_is_renamed_along_with_site(self):
		"""Ensure default domains are renamed when site is renamed."""
		site = create_test_site("old-name")
		old_name = site.name
		new_name = "new-name.fc.dev"

		self.assertTrue(frappe.db.exists("Site Domain", site.name))
		site.rename(new_name)

		rename_job = self._fake_succeed_rename_jobs()
		process_rename_site_job_update(rename_job)

		self.assertFalse(frappe.db.exists("Site Domain", old_name))
		self.assertTrue(frappe.db.exists("Site Domain", new_name))

	def test_site_becomes_active_after_successful_rename(self):
		"""Ensure site becomes active after successful rename."""
		site = create_test_site("old-name")
		new_name = "new-name.fc.dev"
		site.rename(new_name)

		rename_job = self._fake_succeed_rename_jobs()
		process_rename_site_job_update(rename_job)

		site = frappe.get_doc("Site", new_name)
		self.assertEqual(site.status, "Active")

	@patch.object(Site, "rename")
	def test_rename_site_not_called_for_new_site(self, mock_rename):
		"""Rename Site job isn't created for new site."""
		create_test_site("some-name", new=True)
		mock_rename.assert_not_called()

	def test_site_rename_update_site_config(self):
		"""Ensure site configuration child table is updated after rename."""
		site = create_test_site("old-name")
		new_name = "new-name.fc.dev"
		site.rename(new_name)

		rename_job = self._fake_succeed_rename_jobs()
		process_rename_site_job_update(rename_job)
		site = frappe.get_doc("Site", new_name)
		if site.configuration[0].key == "host_name":
			config_host = site.configuration[0].value
		self.assertEqual(config_host, f"https://{new_name}")

	def test_no_new_jobs_after_rename(self):
		"""Ensure no new jobs are created after rename."""
		site = create_test_site("old-name")
		new_name = "new-name.fc.dev"
		site.rename(new_name)

		rename_job = self._fake_succeed_rename_jobs()
		job_count_before = frappe.db.count("Agent Job")
		process_rename_site_job_update(rename_job)
		job_count_after = frappe.db.count("Agent Job")
		self.assertEqual(job_count_before, job_count_after)

	def test_add_domain_to_config_adds_domains_key_to_site_configuration(self):
		site = create_test_site("testsubdomain")
		domain = "prod.frappe.dev"

		site.add_domain_to_config(domain)
		site.reload()

		domains = site.get_config_value_for_key("domains")
		self.assertIn(domain, domains)

	def test_add_domain_to_config_updates_config_for_existing_domains_key(self):
		site = create_test_site("testsubdomain")
		domain = "prod.frappe.dev"
		domain_2 = "prod2.frappe.dev"
		site._update_configuration({"domains": [domain]})

		site.add_domain_to_config(domain_2)
		site.reload()

		domains = site.get_config_value_for_key("domains")
		self.assertIn(domain, domains)
		self.assertIn(domain_2, domains)

	def test_add_remove_domain_from_config_updates_domains_key(self):
		site = create_test_site("testsubdomain")
		domain = "prod.frappe.dev"
		domain_2 = "prod2.frappe.dev"
		site._update_configuration({"domains": [domain, domain_2]})

		site.remove_domain_from_config(domain)
		site.reload()

		domains = site.get_config_value_for_key("domains")
		self.assertNotIn(domain, domains)
		self.assertIn(domain_2, domains)

	def test_site_rename_doesnt_update_host_name_for_custom_domain(self):
		"""Ensure site configuration isn't updated after rename when custom domain is host_name."""
		from press.press.doctype.site_domain.test_site_domain import create_test_site_domain

		site = create_test_site("old-name")
		site_domain1 = create_test_site_domain(site.name, "sitedomain1.com")
		site.set_host_name(site_domain1.name)
		new_name = "new-name.fc.dev"
		site.rename(new_name)

		rename_job = self._fake_succeed_rename_jobs()
		process_rename_site_job_update(rename_job)
		site = frappe.get_doc("Site", new_name)
		if site.configuration[0].key == "host_name":
			config_host = site.configuration[0].value
		self.assertEqual(config_host, f"https://{site_domain1.name}")

	def test_site_without_custom_domain_has_no_domain_with_a_record(self):
		"""The default domain is a CNAME of the site itself, so it must not count."""
		site = create_test_site("testsubdomain")
		self.assertFalse(site.has_domain_with_a_record)

	def test_custom_domain_with_a_record_is_detected(self):
		from press.press.doctype.site_domain.test_site_domain import create_test_site_domain

		site = create_test_site("testsubdomain")
		create_test_site_domain(site.name, "sitedomain1.com")
		self.assertTrue(site.has_domain_with_a_record)

	def test_custom_domain_with_cname_is_not_detected_as_a_record(self):
		from press.press.doctype.site_domain.test_site_domain import create_test_site_domain

		site = create_test_site("testsubdomain")
		domain = create_test_site_domain(site.name, "sitedomain1.com")
		frappe.db.set_value("Site Domain", domain.name, "dns_type", "CNAME")
		self.assertFalse(site.has_domain_with_a_record)

	def test_inbound_ip_in_cluster_is_of_proxy_of_destination_bench(self):
		"""The warning shown before a region move must name the destination cluster's proxy IP."""
		from press.press.doctype.cluster.test_cluster import create_test_cluster
		from press.press.doctype.proxy_server.test_proxy_server import create_test_proxy_server
		from press.press.doctype.server.test_server import create_test_server

		site = create_test_site("testsubdomain")
		cluster = create_test_cluster("Mumbai")
		proxy_server = create_test_proxy_server(cluster=cluster.name)
		server = create_test_server(proxy_server.name, cluster=cluster.name)
		create_test_bench(group=frappe.get_doc("Release Group", site.group), server=server.name)

		self.assertEqual(site.inbound_ip_in_cluster(cluster.name), proxy_server.ip)

	@patch.object(RemoteFile, "download_link", new="http://test.com")
	@patch.object(RemoteFile, "get_content", new=lambda x: {"a": "test"})  # type: ignore
	def test_new_site_with_backup_files(self):
		# no asserts here, just checking if it doesn't fail
		database = create_test_remote_file().name
		public = create_test_remote_file().name
		private = create_test_remote_file().name
		config = create_test_remote_file().name
		plan = frappe.get_doc(
			doctype="Site Plan",
			name="Plan-10",
			document_type="Site",
			interval="Daily",
			price_usd=30,
			price_inr=30,
			period=30,
		).insert()
		create_test_site(
			"test-site-restore",
			remote_database_file=database,
			remote_public_file=public,
			remote_private_file=private,
			remote_config_file=config,
			subscription_plan=plan.name,
		)

	@patch.object(BaseServer, "disk_capacity", new=Mock(return_value=100))
	@patch.object(RemoteFile, "download_link", new="http://test.com")
	@patch.object(RemoteFile, "get_content", new=lambda _: {"a": "test"})
	@patch.object(RemoteFile, "exists", lambda _: True)
	@patch.object(BaseServer, "calculated_increase_disk_size")
	def test_restore_site_adds_storage_if_no_sufficient_storage_available_on_public_server(
		self, mock_increase_disk_size: Mock
	):
		"""Ensure restore site adds storage if no sufficient storage available."""
		site = create_test_site()
		site.remote_database_file = create_test_remote_file(file_size=1024).name
		site.remote_public_file = create_test_remote_file(file_size=1024).name
		site.remote_private_file = create_test_remote_file(file_size=1024).name
		db_server = frappe.get_value("Server", site.server, "database_server")

		frappe.db.set_value("Server", site.server, "public", True)
		frappe.db.set_value(
			"Database Server",
			db_server,
			"public",
			True,
		)
		with patch.object(BaseServer, "free_space", new=Mock(return_value=500 * 1024 * 1024 * 1024)):
			site.restore_site()
		mock_increase_disk_size.assert_not_called()

		with patch.object(BaseServer, "free_space", new=Mock(return_value=0)):
			site.restore_site()
		mock_increase_disk_size.assert_called()

		frappe.db.set_value("Server", site.server, "public", False)
		frappe.db.set_value(
			"Database Server",
			db_server,
			"public",
			False,
		)
		with patch.object(Server, "free_space", new=Mock(return_value=0)):
			self.assertRaises(InsufficientSpaceOnServer, site.restore_site)

	def _timeout_sent_by(self, restore: typing.Callable[[Site], AgentJob], site: Site) -> int:
		with (
			patch.object(BaseServer, "disk_capacity", new=Mock(return_value=100)),
			patch.object(BaseServer, "free_space", new=Mock(return_value=500 * 1024 * 1024 * 1024)),
			patch.object(RemoteFile, "download_link", new="http://test.com"),
		):
			job = restore(site)
		return json.loads(job.request_data)["agent_job_timeout"]

	def test_restore_job_uses_backup_timeout_of_the_site_the_backup_was_taken_from(self):
		origin_site = create_test_site(backup_timeout=54321)
		site = create_test_site(backup_timeout=20000)
		site.remote_database_file = create_test_remote_file(site=origin_site.name).name

		self.assertEqual(self._timeout_sent_by(Agent(site.server).restore_site, site), 54321)

	def test_restore_job_falls_back_to_own_backup_timeout_for_uploaded_backup(self):
		site = create_test_site(backup_timeout=43210)
		site.remote_database_file = create_test_remote_file().name

		self.assertEqual(self._timeout_sent_by(Agent(site.server).restore_site, site), 43210)

	def test_restore_job_gets_at_least_agent_default_timeout_when_backup_timeout_is_lower(self):
		site = create_test_site(backup_timeout=600)
		site.remote_database_file = create_test_remote_file(site=site.name).name

		self.assertEqual(
			self._timeout_sent_by(Agent(site.server).restore_site, site), MINIMUM_RESTORE_TIMEOUT
		)

	def test_restore_job_timeout_stays_within_what_the_agent_accepts(self):
		# The agent ignores a timeout above its MAX_TIMEOUT and uses its 4 hour default
		site = create_test_site(backup_timeout=72 * 3600)
		site.remote_database_file = create_test_remote_file(site=site.name).name

		self.assertEqual(
			self._timeout_sent_by(Agent(site.server).restore_site, site), MAXIMUM_AGENT_JOB_TIMEOUT
		)

	def test_new_site_from_backup_job_uses_backup_timeout_of_the_site_the_backup_was_taken_from(self):
		origin_site = create_test_site(backup_timeout=54321)
		site = create_test_site(backup_timeout=20000)
		site.remote_database_file = create_test_remote_file(site=origin_site.name).name

		self.assertEqual(self._timeout_sent_by(Agent(site.server).new_site_from_backup, site), 54321)

	@patch.object(BaseServer, "guess_data_disk_mountpoint", new=Mock(return_value="/"))
	@patch.object(BaseServer, "calculated_increase_disk_size")
	def test_disk_increase_passes_shortfall_as_positive_whole_gb(self, mock_increase_disk_size: Mock):
		site = create_test_site()
		server = frappe.get_doc("Server", site.server)
		server.public = True
		gb = 1024 * 1024 * 1024
		with patch.object(BaseServer, "free_space", new=Mock(return_value=10 * gb)):
			site.check_and_increase_disk(server, int(13.2 * gb))
		mock_increase_disk_size.assert_called_once_with(mountpoint="/", additional=4)

	def test_user_cannot_disable_auto_update_if_site_in_public_release_group(self):
		rg = create_test_release_group([create_test_app()], public=True)
		bench = create_test_bench(group=rg)
		site = create_test_site("testsite", bench=bench.name)
		site.skip_auto_updates = True
		with self.assertRaises(frappe.exceptions.ValidationError) as context:
			site.save(ignore_permissions=True)
		self.assertTrue(
			"Auto updates can't be disabled for sites on public benches" in str(context.exception)
		)

	def test_server_script_error_on_shared_bench_links_to_site_migrations_tab(self):
		rg = create_test_release_group([create_test_app()], public=True, frappe_version="Version 15")
		bench = create_test_bench(group=rg)
		site = create_test_site("testsite", bench=bench.name)
		with self.assertRaisesRegex(frappe.ValidationError, f"/dashboard/sites/{site.name}/migrations"):
			site.check_server_script_enabled_on_public_bench("server_script_enabled")

	def test_user_can_disable_auto_update_if_site_in_private_bench(self):
		rg = create_test_release_group([create_test_app()], public=False)
		bench = create_test_bench(group=rg)
		site = create_test_site("testsite", bench=bench.name)
		site.skip_auto_updates = True
		site.save(ignore_permissions=True)

	@responses.activate
	@patch.object(AppSource, "validate_dependent_apps", new=Mock())
	def test_sync_apps_updates_apps_child_table(self):
		app1 = create_test_app()
		app2 = create_test_app("erpnext", "ERPNext")
		group = create_test_release_group([app1, app2])
		bench = create_test_bench(group=group)
		site = create_test_site(bench=bench.name)
		responses.get(
			f"https://{site.server}:443/agent/benches/{site.bench}/sites/{site.name}/apps",
			json.dumps({"data": "frappe\nerpnext"}),
		)
		site.sync_apps()
		self.assertEqual(site.apps[0].app, "frappe")
		self.assertEqual(site.apps[1].app, "erpnext")
		self.assertEqual(len(site.apps), 2)

	def test_delete_multiple_config_creates_job_to_remove_multiple_site_config_keys(self):
		site = create_test_site()
		site._set_configuration(
			[
				{"key": "key1", "value": "value1", "type": "String"},
				{"key": "key2", "value": "value2", "type": "String"},
			]
		)
		site.delete_multiple_config(["key1", "key2"])
		update_job = frappe.get_last_doc(
			"Agent Job", {"job_type": "Update Site Configuration", "site": site.name}
		)
		self.assertEqual(
			json.loads(update_job.request_data).get("remove"),
			["key1", "key2"],
		)

	def test_apps_are_reordered_to_follow_bench_order(self):
		app1 = create_test_app()
		app2 = create_test_app("erpnext", "ERPNext")
		app3 = create_test_app("crm", "Frappe CRM")
		group = create_test_release_group([app1, app2, app3])
		bench = create_test_bench(group=group)
		site = create_test_site(bench=bench.name, apps=["frappe", "crm", "erpnext"])
		site.reload()
		self.assertEqual(site.apps[0].app, "frappe")
		self.assertEqual(site.apps[1].app, "erpnext")
		self.assertEqual(site.apps[2].app, "crm")

	@patch("press.press.doctype.site.site.frappe.db.commit", new=Mock())
	@patch("press.press.doctype.site.site.frappe.db.rollback", new=Mock())
	@patch("frappe.sendmail", new=Mock())
	def test_archive_suspended_sites_and_notify_before_archival(self):
		site_to_notify_and_archive = create_test_site()
		site_to_notify_and_archive.db_set("status", "Suspended")
		site_to_notify_and_archive.db_set(
			"suspended_at",
			frappe.utils.add_days(
				frappe.utils.now_datetime(),
				-(ARCHIVE_AFTER_SUSPEND_DAYS - NOTIFY_BEFORE_ARCHIVAL_DAYS),
			),
		)

		notify_sites_before_archival()
		self.assertTrue(
			frappe.db.exists(
				"Site Activity",
				{"site": site_to_notify_and_archive.name, "action": "Archive Notification"},
			)
		)

		site_to_notify_and_archive.db_set(
			"suspended_at",
			frappe.utils.add_days(frappe.utils.now_datetime(), -ARCHIVE_AFTER_SUSPEND_DAYS - 1),
		)

		site_recent = create_test_site()
		site_recent.db_set("status", "Suspended")
		site_recent.db_set("suspended_at", frappe.utils.add_days(frappe.utils.now_datetime(), -3))

		archive_suspended_sites()

		site_to_notify_and_archive.reload()
		site_recent.reload()
		self.assertEqual(site_to_notify_and_archive.status, "Pending")  # site is being archived
		self.assertEqual(site_recent.status, "Suspended")  # Do not archive recently suspended site

	def test_archival_details_name_the_user_who_archived_the_site_and_the_reason(self):
		site = create_test_site()
		activity = log_site_activity(site.name, "Archive", "Not needed anymore")
		frappe.db.set_value("Site Activity", activity.name, "owner", "jane@example.com")

		details = site.get_archival_details()

		self.assertEqual(details["archived_by"], "jane@example.com")
		self.assertEqual(details["reason"], "Not needed anymore")
		self.assertEqual(details["archived_on"], frappe.utils.get_datetime(activity.creation))

	def test_archival_details_credit_frappe_cloud_for_an_archival_run_by_administrator(self):
		site = create_test_site()
		log_site_activity(site.name, "Archive", "Archive suspended site")

		self.assertEqual(site.get_archival_details()["archived_by"], "Frappe Cloud")

	def test_archival_details_keep_the_reason_of_the_first_archive_attempt(self):
		site = create_test_site()
		log_site_activity(site.name, "Archive", "Archive suspended site")
		log_site_activity(site.name, "Archive", "Retry Archive")

		self.assertEqual(site.get_archival_details()["reason"], "Archive suspended site")

	def test_archival_details_are_empty_for_a_site_that_was_never_archived(self):
		site = create_test_site()

		self.assertIsNone(site.get_archival_details())

	def test_site_usage_exceed_tracking(self):
		team = create_test_team()
		plan_10 = create_test_plan("Site", price_usd=10.0, price_inr=750.0, plan_name="USD 10")
		site = create_test_site(plan=plan_10.name, public_server=True, team=team.name)

		self.assertEqual(site.status, "Active")
		self.assertFalse(site.site_usage_exceeded)

		site.current_disk_usage = 150
		site.check_if_disk_usage_exceeded()
		site.reload()

		self.assertTrue(site.site_usage_exceeded)
		self.assertIsNotNone(site.site_usage_exceeded_on)
		self.assertEqual(site.status, "Active")

	def test_site_usage_exceeds_plan_above_100_percent(self):
		team = create_test_team()
		site = create_test_site(public_server=True, team=team.name)

		site.current_disk_usage = 100
		site.check_if_disk_usage_exceeded()
		site.reload()
		self.assertFalse(site.site_usage_exceeded)

		site.current_database_usage = 101
		site.check_if_disk_usage_exceeded()
		site.reload()
		self.assertTrue(site.site_usage_exceeded)

		site.current_database_usage = 100
		site.check_if_disk_usage_exceeded()
		site.reload()
		self.assertFalse(site.site_usage_exceeded)
		self.assertIsNone(site.site_usage_exceeded_on)

	def test_warning_mail_is_sent_once_a_day_for_site_above_100_percent(self):
		frappe.db.set_single_value("Press Settings", "enforce_storage_limits", 1)
		team = create_test_team()
		team.db_set("troubleshoot_enabled", 0)
		site = create_test_site(public_server=True, team=team.name)
		site.current_disk_usage = 110
		site.check_if_disk_usage_exceeded()

		with (
			patch("press.press.doctype.site.site.frappe.sendmail") as sendmail,
			patch("press.press.doctype.site.site.frappe.db.commit"),
		):
			send_warning_mail_regarding_sites_exceeding_disk_usage()
			send_warning_mail_regarding_sites_exceeding_disk_usage()

		calls = [c for c in sendmail.call_args_list if c.kwargs["args"]["site"] == site.name]
		self.assertEqual(len(calls), 1)
		args = calls[0].kwargs["args"]
		self.assertEqual(args["current_disk_usage"], 110)
		self.assertEqual(args["no_of_days_left_to_suspend"], 5)
		self.assertEqual(args["suspend_after_days"], 5)
		self.assertTrue(args["plan_link"].endswith(f"/dashboard/sites/{site.name}"))
		self.assertTrue(args["prune_logs_link"].endswith("/actions?action=Prune%20old%20logs"))
		self.assertIsNone(args["troubleshoot_link"])

	def test_early_warning_is_sent_to_sites_close_to_plan_limits(self):
		frappe.db.set_single_value("Press Settings", "enforce_storage_limits", 1)
		team = create_test_team()
		near = create_test_site(public_server=True, team=team.name)
		below = create_test_site(public_server=True, team=team.name)
		over = create_test_site(public_server=True, team=team.name)
		near.db_set("current_database_usage", 85)
		below.db_set("current_database_usage", 70)
		over.current_database_usage = 120
		over.check_if_disk_usage_exceeded()

		with (
			patch("press.press.doctype.site.site.frappe.sendmail") as sendmail,
			patch("press.press.doctype.site.site.frappe.db.commit"),
		):
			send_storage_limit_early_warning()

		sent_to = [c.kwargs["reference_name"] for c in sendmail.call_args_list]
		self.assertIn(near.name, sent_to)
		self.assertNotIn(below.name, sent_to)
		self.assertNotIn(over.name, sent_to)
		call = next(c for c in sendmail.call_args_list if c.kwargs["reference_name"] == near.name)
		self.assertEqual(call.kwargs["template"], "site_nearing_disk_usage_limit")
		self.assertEqual(call.kwargs["args"]["current_database_usage"], 85)
		self.assertEqual(call.kwargs["args"]["suspend_after_days"], 5)

	def test_early_warning_is_not_repeated_within_a_week(self):
		frappe.db.set_single_value("Press Settings", "enforce_storage_limits", 1)
		team = create_test_team()
		site = create_test_site(public_server=True, team=team.name)
		site.db_set("current_disk_usage", 90)

		with (
			patch("press.press.doctype.site.site.frappe.sendmail") as sendmail,
			patch(
				"press.press.doctype.site.site.find_recent_notice_dispatch",
				return_value=frappe._dict(name="EQ-1"),
			) as find_recent,
		):
			send_storage_limit_early_warning()

		sent_to = [c.kwargs["reference_name"] for c in sendmail.call_args_list]
		self.assertNotIn(site.name, sent_to)
		self.assertIn(7, find_recent.call_args.args)

	def test_dashboard_shows_days_left_before_usage_suspension(self):
		frappe.db.set_single_value("Press Settings", "enforce_storage_limits", 1)
		team = create_test_team()
		site = create_test_site(public_server=True, team=team.name)
		self.assertIsNone(site.get_doc(frappe._dict())["usage_suspension_days_left"])

		site.current_disk_usage = 110
		site.check_if_disk_usage_exceeded()
		site.db_set("site_usage_exceeded_on", frappe.utils.add_to_date(None, days=-2))
		site.reload()
		self.assertEqual(site.get_doc(frappe._dict())["usage_suspension_days_left"], 3)

		frappe.db.set_single_value("Press Settings", "enforce_storage_limits", 0)
		self.assertIsNone(site.get_doc(frappe._dict())["usage_suspension_days_left"])

	def test_sync_info_database_only_refreshes_db_size_and_carries_files_forward(self):
		site = create_test_site()
		frappe.get_doc(
			{
				"doctype": "Site Usage",
				"site": site.name,
				"database": 100,
				"public": 200,
				"private": 300,
				"backups": 400,
			}
		).insert()

		# In database_only mode the agent returns only the database size; the
		# file totals must be carried forward, not recomputed (no file walk).
		with patch.object(Site, "fetch_info", return_value={"usage": {"database": 150}}) as fetch_info:
			site.sync_info(database_only=True)

		fetch_info.assert_called_once_with(database_only=True)
		latest = frappe.get_last_doc("Site Usage", {"site": site.name})
		self.assertEqual(latest.database, 150)
		self.assertEqual(latest.public, 200)
		self.assertEqual(latest.private, 300)
		self.assertEqual(latest.backups, 400)

	def test_free_sites_ignore_usage_exceed_tracking(self):
		team = create_test_team(free_account=False)
		plan_10 = create_test_plan("Site", price_usd=10.0, price_inr=750.0, plan_name="USD 10")
		site = create_test_site(plan=plan_10.name, public_server=True, team=team.name, free=True)

		self.assertEqual(site.status, "Active")
		self.assertFalse(site.site_usage_exceeded)

		site.current_disk_usage = 150
		site.check_if_disk_usage_exceeded()
		site.reload()

		self.assertFalse(site.site_usage_exceeded)
		self.assertIsNone(site.site_usage_exceeded_on)
		self.assertEqual(site.status, "Active")

	def test_free_team_sites_ignore_usage_exceed_tracking(self):
		team = create_test_team(free_account=True)
		plan_10 = create_test_plan("Site", price_usd=10.0, price_inr=750.0, plan_name="USD 10")
		site = create_test_site(plan=plan_10.name, public_server=True, team=team.name, free=False)

		self.assertEqual(site.status, "Active")
		self.assertFalse(site.site_usage_exceeded)

		site.current_disk_usage = 150
		site.check_if_disk_usage_exceeded()
		site.reload()

		self.assertFalse(site.site_usage_exceeded)
		self.assertIsNone(site.site_usage_exceeded_on)

	def test_sites_on_dedicated_server_ignore_usage_exceed_tracking(self):
		team = create_test_team()
		plan_10 = create_test_plan("Site", price_usd=10.0, price_inr=750.0, plan_name="USD 10")
		site = create_test_site(plan=plan_10.name, public_server=False, team=team.name)

		self.assertEqual(site.status, "Active")
		self.assertFalse(site.site_usage_exceeded)

		site.current_disk_usage = 150
		site.check_if_disk_usage_exceeded()
		site.reload()

		self.assertFalse(site.site_usage_exceeded)
		self.assertIsNone(site.site_usage_exceeded_on)
		self.assertEqual(site.status, "Active")

	def test_subscription_is_disabled_when_site_creation_fails(self):
		"""A failed site creation must disable the subscription so the user isn't billed (#6110)."""
		from press.press.doctype.agent_job.test_agent_job import create_test_agent_job

		plan = create_test_plan("Site", plan_name="USD 10")
		site: Site = create_test_site(plan=plan.name)
		site.create_subscription(plan=plan.name)

		subscription = frappe.get_doc("Subscription", {"document_type": "Site", "document_name": site.name})
		self.assertTrue(subscription.enabled)

		job = create_test_agent_job("New Site", server=site.server, status="Failure")
		job.db_set("site", site.name)

		process_new_site_job_update(job)

		self.assertEqual(frappe.db.get_value("Site", site.name, "status"), "Broken")
		self.assertFalse(frappe.db.get_value("Subscription", subscription.name, "enabled"))

	def test_subscription_is_reenabled_when_site_recovers_to_active(self):
		"""A site recovering from a failed creation (retry/restore success) must re-enable the subscription (#6110)."""
		from press.press.doctype.agent_job.test_agent_job import create_test_agent_job

		plan = create_test_plan("Site", plan_name="USD 10")
		site: Site = create_test_site(plan=plan.name)
		site.create_subscription(plan=plan.name)
		subscription = frappe.get_doc("Subscription", {"document_type": "Site", "document_name": site.name})

		# Reproduce the disabled + Broken state left behind by a failed creation.
		site.disable_subscription()
		frappe.db.set_value("Site", site.name, "status", "Broken")
		self.assertFalse(frappe.db.get_value("Subscription", subscription.name, "enabled"))

		# Both creation jobs now succeed (retry / restore).
		create_test_agent_job("Add Site to Upstream", server=site.server, status="Success").db_set(
			"site", site.name
		)
		success_job = create_test_agent_job("New Site", server=site.server, status="Success")
		success_job.db_set("site", site.name)

		with (
			patch.object(Site, "sync_apps", new=Mock()),
			patch("press.press.doctype.site.site.marketplace_app_hook", new=Mock()),
		):
			process_new_site_job_update(success_job)

		self.assertEqual(frappe.db.get_value("Site", site.name, "status"), "Active")
		self.assertTrue(frappe.db.get_value("Subscription", subscription.name, "enabled"))

	def test_reset_disk_usage_exceed_alert_on_changing_plan(self):
		team = create_test_team()
		plan_10 = create_test_plan("Site", price_usd=10.0, price_inr=750.0, plan_name="USD 10")
		plan_20 = create_test_plan("Site", price_usd=20.0, price_inr=1500.0, plan_name="USD 20")

		site: Site = create_test_site(plan=plan_10.name, public_server=True, team=team.name)
		site.create_subscription(plan=plan_10.name)
		site.current_disk_usage = 150
		site.check_if_disk_usage_exceeded(save=True)
		site.reload()

		self.assertTrue(site.site_usage_exceeded)

		site.change_plan(plan_20.name, ignore_card_setup=True)
		site.reload()

		self.assertFalse(site.site_usage_exceeded)
		self.assertIsNone(site.site_usage_exceeded_on)

	def _suspended_site_with_running_update(self) -> Site:
		plan = create_test_plan("Site", price_usd=10.0, price_inr=750.0, plan_name="USD 10")
		site: Site = create_test_site(plan=plan.name, public_server=True, team=create_test_team().name)
		site.create_subscription(plan=plan.name)
		site.suspend("Trial ended")
		site.reload()
		site.ready_for_move()
		return site

	def _change_plan(self, site: Site):
		plan = create_test_plan("Site", price_usd=20.0, price_inr=1500.0, plan_name="USD 20")
		site.change_plan(plan.name, ignore_card_setup=True)
		site.reload()

	def test_plan_change_during_an_update_unsuspends_the_site_when_the_update_ends(self):
		site = self._suspended_site_with_running_update()

		with patch.object(Site, "update_site_status_on_proxy") as update_proxy:
			self._change_plan(site)
			self.assertEqual(site.status, "Pending")
			self.assertTrue(site.get_config_value_for_key("maintenance_mode"))
			update_proxy.assert_not_called()

			site.reset_previous_status(fix_broken=True)
			update_proxy.assert_called_once_with("activated")

		site.reload()
		self.assertEqual(site.status, "Active")
		self.assertIsNone(site.status_before_update)
		self.assertIsNone(site.suspended_at)
		self.assertFalse(site.get_config_value_for_key("maintenance_mode"))

	def test_suspended_site_stays_suspended_after_an_update_without_a_plan_change(self):
		site = self._suspended_site_with_running_update()

		with patch.object(Site, "update_site_status_on_proxy") as update_proxy:
			site.reset_previous_status(fix_broken=True)
			update_proxy.assert_not_called()

		site.reload()
		self.assertEqual(site.status, "Suspended")
		self.assertTrue(site.suspended_at)

	def test_site_suspended_again_after_a_plan_change_stays_suspended_when_the_update_ends(self):
		site = self._suspended_site_with_running_update()
		self._change_plan(site)
		site.suspend("Unpaid Invoices")
		site.reload()

		site.reset_previous_status(fix_broken=True)

		site.reload()
		self.assertEqual(site.status, "Suspended")
		self.assertTrue(site.get_config_value_for_key("maintenance_mode"))

	def test_plan_change_during_a_server_move_activates_the_site_on_the_destination(self):
		site = self._suspended_site_with_running_update()
		self._change_plan(site)

		SiteMigration.reset_site_status_on_destination(Mock(site=site.name))

		site.reload()
		self.assertEqual(site.status, "Active")
		self.assertFalse(site.get_config_value_for_key("maintenance_mode"))

	def test_reset_disk_usage_exceed_alert_on_reducing_disk_size(self):
		team = create_test_team()
		plan_10 = create_test_plan("Site", price_usd=10.0, price_inr=750.0, plan_name="USD 10")
		site: Site = create_test_site(plan=plan_10.name, public_server=True, team=team.name)
		site.create_subscription(plan=plan_10.name)
		site.current_disk_usage = 150
		site.check_if_disk_usage_exceeded(save=True)
		site.reload()

		self.assertTrue(site.site_usage_exceeded)

		site.current_disk_usage = 50
		site.check_if_disk_usage_exceeded(save=True)
		site.reload()

		self.assertFalse(site.site_usage_exceeded)
		self.assertIsNone(site.site_usage_exceeded_on)

	@patch("frappe.sendmail", new=Mock())
	def test_suspend_site_on_exceeding_site_usage_for_consecutive_5_days(self):
		frappe.db.set_single_value("Press Settings", "enforce_storage_limits", 1)
		team = create_test_team()
		site: Site = create_test_site(public_server=True, free=False, team=team.name)

		site.current_database_usage = 150
		site.site_usage_exceeded = True
		site.site_usage_exceeded_on = frappe.utils.add_to_date(None, days=-2)
		site.save()
		self.assertEqual(site.status, "Active")

		suspend_sites_exceeding_disk_usage()
		site.reload()
		self.assertEqual(site.status, "Active")

		site.site_usage_exceeded_on = frappe.utils.add_to_date(None, days=-4)
		site.save()
		suspend_sites_exceeding_disk_usage()
		site.reload()
		self.assertEqual(site.status, "Active")

		site.site_usage_exceeded_on = frappe.utils.add_to_date(None, days=-6)
		site.save()
		suspend_sites_exceeding_disk_usage()
		site.reload()
		self.assertEqual(site.status, "Suspended")

	def test_unavail_bahrain_backups_marks_only_bahrain_backups_unavailable(self):
		from press.press.doctype.site_backup.test_site_backup import create_test_site_backup

		site = create_test_site("bahrainsite")
		bahrain_backup = create_test_site_backup(site=site.name, bucket="bahrain.backups.frappe.cloud")
		other_backup = create_test_site_backup(site=site.name, bucket="mumbai.backups.frappe.cloud")

		site.unavail_bahrain_backups()

		self.assertEqual(
			frappe.db.get_value("Site Backup", bahrain_backup.name, "files_availability"),
			"Unavailable",
		)
		self.assertEqual(
			frappe.db.get_value("Site Backup", other_backup.name, "files_availability"),
			"Available",
		)

	def test_unavail_bahrain_backups_does_not_touch_status_field(self):
		"""files_availability is flipped, but the backup's status stays a valid option."""
		from press.press.doctype.site_backup.test_site_backup import create_test_site_backup

		site = create_test_site("bahrainsite")
		bahrain_backup = create_test_site_backup(
			site=site.name, bucket="bahrain.backups.frappe.cloud", status="Success"
		)

		site.unavail_bahrain_backups()

		self.assertEqual(frappe.db.get_value("Site Backup", bahrain_backup.name, "status"), "Success")

	def test_unavail_bahrain_backups_only_affects_the_given_site(self):
		from press.press.doctype.site_backup.test_site_backup import create_test_site_backup

		this_site = create_test_site("bahrainsite")
		other_site = create_test_site("otherbahrainsite")
		this_backup = create_test_site_backup(site=this_site.name, bucket="bahrain.backups.frappe.cloud")
		other_backup = create_test_site_backup(site=other_site.name, bucket="bahrain.backups.frappe.cloud")

		this_site.unavail_bahrain_backups()

		self.assertEqual(
			frappe.db.get_value("Site Backup", this_backup.name, "files_availability"),
			"Unavailable",
		)
		self.assertEqual(
			frappe.db.get_value("Site Backup", other_backup.name, "files_availability"),
			"Available",
		)

	@patch("press.press.doctype.remote_file.remote_file.delete_remote_backup_objects")
	def test_delete_offsite_backups_skips_bahrain_backups(self, mock_delete):
		"""Bahrain backups must not be sent to S3 deletion while the bucket is unhealthy."""
		from press.press.doctype.site_backup.test_site_backup import create_test_site_backup

		site = create_test_site("bahrainsite")
		bahrain_backup = create_test_site_backup(site=site.name, bucket="bahrain.backups.frappe.cloud")
		other_backup = create_test_site_backup(site=site.name, bucket="mumbai.backups.frappe.cloud")

		site.delete_offsite_backups(keep_latest=False)

		deleted_files = mock_delete.call_args.args[0]
		bahrain_files = {
			bahrain_backup.remote_database_file,
			bahrain_backup.remote_public_file,
			bahrain_backup.remote_private_file,
		}
		other_files = {
			other_backup.remote_database_file,
			other_backup.remote_public_file,
			other_backup.remote_private_file,
		}
		self.assertTrue(bahrain_files.isdisjoint(deleted_files))
		self.assertTrue(other_files.issubset(set(deleted_files)))

	@patch("press.press.doctype.remote_file.remote_file.delete_remote_backup_objects")
	def test_delete_offsite_backups_deletes_the_site_config_file(self, mock_delete):
		from press.press.doctype.remote_file.test_remote_file import create_test_remote_file
		from press.press.doctype.site_backup.test_site_backup import create_test_site_backup

		site = create_test_site("configsite")
		backup = create_test_site_backup(site=site.name)
		config_file = create_test_remote_file(site.name).name
		backup.db_set("remote_config_file", config_file)

		site.delete_offsite_backups(keep_latest=False)

		self.assertIn(config_file, mock_delete.call_args.args[0])


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
@patch("frappe.sendmail", new=Mock())
class TestSiteInArchivedCluster(FrappeTestCase):
	"""An archived region is hidden from customers, so we must not charge for it either."""

	def setUp(self):
		from press.press.doctype.cluster.test_cluster import create_test_cluster
		from press.press.doctype.server.test_server import create_test_server
		from press.press.doctype.team.test_team import create_test_press_admin_team

		self.team = create_test_press_admin_team()
		self.cluster = create_test_cluster(name="Bahrain")
		server = create_test_server(cluster=self.cluster.name)
		self.site = create_test_site("hiddenregionsite", server=server.name, team=self.team.name)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def archive_the_region(self):
		frappe.db.set_value("Cluster", self.cluster.name, "status", "Archived")

	def test_site_is_charged_while_its_region_is_active(self):
		self.assertTrue(self.site.can_charge_for_subscription())

	def test_site_is_not_charged_once_its_region_is_archived(self):
		self.archive_the_region()

		self.assertFalse(self.site.can_charge_for_subscription())

	def test_subscription_creates_no_usage_record_for_a_site_in_an_archived_region(self):
		from press.press.doctype.subscription.test_subscription import create_test_subscription

		plan = create_test_plan("Site")
		subscription = create_test_subscription(self.site.name, plan.name, self.team.name)
		self.archive_the_region()

		self.assertIsNone(subscription.create_usage_record())

	def test_site_in_an_active_region_is_not_marked_archived(self):
		self.assertFalse(self.site.in_archived_cluster)

	def test_site_in_an_archived_region_is_marked_archived(self):
		self.archive_the_region()

		self.assertTrue(self.site.in_archived_cluster)


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestSiteConfigJSONValidation(FrappeTestCase):
	"""A JSON config value that isn't an object breaks every later save of the site."""

	def setUp(self):
		self.site = create_test_site("testsubdomain")
		frappe.get_doc({"doctype": "Site Config Key", "key": "test_limits", "type": "JSON"}).insert()

	def tearDown(self):
		frappe.db.rollback()

	def test_json_config_key_accepts_an_object(self):
		self.site.update_config({"test_limits": {"space": 1}})
		self.assertEqual(json.loads(self.site.config)["test_limits"], {"space": 1})

	def test_json_config_key_accepts_an_array(self):
		self.site.update_config({"test_limits": ["space"]})
		self.assertEqual(json.loads(self.site.config)["test_limits"], ["space"])

	def test_json_config_key_rejects_a_value_that_isnt_json(self):
		self.assertRaisesRegex(
			frappe.ValidationError,
			"is not valid JSON",
			self.site.update_config,
			{"test_limits": "{space: 1}"},
		)
		self.site.reload()
		self.assertNotIn("test_limits", json.loads(self.site.config))

	def test_json_config_key_rejects_a_json_string(self):
		"""A JSON string decodes to a scalar, gets stored as plain text and can't be read back."""
		self.assertRaisesRegex(
			frappe.ValidationError,
			"must be a JSON object or array",
			self.site.update_config,
			{"test_limits": '"abc"'},
		)
		self.site.reload()
		self.assertNotIn("test_limits", json.loads(self.site.config))

	def test_json_config_key_rejects_a_number(self):
		self.assertRaisesRegex(
			frappe.ValidationError,
			"must be a JSON object or array",
			self.site.update_config,
			{"test_limits": 1},
		)
		self.site.reload()
		self.assertNotIn("test_limits", json.loads(self.site.config))

	def test_site_with_a_json_config_key_can_be_saved_again(self):
		self.site.update_config({"test_limits": {"space": 1}})
		self.site.reload()
		self.site.save()

	def _broken_site_with_fatal_update(
		self, backup_type: str = "Logical", deploy_type: str = "Migrate"
	) -> Site:
		from press.press.doctype.site_update.test_site_update import create_test_site_update

		site = create_test_site("fatalupdate")
		site_update = create_test_site_update(
			site.name, site.group, "Fatal", ignore_validate=True, deploy_type=deploy_type
		)
		site_update.db_set("backup_type", backup_type)
		site.db_set("fatal_site_update", site_update.name)
		site.db_set("status", "Broken")
		site.reload()
		return site

	def test_restore_tables_is_rejected_when_site_has_no_fatal_update(self):
		site = create_test_site("healthysite")

		self.assertRaisesRegex(
			frappe.ValidationError, "no failed update to recover from", site.restore_tables
		)

	@patch("press.api.server.prometheus_instant_value", new=Mock(return_value=1))
	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_restore_tables_is_rejected_while_another_restore_runs(self):
		site = self._site_with_a_running_table_restore()

		self.assertRaisesRegex(frappe.ValidationError, "is already running on this site", site.restore_tables)
		self.assertEqual(
			frappe.db.count("Agent Job", {"site": site.name, "job_type": "Restore Site Tables"}),
			1,
			"The refused restore must not have created a second job",
		)

	@patch("press.api.server.prometheus_instant_value", new=Mock(return_value=1))
	@patch.object(Agent, "get_site_info", new=Mock(return_value={"config": {"maintenance_mode": 0}}))
	def test_restore_tables_is_rejected_when_site_is_out_of_maintenance_mode(self):
		# The user may have activated the site by hand. A restore would overwrite the
		# data they entered since.
		site = self._broken_site_with_fatal_update()

		self.assertRaisesRegex(frappe.ValidationError, "out of maintenance mode", site.restore_tables)
		self.assertFalse(
			frappe.db.exists("Agent Job", {"site": site.name, "job_type": "Restore Site Tables"}),
			"The refused restore must not have created a job",
		)

	@patch("press.api.server.prometheus_instant_value", new=Mock(return_value=None))
	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_force_restore_tables_skips_the_checks_for_a_system_user(self):
		# The operator can see things the checks cannot, so force skips them. Here the
		# database server reports no metric, which normally refuses the restore.
		site = self._broken_site_with_fatal_update()

		site.restore_tables(force=True)

		self.assertTrue(
			frappe.db.exists("Agent Job", {"site": site.name, "job_type": "Restore Site Tables"}),
			"A forced restore should run even without proof that the database is up",
		)

	@patch("press.api.server.prometheus_instant_value", new=Mock(return_value=1))
	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_force_restore_tables_still_refuses_while_another_restore_runs(self):
		# Two restores against one database corrupt it, so force must not skip that check.
		site = self._site_with_a_running_table_restore()

		self.assertRaisesRegex(
			frappe.ValidationError,
			"is already running on this site",
			lambda: site.restore_tables(force=True),
		)

	@patch("press.api.server.prometheus_instant_value", new=Mock(return_value=None))
	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_force_restore_tables_is_ignored_for_a_user_who_is_not_a_system_user(self):
		site = self._broken_site_with_fatal_update()
		team_user = frappe.db.get_value("Team", site.team, "user")
		frappe.db.set_value("User", team_user, "user_type", "Website User")
		frappe.clear_cache(doctype="User")
		frappe.set_user(team_user)

		self.assertRaisesRegex(
			frappe.ValidationError,
			"database server is not up",
			lambda: site.restore_tables(force=True),
		)

	def test_deactivate_on_a_trial_plan_names_the_site_in_the_error(self):
		site = create_test_site()
		site.db_set("plan", create_test_plan("Site", is_trial_plan=True).name)

		self.assertRaisesRegex(
			frappe.ValidationError,
			f"The site {site.name} is currently on a trial plan",
			site.deactivate,
		)

	def _site_with_a_running_table_restore(self) -> Site:
		from press.press.doctype.agent_job.test_agent_job import create_test_agent_job

		site = self._broken_site_with_fatal_update()
		running_restore = create_test_agent_job("Restore Site Tables", server=site.server, status="Running")
		running_restore.db_set("site", site.name)
		return site

	@patch("press.api.server.prometheus_instant_value", new=Mock(return_value=None))
	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_restore_tables_is_rejected_when_database_reports_no_metrics(self):
		# A database server that is down stops reporting mysql_up at all. Without a metric
		# we cannot tell the database is back, so the one-shot restore must not be spent.
		site = self._broken_site_with_fatal_update()

		self.assertRaisesRegex(frappe.ValidationError, "database server is not up", site.restore_tables)
		self.assertFalse(
			frappe.db.exists("Agent Job", {"site": site.name, "job_type": "Restore Site Tables"}),
			"Restore Site Tables must not run without proof that the database is up",
		)

	@patch("press.api.server.prometheus_instant_value", new=Mock(return_value=1))
	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	@patch.object(
		Site, "ping", new=Mock(return_value=Mock(status_code=200, json=lambda: {"message": "pong"}))
	)
	@patch.object(Agent, "get_site_info", new=Mock(return_value={"config": {"maintenance_mode": 1}}))
	def test_restore_tables_runs_for_a_site_in_read_only_maintenance_that_answers_ping(self):
		# Read-only maintenance still serves reads, so the site answers ping. No data
		# can be written, so the restore is safe.
		site = self._broken_site_with_fatal_update()

		site.restore_tables()

		self.assertTrue(
			frappe.db.exists("Agent Job", {"site": site.name, "job_type": "Restore Site Tables"}),
			"A site still in maintenance mode must be restorable, even when it answers ping",
		)

	@patch("press.api.server.prometheus_instant_value", new=Mock(return_value=1))
	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	@patch.object(Agent, "get_site_info", new=Mock(return_value={"config": {"maintenance_mode": 1}}))
	def test_restore_tables_creates_restore_job_when_database_is_up(self):
		site = self._broken_site_with_fatal_update()

		site.restore_tables()

		self.assertTrue(
			frappe.db.exists("Agent Job", {"site": site.name, "job_type": "Restore Site Tables"}),
			"Restore Site Tables should run once the database reports itself up",
		)

	@patch("press.api.server.prometheus_instant_value", new=Mock(return_value=1))
	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_restore_tables_is_rejected_when_the_failed_update_was_a_pull(self):
		# A pull update takes no backup at all, so there is no dump to read.
		site = self._broken_site_with_fatal_update(deploy_type="Pull")

		self.assertRaisesRegex(frappe.ValidationError, "did not migrate the site", site.restore_tables)
		self.assertFalse(
			frappe.db.exists("Agent Job", {"site": site.name, "job_type": "Restore Site Tables"}),
			"Restore Site Tables must not run for an update that took no backup",
		)

	@patch("press.api.server.prometheus_instant_value", new=Mock(return_value=1))
	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_force_restore_tables_still_refuses_an_update_that_was_a_pull(self):
		# There is no dump to read, for any user.
		site = self._broken_site_with_fatal_update(deploy_type="Pull")

		self.assertRaisesRegex(
			frappe.ValidationError,
			"did not migrate the site",
			lambda: site.restore_tables(force=True),
		)

	@patch("press.api.server.prometheus_instant_value", new=Mock(return_value=1))
	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_restore_tables_is_rejected_when_the_failed_update_used_a_physical_backup(self):
		# A physical update restores from a snapshot, and its site stays on the destination
		# bench. A table restore has no dump to read. A success activates the site and
		# clears the fatal update.
		site = self._broken_site_with_fatal_update("Physical")

		self.assertRaisesRegex(frappe.ValidationError, "used a Physical backup", site.restore_tables)
		self.assertFalse(
			frappe.db.exists("Agent Job", {"site": site.name, "job_type": "Restore Site Tables"}),
			"Restore Site Tables must not run for an update that took a physical backup",
		)

	@patch("press.api.server.prometheus_instant_value", new=Mock(return_value=1))
	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_force_restore_tables_still_refuses_an_update_that_took_a_physical_backup(self):
		# There is no dump to read, for any user.
		site = self._broken_site_with_fatal_update("Physical")

		self.assertRaisesRegex(
			frappe.ValidationError,
			"used a Physical backup",
			lambda: site.restore_tables(force=True),
		)

	@patch("press.api.server.prometheus_instant_value", new=Mock(return_value=1))
	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_restore_tables_is_rejected_when_a_newer_site_update_exists(self):
		from press.press.doctype.site_update.test_site_update import create_test_site_update

		# The newer update has to exist before the site is marked fatal — a fatal update
		# blocks new ones.
		site = create_test_site("newerupdate")
		fatal_update = create_test_site_update(site.name, site.group, "Fatal", ignore_validate=True)
		newer_update = create_test_site_update(site.name, site.group, "Success", ignore_validate=True)
		site.db_set("fatal_site_update", fatal_update.name)
		site.db_set("status", "Broken")
		site.reload()

		self.assertRaisesRegex(
			frappe.ValidationError,
			f"Site Update {newer_update.name} ran after the failed one",
			site.restore_tables,
		)
		self.assertFalse(
			frappe.db.exists("Agent Job", {"site": site.name, "job_type": "Restore Site Tables"}),
			"Restore Site Tables must not run once a newer update has moved the site on",
		)

	def test_dedicated_server_plan_does_not_get_a_rate_limit(self):
		"""Sites on a dedicated server must not be usage tracked, whatever the plan is named."""
		plan = create_test_plan("Site", cpu_time=10, dedicated_server_plan=True)
		site = Site({"doctype": "Site", "plan": plan.name})

		self.assertEqual(site.get_plan_config()["rate_limit"], {})

	def test_shared_server_plan_gets_a_rate_limit_from_cpu_time(self):
		plan = create_test_plan("Site", cpu_time=10)
		site = Site({"doctype": "Site", "plan": plan.name})

		self.assertEqual(site.get_plan_config()["rate_limit"], {"limit": 36000, "window": 86400})

	def test_site_moved_to_dedicated_plan_on_creation_does_not_keep_the_chosen_plans_rate_limit(self):
		"""validate_site_plan swaps a shared plan for a dedicated one after before_insert wrote the config."""
		create_test_plan("Site", cpu_time=10, dedicated_server_plan=True)
		shared_plan = create_test_plan("Site", cpu_time=2)

		site = create_test_site(subscription_plan=shared_plan.name)

		self.assertTrue(frappe.db.get_value("Site Plan", site.subscription_plan, "dedicated_server_plan"))
		self.assertEqual(json.loads(site.config)["rate_limit"], {})


class TestSiteConfigNumberValues(FrappeTestCase):
	def setUp(self):
		self.site = create_test_site("testsubdomain")

	def tearDown(self):
		frappe.db.rollback()

	def test_number_config_value_keeps_its_decimals(self):
		self.site.update_config({"test_ratio": 1.5})
		self.assertEqual(json.loads(self.site.config)["test_ratio"], 1.5)

	def test_whole_number_config_value_is_written_as_an_integer(self):
		self.site.update_config({"test_ratio": 5.0})
		self.assertEqual(json.loads(self.site.config)["test_ratio"], 5)
		self.assertIsInstance(json.loads(self.site.config)["test_ratio"], int)

	def test_number_config_value_that_is_not_finite_is_rejected(self):
		self.assertRaisesRegex(
			frappe.ValidationError,
			"must be a finite number",
			self.site.update_config,
			{"test_ratio": float("inf")},
		)


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestSiteConfigEncryptionKeyValidation(FrappeTestCase):
	def setUp(self):
		self.site = create_test_site("testsubdomain")
		for key in ENCRYPTION_KEYS:
			if not frappe.db.exists("Site Config Key", key):
				frappe.get_doc({"doctype": "Site Config Key", "key": key, "type": "Password"}).insert()

	def tearDown(self):
		frappe.db.rollback()

	def set_key(self, **extra) -> str:
		key = Fernet.generate_key().decode()
		self.site.update_config({"encryption_key": key, "backup_encryption_key": "passphrase", **extra})
		return key

	def last_config_request(self) -> dict:
		filters = {"job_type": "Update Site Configuration", "site": self.site.name}
		return json.loads(frappe.get_last_doc("Agent Job", filters).request_data)

	def test_encryption_key_that_is_not_a_fernet_key_is_rejected(self):
		rows = [{"key": "encryption_key", "value": "not-a-fernet-key", "type": "Password"}]
		for update, config in (
			(self.site.update_config, {"encryption_key": "not-a-fernet-key"}),
			(self.site.update_site_config, rows),
		):
			with self.subTest(update=update.__name__):
				self.assertRaisesRegex(frappe.ValidationError, "not a valid encryption key", update, config)
				self.site.reload()
				self.assertNotIn("encryption_key", json.loads(self.site.config))

	def test_backup_encryption_key_can_be_any_passphrase(self):
		self.set_key()
		self.assertEqual(json.loads(self.site.config)["backup_encryption_key"], "passphrase")

	def test_full_config_write_keeps_encryption_keys_that_were_not_sent(self):
		key = self.set_key()
		for rows in (
			[{"key": "key1", "value": "value1", "type": "String"}],
			[{"key": "encryption_key", "value": None, "type": "Password"}],
		):
			with self.subTest(rows=rows):
				self.site.update_site_config(rows)
				config = json.loads(self.site.config)
				self.assertEqual(config["encryption_key"], key)
				self.assertEqual(config["backup_encryption_key"], "passphrase")

	def test_full_config_write_replaces_an_encryption_key_that_was_sent(self):
		self.set_key()
		new_key = Fernet.generate_key().decode()
		self.site.update_site_config([{"key": "encryption_key", "value": new_key, "type": "Password"}])
		self.assertEqual(json.loads(self.site.config)["encryption_key"], new_key)

	def test_agent_is_never_told_to_remove_an_encryption_key(self):
		self.set_key(key1="value1")
		with patch.object(Agent, "get_similar_in_execution_job", return_value=None):
			self.site.delete_multiple_config(["key1", *ENCRYPTION_KEYS])
		self.assertEqual(self.last_config_request()["remove"], ["key1"])

	def test_encryption_keys_cannot_be_deleted(self):
		key = self.set_key()
		for name in ENCRYPTION_KEYS:
			with self.subTest(key=name):
				self.assertRaisesRegex(
					frappe.ValidationError, f"can't delete <b>{name}</b>", self.site.delete_config, name
				)
		self.assertEqual(json.loads(self.site.config)["encryption_key"], key)

	def test_restore_saves_the_encryption_key_of_the_backup(self):
		from press.press.doctype.agent_job.test_agent_job import create_test_agent_job

		self.set_key()
		old_key = Fernet.generate_key().decode()
		job = create_test_agent_job("Restore Site", server=self.site.server, status="Success")
		job.update({"site": self.site.name, "output": "frappe 15.0.0"})
		job.request_data = json.dumps({"sanitized_config_content": {"encryption_key": old_key}})
		self.site.db_set("status", "Installing")

		process_restore_job_update(job)

		config = json.loads(frappe.db.get_value("Site", self.site.name, "config"))
		self.assertEqual(config["encryption_key"], old_key)
		self.assertEqual(config["backup_encryption_key"], "passphrase")

	def test_fernet_encryption_key_is_saved(self):
		value = Fernet.generate_key().decode()
		self.site.update_config({"encryption_key": value})
		self.assertEqual(json.loads(self.site.config)["encryption_key"], value)

	def test_encryption_key_saved_unchanged_from_dashboard_keeps_its_value(self):
		value = Fernet.generate_key().decode()
		self.site.update_config({"encryption_key": value})
		self.site.update_config({"encryption_key": "*******"})
		self.assertEqual(json.loads(self.site.config)["encryption_key"], value)


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestArchiveSiteJobUpdate(FrappeTestCase):
	"""A skipped Archive Site step must not mark the site Archived."""

	def setUp(self):
		self.site = create_test_site("testsubdomain")

	def tearDown(self):
		frappe.db.rollback()

	def _create_archive_jobs(self, archive_job_status: str) -> AgentJob:
		"""Create the pair of jobs an archive runs, with the upstream one done."""
		from press.press.doctype.agent_job.test_agent_job import create_test_agent_job

		upstream_job = create_test_agent_job(
			"Remove Site from Upstream", server=self.site.server, status="Success"
		)
		upstream_job.db_set("site", self.site.name)
		self._set_step_status(upstream_job, "Remove Site File from Upstream Directory", "Success")

		archive_job = create_test_agent_job(
			"Archive Site", server=self.site.server, status=archive_job_status
		)
		archive_job.db_set("site", self.site.name)
		return archive_job

	def _set_step_status(self, job: AgentJob, step_name: str, status: str):
		frappe.db.set_value(
			"Agent Job Step", {"agent_job": job.name, "step_name": step_name}, "status", status
		)

	def test_archive_step_skipped_after_a_stuck_backup_marks_the_site_broken(self):
		"""The job died while Backup Site was still running, so the site is still on the bench."""
		archive_job = self._create_archive_jobs("Failure")
		self._set_step_status(archive_job, "Backup Site", "Running")
		self._set_step_status(archive_job, "Archive Site", "Skipped")

		process_archive_site_job_update(archive_job)

		self.site.reload()
		self.assertEqual(self.site.status, "Broken")
		self.assertTrue(self.site.archive_failed)

	def test_archive_step_skipped_after_a_failed_backup_upload_marks_the_site_broken(self):
		"""Backup Site succeeded, the upload failed, so Archive Site never ran."""
		archive_job = self._create_archive_jobs("Failure")
		self._set_step_status(archive_job, "Backup Site", "Success")
		self._set_step_status(archive_job, "Upload Site Backup to S3", "Failure")
		self._set_step_status(archive_job, "Archive Site", "Skipped")

		process_archive_site_job_update(archive_job)

		self.site.reload()
		self.assertEqual(self.site.status, "Broken")
		self.assertTrue(self.site.archive_failed)

	@patch("press.press.doctype.site.site.site_cleanup_after_archive", new=Mock())
	def test_archive_backup_is_recorded_when_the_upstream_job_finishes_last(self):
		archive_job = self._create_archive_jobs("Success")
		for step in ("Backup Site", "Upload Site Backup to S3", "Archive Site"):
			self._set_step_status(archive_job, step, "Success")
		database = {"file": "database.sql.gz", "size": 100, "url": "https://example.com/database.sql.gz"}
		archive_job.db_set(
			"data", json.dumps({"backups": {"database": database}, "offsite": {"database.sql.gz": "path"}})
		)
		upstream_job = frappe.get_last_doc(
			"Agent Job", {"job_type": "Remove Site from Upstream", "site": self.site.name}
		)

		process_archive_site_job_update(upstream_job)

		self.assertEqual(frappe.db.get_value("Site", self.site.name, "status"), "Archived")
		self.assertTrue(frappe.db.exists("Site Backup", {"job": archive_job.name, "offsite": True}))

	def test_step_skipped_by_a_successful_job_still_counts_as_removed(self):
		"""The agent skips a step it has no work for. That job succeeded, so nothing is left behind."""
		from press.press.doctype.agent_job.test_agent_job import create_test_agent_job

		job = create_test_agent_job("Remove Site from Upstream", server=self.site.server, status="Success")
		self._set_step_status(job, "Remove Site File from Upstream Directory", "Skipped")

		self.assertEqual(get_remove_step_status(job), "Skipped")


@patch("press.press.doctype.site.site.get_communication_info", new=Mock(return_value=["owner@example.com"]))
class TestNotifyTeamsNearingStorageLimits(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def _site_with_usage(self, team: str, disk: int = 0, database: int = 0, **kwargs) -> Site:
		site = create_test_site(team=team, free=kwargs.pop("free", False), **kwargs)
		frappe.db.set_value(
			"Site", site.name, {"current_disk_usage": disk, "current_database_usage": database}
		)
		return site

	def _notify(self, **kwargs) -> dict[str, dict]:
		with patch.object(frappe, "sendmail") as sendmail:
			notify_teams_nearing_storage_limits(**kwargs)
		return {call.kwargs["reference_name"]: call.kwargs for call in sendmail.call_args_list}

	def test_sends_one_email_per_team_with_only_its_sites_above_threshold(self):
		team_one, team_two = create_test_team(), create_test_team()
		disk_heavy = self._site_with_usage(team_one.name, disk=90)
		database_heavy = self._site_with_usage(team_one.name, database=85)
		self._site_with_usage(team_one.name, disk=40, database=40)
		self._site_with_usage(team_two.name, disk=95)

		calls = self._notify(threshold=80)

		team_one_call = calls[team_one.name]
		self.assertEqual(team_one_call["template"], "sites_nearing_storage_limits")
		self.assertEqual(
			[s.name for s in team_one_call["args"]["sites"]], [disk_heavy.name, database_heavy.name]
		)
		self.assertEqual(team_one_call["args"]["site_count"], 2)
		self.assertFalse(team_one_call["args"]["over_limit"])
		self.assertIn("close to", team_one_call["subject"])
		self.assertEqual(calls[team_two.name]["args"]["site_count"], 1)

	def test_flags_team_with_a_site_over_the_limit(self):
		team = create_test_team()
		self._site_with_usage(team.name, database=110)

		team_call = self._notify()[team.name]

		self.assertTrue(team_call["args"]["over_limit"])
		self.assertIn("Action needed", team_call["subject"])

	def test_default_notifies_only_sites_at_or_over_the_limit(self):
		team = create_test_team()
		at_limit = self._site_with_usage(team.name, disk=100)
		self._site_with_usage(team.name, database=99)

		team_call = self._notify()[team.name]

		self.assertEqual([s.name for s in team_call["args"]["sites"]], [at_limit.name])
		self.assertTrue(team_call["args"]["over_limit"])
		self.assertIn("reached", team_call["subject"])

	def test_skips_team_with_sites_just_under_the_limit(self):
		team = create_test_team()
		self._site_with_usage(team.name, disk=99, database=99)

		self.assertNotIn(team.name, self._notify())

	def test_skips_free_sites_and_free_teams(self):
		team = create_test_team()
		free_team = create_test_team(free_account=True)
		self._site_with_usage(team.name, disk=100, free=True)
		self._site_with_usage(free_team.name, disk=100)

		calls = self._notify()

		self.assertNotIn(team.name, calls)
		self.assertNotIn(free_team.name, calls)

	def _mark_notified(self, team: str, threshold: int = 100, over_limit: bool = True):
		message_id = notice_message_id(
			"storage-limit-notice",
			team,
			{
				"threshold": threshold,
				"action_url": "https://cloud.frappe.io/dashboard",
				"over_limit": over_limit,
			},
		)
		return frappe.get_doc(
			{
				"doctype": "Email Queue",
				"sender": "notifications@frappe.io",
				"message": "sent",
				"status": "Sent",
				"message_id": message_id,
			}
		).insert(ignore_permissions=True)

	def test_skips_team_already_notified_within_window(self):
		team = create_test_team()
		self._site_with_usage(team.name, disk=100)
		self._mark_notified(team.name)

		self.assertNotIn(team.name, self._notify())
		self.assertIn(team.name, self._notify(threshold=90))

	def test_notifies_again_once_the_default_window_has_passed(self):
		team = create_test_team()
		self._site_with_usage(team.name, disk=100)
		email_queue = self._mark_notified(team.name)
		email_queue.db_set(
			"creation", frappe.utils.add_days(frappe.utils.now_datetime(), -4), update_modified=False
		)

		self.assertIn(team.name, self._notify())

	def test_near_limit_notice_does_not_suppress_over_limit_notice(self):
		team = create_test_team()
		self._site_with_usage(team.name, disk=110)
		self._mark_notified(team.name, threshold=80, over_limit=False)

		team_call = self._notify(threshold=80)[team.name]

		self.assertTrue(team_call["args"]["over_limit"])

	def test_skips_team_without_recipients(self):
		team = create_test_team()
		self._site_with_usage(team.name, disk=100)

		with patch("press.press.doctype.site.site.get_communication_info", return_value=[]):
			self.assertNotIn(team.name, self._notify())

	def test_template_renders_usage_for_each_site(self):
		team = create_test_team()
		site = self._site_with_usage(team.name, disk=100, database=30)
		args = self._notify()[team.name]["args"]

		html = frappe.get_template("templates/emails/sites_nearing_storage_limits.html").render(args)

		self.assertIn(site.name, html)
		self.assertIn("100%", html)
		self.assertNotIn("30%", html)


class TestRotateDatabasePassword(FrappeTestCase):
	def setUp(self):
		self.site = create_test_site("rotatedbpassword")
		self.site_config = {"db_name": "_db1", "db_password": "password"}  # pragma: allowlist secret

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_users_outside_the_sites_team_cannot_rotate(self):
		user = frappe.get_doc(
			{"doctype": "User", "email": frappe.mock("email"), "first_name": "Staff"}
		).insert()

		with self.set_user(user.name), self.assertRaisesRegex(frappe.PermissionError, "Only team admins"):
			self.site.rotate_database_password()

	@patch("press.press.doctype.site.site.log_site_activity")
	@patch("press.press.doctype.site.site.Agent")
	@patch("press.press.doctype.site.site.Ansible")
	def test_rotate_changes_password_on_database_then_in_site_config(self, ansible, agent, log_activity):
		ansible.return_value.run.return_value = Mock(status="Success")

		with patch.object(Site, "fetch_info", return_value={"config": self.site_config}):
			self.site._rotate_database_password()

		variables = ansible.call_args.kwargs["variables"]
		self.assertEqual(variables["db_user"], "_db1")
		# PASSWORD('password') in MariaDB, so the playbook can compare it with the user's current one
		expected_hash = "*2470C0C06DEE42FD1618BB99005ADCA2EC9D1E19"  # pragma: allowlist secret
		self.assertEqual(variables["current_password_hash"], expected_hash)
		self.assertEqual(ansible.call_args.kwargs["playbook"], "mariadb_change_site_password.yml")
		create_agent_job = agent.return_value.create_agent_job
		_, path, data = create_agent_job.call_args.args
		self.assertEqual(path, f"benches/{self.site.bench}/sites/{self.site.name}/config")
		self.assertEqual(data, {"config": {"db_password": variables["db_password"]}, "remove": []})
		self.assertFalse(create_agent_job.call_args.kwargs["deduplicate"])

	@patch("press.press.doctype.site.site.log_site_activity")
	@patch("press.press.doctype.site.site.Agent")
	@patch("press.press.doctype.site.site.Ansible")
	def test_rotate_targets_the_benchs_database_server(self, ansible, agent, log_activity):
		from press.press.doctype.database_server.test_database_server import create_test_database_server

		benchs_database_server = create_test_database_server()
		frappe.db.set_value("Bench", self.site.bench, "database_server", benchs_database_server.name)
		ansible.return_value.run.return_value = Mock(status="Success")

		with patch.object(Site, "fetch_info", return_value={"config": self.site_config}):
			self.site._rotate_database_password()

		self.assertEqual(ansible.call_args.kwargs["server"].name, benchs_database_server.name)

	@patch("press.press.doctype.site.site.Agent")
	@patch("press.press.doctype.site.site.Ansible")
	def test_rotate_fails_and_leaves_site_config_alone_when_play_fails(self, ansible, agent):
		ansible.return_value.run.return_value = Mock(status="Failure")
		ansible.return_value.run.return_value.name = "play-1"

		with (
			patch.object(Site, "fetch_info", return_value={"config": self.site_config}),
			self.assertRaisesRegex(frappe.ValidationError, "Couldn't change the database password.*play-1"),
		):
			self.site._rotate_database_password()

		agent.return_value.create_agent_job.assert_not_called()

	@patch("press.press.doctype.site.site.Ansible")
	def test_rotate_accepts_only_a_plain_database_user(self, ansible):
		for db_user in ("_db1 _db2", "_db1'", "{{ _db1 }}", "_db1\n"):
			with (
				self.subTest(db_user=db_user),
				patch.object(
					Site, "fetch_info", return_value={"config": self.site_config | {"db_user": db_user}}
				),
				self.assertRaisesRegex(frappe.ValidationError, "database user in the site config"),
			):
				self.site._rotate_database_password()

		ansible.assert_not_called()

	@patch("press.press.doctype.site.site.Ansible")
	def test_rotate_refuses_while_a_previous_rotation_is_pending(self, ansible):
		create_pending_config_job(self.site, {"db_password": "older-value"})  # pragma: allowlist secret

		# Patched after the job is created; inserting an Agent Job enqueues its request too
		with patch("press.press.doctype.site.site.frappe.enqueue_doc") as enqueue_doc:
			for rotate in (self.site.rotate_database_password, self.site._rotate_database_password):
				with self.assertRaisesRegex(frappe.ValidationError, "password change is still running"):
					rotate()

		enqueue_doc.assert_not_called()
		ansible.assert_not_called()

	def test_rotate_is_not_blocked_by_other_pending_config_updates(self):
		create_pending_config_job(self.site, {"maintenance_mode": 1})

		with patch("press.press.doctype.site.site.frappe.enqueue_doc") as enqueue_doc:
			self.site.rotate_database_password()

		self.assertEqual(enqueue_doc.call_args.kwargs["job_id"], f"rotate_database_password:{self.site.name}")
		self.assertTrue(enqueue_doc.call_args.kwargs["deduplicate"])

	def test_an_older_rotation_cannot_be_retried_after_a_newer_one(self):
		older = create_pending_config_job(
			self.site,
			{"db_password": "older-value"},  # pragma: allowlist secret
		)
		older.db_set({"status": "Failure", "creation": frappe.utils.add_to_date(None, minutes=-5)})
		newer = create_pending_config_job(
			self.site,
			{"db_password": "newer-value"},  # pragma: allowlist secret
		)
		older.reload()

		jobs_before = frappe.db.count("Agent Job")
		for retry in (older.retry, older.retry_in_place):
			with self.assertRaisesRegex(frappe.ValidationError, "newer database password rotation exists"):
				retry()
		self.assertEqual(frappe.db.count("Agent Job"), jobs_before)

		with patch("press.press.doctype.agent_job.agent_job.frappe.db.commit"):
			newer.retry_in_place()


class TestRotateDatabasePasswordFromDashboard(FrappeTestCase):
	def setUp(self):
		from press.press.doctype.press_role.test_press_role import create_permission_role
		from press.press.doctype.press_role.test_press_role import create_user as create_press_user

		self.team = create_test_team()
		self.site = create_test_site("rotatedbpassworddashboard", team=self.team.name)
		self.member = create_press_user(f"{frappe.generate_hash(length=8)}@example.com").name
		self.team.append("team_members", {"user": self.member})
		self.team.save()
		self.role = create_permission_role(self.team.name)
		self.role.add_user(self.member)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def act_as_new_employee(self, role: str):
		from press.access.test_employee_consent import create_test_employee

		# Without roles no team member is restricted, so only the employee check can refuse
		self.role.delete()
		self.member = create_test_employee(role).user

	@contextmanager
	def as_member(self, user_type: str = "Website User"):
		frappe.set_user(self.member)
		frappe.session.data.user_type = user_type
		frappe.local.request = frappe._dict(method="POST", headers={"X-Press-Team": self.team.name})
		try:
			yield
		finally:
			del frappe.local.request
			frappe.set_user("Administrator")

	def site_action_names(self) -> list[str]:
		return [action["action"] for action in frappe.get_doc("Site", self.site.name).get_actions()]

	def test_restricted_member_cannot_rotate_or_see_the_action(self):
		with self.as_member():
			self.assertNotIn("Change database password", self.site_action_names())
			with self.assertRaisesRegex(frappe.PermissionError, "Only team admins"):
				frappe.get_doc("Site", self.site.name).rotate_database_password()

	def test_team_admin_can_rotate_and_sees_the_action(self):
		self.role.db_set("admin_access", 1)

		with self.as_member(), patch("press.press.doctype.site.site.frappe.enqueue_doc") as enqueue_doc:
			self.assertIn("Change database password", self.site_action_names())
			frappe.get_doc("Site", self.site.name).rotate_database_password()

		self.assertEqual(enqueue_doc.call_args.args[2], "_rotate_database_password")

	def test_employee_switched_into_the_team_cannot_rotate_or_see_the_action(self):
		self.act_as_new_employee("Press Marketplace Manager")

		with self.as_member(user_type="System User"):
			self.assertEqual(get_current_team(), self.team.name)
			self.assertNotIn("Change database password", self.site_action_names())
			with self.assertRaisesRegex(frappe.PermissionError, "Only team admins"):
				frappe.get_doc("Site", self.site.name).rotate_database_password()

	def test_only_team_admins_can_reset_user_passwords_and_see_the_action(self):
		with self.as_member(), patch.object(Agent, "run_sql_query_in_database") as run_query:
			self.assertNotIn("Reset all user passwords", self.site_action_names())
			with self.assertRaisesRegex(frappe.PermissionError, "Only team admins"):
				frappe.get_doc("Site", self.site.name).reset_user_passwords()
			with self.assertRaisesRegex(frappe.PermissionError, "Only team admins"):
				frappe.get_doc("Site", self.site.name).request_password_reset_code()
		run_query.assert_not_called()

		self.role.db_set("admin_access", 1)
		with self.as_member():
			self.assertIn("Reset all user passwords", self.site_action_names())

	def test_only_team_admins_can_require_two_factor_login_and_see_the_action(self):
		with self.as_member(), patch.object(Agent, "run_sql_query_in_database") as run_query:
			self.assertNotIn("Require two-factor login", self.site_action_names())
			with self.assertRaisesRegex(frappe.PermissionError, "Only team admins"):
				frappe.get_doc("Site", self.site.name).require_two_factor_login()
		run_query.assert_not_called()

		self.role.db_set("admin_access", 1)
		with self.as_member():
			self.assertIn("Require two-factor login", self.site_action_names())

	def test_support_engineer_can_rotate_without_being_in_the_team(self):
		self.act_as_new_employee("Press Support Engineer")

		with (
			self.as_member(user_type="System User"),
			patch("press.press.doctype.site.site.frappe.enqueue_doc") as enqueue_doc,
		):
			frappe.get_doc("Site", self.site.name).rotate_database_password()

		enqueue_doc.assert_called_once()


def create_pending_config_job(site: Site, config: dict):
	from press.press.doctype.agent_job.test_agent_job import create_test_agent_job

	job = create_test_agent_job("Update Site Configuration", server=site.server, status="Pending")
	job.db_set({"site": site.name, "request_data": json.dumps({"config": config, "remove": []})})
	return job


class TestRotateSaasCommunicationSecret(FrappeTestCase):
	def setUp(self):
		self.site = create_test_site("rotatecommsecret")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_only_system_managers_can_rotate_communication_secret(self):
		user = frappe.get_doc(
			{"doctype": "User", "email": frappe.mock("email"), "first_name": "Staff"}
		).insert()

		with self.set_user(user.name), self.assertRaisesRegex(frappe.PermissionError, "System Manager"):
			self.site.rotate_saas_communication_secret()

	@patch("press.press.doctype.site.site.log_site_activity")
	@patch("press.press.doctype.site.site.Agent")
	def test_rotate_saves_new_secret_and_sends_only_it_to_site_config(self, agent, log_activity):
		old_secret = self.site.saas_communication_secret

		self.site.rotate_saas_communication_secret()

		self.site.reload()
		new_secret = self.site.saas_communication_secret
		self.assertTrue(new_secret)
		self.assertNotEqual(new_secret, old_secret)
		self.assertEqual(json.loads(self.site.config)["fc_communication_secret"], new_secret)
		create_agent_job = agent.return_value.create_agent_job
		_, path, data = create_agent_job.call_args.args
		self.assertEqual(path, f"benches/{self.site.bench}/sites/{self.site.name}/config")
		self.assertEqual(data, {"config": {"fc_communication_secret": new_secret}, "remove": []})
		self.assertFalse(create_agent_job.call_args.kwargs["deduplicate"])
		self.assertEqual(log_activity.call_args.kwargs["reason"], "Rotate communication secret")

	@patch("press.press.doctype.site.site.log_site_activity")
	@patch("press.press.doctype.site.site.Agent")
	def test_rotate_deletes_access_tokens_made_with_the_old_secret(self, agent, log_activity):
		from press.saas.doctype.site_access_token.site_access_token import SiteAccessToken

		SiteAccessToken.generate(self.site.name)

		self.site.rotate_saas_communication_secret()

		self.assertFalse(frappe.db.exists("Site Access Token", {"site": self.site.name}))

	@patch("press.press.doctype.site.site.Agent")
	def test_rotate_refuses_while_a_config_update_with_the_old_secret_is_pending(self, agent):
		old_secret = self.site.saas_communication_secret
		create_pending_config_job(
			self.site,
			{"fc_communication_secret": "old-secret"},  # pragma: allowlist secret
		)

		with self.assertRaisesRegex(frappe.ValidationError, "configuration update is still running"):
			self.site.rotate_saas_communication_secret()

		self.assertEqual(frappe.db.get_value("Site", self.site.name, "saas_communication_secret"), old_secret)
		agent.return_value.create_agent_job.assert_not_called()

	@patch("press.press.doctype.site.site.log_site_activity")
	@patch("press.press.doctype.site.site.Agent")
	def test_rotate_is_not_blocked_by_finished_jobs_or_a_pending_password_rotation(self, agent, log_activity):
		finished = create_pending_config_job(
			self.site,
			{"fc_communication_secret": "old-secret"},  # pragma: allowlist secret
		)
		finished.db_set("status", "Failure")
		create_pending_config_job(self.site, {"db_password": "new-password"})  # pragma: allowlist secret

		self.site.rotate_saas_communication_secret()

		agent.return_value.create_agent_job.assert_called_once()

	@patch("press.press.doctype.site.site.Agent")
	def test_rotate_refuses_an_archived_site(self, agent):
		self.site.db_set("status", "Archived")

		with self.assertRaisesRegex(frappe.ValidationError, "This site is archived"):
			self.site.rotate_saas_communication_secret()

		agent.return_value.create_agent_job.assert_not_called()
