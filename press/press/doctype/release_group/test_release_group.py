# Copyright (c) 2020, Frappe and Contributors
# See license.txt

from __future__ import annotations

import json
import typing
from unittest.mock import Mock, patch

import frappe
from frappe.core.utils import find
from frappe.database.database import Database
from frappe.tests.utils import FrappeTestCase

from press.agent import Agent
from press.api.bench import deploy_information
from press.api.client import get_list
from press.overrides import before_request
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.app_release.test_app_release import create_test_app_release
from press.press.doctype.app_source.app_source import AppSource
from press.press.doctype.app_source.test_app_source import create_test_app_source
from press.press.doctype.release_group.release_group import (
	ReleaseGroup,
	new_release_group,
)
from press.press.doctype.server.server import BaseServer
from press.press.doctype.team.test_team import create_test_team

if typing.TYPE_CHECKING:
	from press.press.doctype.app.app import App


# change_app_branch() reads frappe/__init__.py off GitHub to compare major versions.
# Test sources point at frappe/erpnext, which has no such file, so the call 404s — and
# tests shouldn't reach the network anyway. 14 matches create_test_release_group's
# default frappe_version.
mock_frappe_branch_major_version = patch(
	"press.press.doctype.release_group.release_group.fetch_frappe_branch_major_version",
	new=Mock(return_value=14),
)


def mock_free_space(space_required: int):
	def wrapper(*args, **kwargs):
		return space_required

	return wrapper


def mock_image_size(image_size: int):
	def wrapper(*args, **kwargs):
		return {"size": image_size}

	return wrapper


def create_test_release_group(
	apps: list[App],
	user: str | None = None,
	public=False,
	frappe_version="Version 14",
	servers: list[str] | None = None,
	build_server: str | None = None,
	app_sources: list[str] | None = None,
) -> ReleaseGroup:
	"""
	Create Release Group doc.

	Also creates app source
	"""
	user = user or frappe.session.user
	release_group = frappe.get_doc(
		{
			"doctype": "Release Group",
			"version": frappe_version,
			"enabled": True,
			"title": f"Test ReleaseGroup {frappe.generate_hash(length=10)}",
			"team": frappe.get_value("Team", {"user": user}, "name"),
			"public": public,
			"build_server": build_server,
		}
	)

	if not app_sources:
		app_sources = [create_test_app_source(release_group.version, app).name for app in apps]

	for idx, app in enumerate(apps):
		release_group.append("apps", {"app": app.name, "source": app_sources[idx]})

	if servers:
		for server in servers:
			release_group.append("servers", {"server": server})

	release_group.insert(ignore_if_duplicate=True)
	release_group.reload()
	return release_group


# Builds and archives commit, which would keep release groups that later list tests count.
# Patch the base class: Frappe 16 connects with mysqlclient, not PyMySQL.
@patch.object(Database, "commit", Mock())
@patch.object(AppSource, "create_release", create_test_app_release)
class TestReleaseGroup(FrappeTestCase):
	def setUp(self):
		super().setUp()

		self.team = create_test_team().name

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_get_doc_reports_commit_time_of_frappe_on_the_newest_active_bench(self):
		from press.press.doctype.site.test_site import create_test_bench

		now = frappe.utils.now_datetime()
		group = create_test_release_group([create_test_app()])
		older_bench = create_test_bench(group=group, creation=frappe.utils.add_days(now, -10))
		newer_bench = create_test_bench(group=group, creation=now)

		self.set_frappe_commit_time(older_bench.name, -90)
		commit_time = self.set_frappe_commit_time(newer_bench.name, -45)

		doc = frappe._dict()
		group.get_doc(doc)
		self.assertEqual(doc.frappe_updated_on, commit_time)

	def test_number_common_site_config_value_keeps_its_decimals(self):
		group = create_test_release_group([create_test_app()])
		group.append("common_site_config_table", {"key": "test_ratio", "value": 1.5, "type": "Number"})
		group.save()
		self.assertEqual(json.loads(group.common_site_config)["test_ratio"], 1.5)

	def test_new_group_gets_the_pulse_key_of_press_settings_from_version_15(self):
		frappe.db.set_single_value("Press Settings", "pulse_api_key", "test-pulse-key")
		app = create_test_app()

		group = create_test_release_group([app], frappe_version="Version 15")
		self.assertEqual(json.loads(group.common_site_config)["pulse_api_key"], "test-pulse-key")

		older_group = create_test_release_group([app], frappe_version="Version 14")
		self.assertNotIn("pulse_api_key", json.loads(older_group.common_site_config))

	def test_older_group_gets_the_pulse_key_once_when_it_is_saved(self):
		frappe.db.set_single_value("Press Settings", "pulse_api_key", "")
		group = create_test_release_group([create_test_app()], frappe_version="Version 15")
		self.assertNotIn("pulse_api_key", json.loads(group.common_site_config))

		frappe.db.set_single_value("Press Settings", "pulse_api_key", "test-pulse-key")
		group.save()
		group.reload()
		group.save()
		keys = [row.value for row in group.common_site_config_table if row.key == "pulse_api_key"]
		self.assertEqual(keys, ["test-pulse-key"])

	def test_saving_a_group_keeps_its_own_pulse_key(self):
		frappe.db.set_single_value("Press Settings", "pulse_api_key", "")
		group = create_test_release_group([create_test_app()], frappe_version="Version 15")
		group.append("common_site_config_table", {"key": "pulse_api_key", "value": "own", "type": "String"})
		frappe.db.set_single_value("Press Settings", "pulse_api_key", "test-pulse-key")
		group.save()
		keys = [row.value for row in group.common_site_config_table if row.key == "pulse_api_key"]
		self.assertEqual(keys, ["own"])

	def test_get_doc_reports_no_commit_time_when_group_has_no_active_bench(self):
		group = create_test_release_group([create_test_app()])

		doc = frappe._dict()
		group.get_doc(doc)
		self.assertIsNone(doc.frappe_updated_on)

	def set_frappe_commit_time(self, bench: str, days_ago: int):
		release = frappe.db.get_value("Bench App", {"parent": bench, "app": "frappe"}, "release")
		commit_time = frappe.utils.add_days(frappe.utils.now_datetime(), days_ago)
		frappe.db.set_value("App Release", release, "timestamp", commit_time)
		return commit_time

	def test_create_release_group(self):
		app = create_test_app("frappe", "Frappe Framework")
		source = app.add_source(
			frappe_version="Version 12",
			repository_url="https://github.com/frappe/frappe",
			branch="version-12",
			team=self.team,
		)
		group = new_release_group(
			"Test Group",
			"Version 12",
			[{"app": source.app, "source": source.name}],
			team=self.team,
		)
		self.assertEqual(group.title, "Test Group")

	def test_create_release_group_set_app_from_source(self):
		app1 = create_test_app("frappe", "Frappe Framework")
		source1 = app1.add_source(
			frappe_version="Version 12",
			repository_url="https://github.com/frappe/frappe",
			branch="version-12",
			team=self.team,
		)
		app2 = create_test_app("erpnext", "ERPNext")
		source2 = app2.add_source(
			frappe_version="Version 12",
			repository_url="https://github.com/frappe/erpnext",
			branch="version-12",
			team=self.team,
		)
		group = new_release_group(
			"Test Group",
			"Version 12",
			[{"app": source2.app, "source": source1.name}],
			team=self.team,
		)
		self.assertEqual(group.apps[0].app, source1.app)

	def test_create_release_group_fail_when_first_app_is_not_frappe(self):
		app = create_test_app("erpnext", "ERPNext")
		source = app.add_source(
			frappe_version="Version 12",
			repository_url="https://github.com/frappe/erpnext",
			branch="version-12",
			team=self.team,
		)
		self.assertRaises(
			frappe.ValidationError,
			new_release_group,
			"Test Group",
			"Version 12",
			[{"app": source.app, "source": source.name}],
			team=self.team,
		)

	def test_create_release_group_fail_when_duplicate_apps(self):
		app = create_test_app("frappe", "Frappe Framework")
		source = app.add_source(
			frappe_version="Version 12",
			repository_url="https://github.com/frappe/frappe",
			branch="version-12",
			team=self.team,
		)
		self.assertRaises(
			frappe.ValidationError,
			new_release_group,
			"Test Group",
			"Version 12",
			[
				{"app": source.app, "source": source.name},
				{"app": source.app, "source": source.name},
			],
			team=self.team,
		)

	def test_create_release_group_allows_version_mismatch(self):
		# Compatibility is enforced on deploy, not on save — see
		# test_deploy_fails_when_app_incompatible_with_bench_version.
		app = create_test_app("frappe", "Frappe Framework")
		source = app.add_source(
			frappe_version="Version 12",
			repository_url="https://github.com/frappe/frappe",
			branch="version-12",
			team=self.team,
		)
		group = new_release_group(
			"Test Group",
			"Version 13",
			[{"app": source.app, "source": source.name}],
			team=self.team,
		)
		self.assertEqual(group.version, "Version 13")

	def test_editing_group_with_incompatible_app_is_allowed(self):
		"""Compatibility is checked on deploy, not on save.

		Blocking saves meant two incompatible apps deadlocked editing (the UI
		changes one app at a time), so the group must save even with an
		incompatible app present.
		"""
		frappe_app = create_test_app("frappe", "Frappe Framework")
		erpnext_app = create_test_app("erpnext", "ERPNext")
		group = create_test_release_group([frappe_app, erpnext_app], frappe_version="Version 14")

		frappe.db.delete("App Source Version", {"parent": group.apps[1].source, "version": group.version})

		group.reload()
		group.title = "Renamed Group"
		group.save()  # must not raise despite erpnext being incompatible

	def test_deploy_fails_when_app_incompatible_with_bench_version(self):
		"""An app whose source is no longer compatible with the bench version must
		block deploy."""
		frappe_app = create_test_app("frappe", "Frappe Framework")
		group = create_test_release_group([frappe_app], frappe_version="Version 14")

		frappe.db.delete("App Source Version", {"parent": group.apps[0].source, "version": group.version})

		group.reload()
		with self.assertRaises(frappe.ValidationError):
			group.create_deploy_candidate()

	def test_deploy_ignores_incompatible_source_carried_over_from_bench(self):
		"""A stale source on the deployed bench must not block deploy when the
		group has already moved the app to a compatible source."""
		from press.press.doctype.site.test_site import create_test_bench

		frappe_app = create_test_app("frappe", "Frappe Framework")
		payments_app = create_test_app("payments", "Payments")
		group = create_test_release_group([frappe_app, payments_app], frappe_version="Version 14")
		bench = create_test_bench(group=group)

		bench_app = find(bench.apps, lambda x: x.app == "payments")
		stale_source = frappe.copy_doc(frappe.get_doc("App Source", bench_app.source))
		stale_source.branch = "develop"
		stale_source.versions = []
		stale_source.append("versions", {"version": "Version 13"})
		with patch.object(AppSource, "after_insert", new=Mock()):
			stale_source.insert()
		frappe.db.set_value("Bench App", bench_app.name, "source", stale_source.name)

		group.reload()
		# Only frappe is being updated, so payments carries its source over from the bench
		group.create_deploy_candidate([{"app": "frappe"}])  # must not raise

	def test_create_release_group_fail_with_duplicate_titles(self):
		app = create_test_app("frappe", "Frappe Framework")
		source = app.add_source(
			frappe_version="Version 12",
			repository_url="https://github.com/frappe/frappe",
			branch="version-12",
			team=self.team,
		)
		new_release_group(
			"Test Group",
			"Version 12",
			[{"app": source.app, "source": source.name}],
			team=self.team,
		)
		self.assertRaises(
			frappe.ValidationError,
			new_release_group,
			"Test Group",
			"Version 12",
			[{"app": source.app, "source": source.name}],
			team=self.team,
		)

	def test_branch_change_already_on_branch(self):
		app = create_test_app()
		rg = create_test_release_group([app])
		with self.assertRaises(frappe.ValidationError):
			rg.change_app_branch("frappe", "master")

	@mock_frappe_branch_major_version
	@patch.object(AppSource, "sync_versions", new=Mock())
	def test_branch_change_app_source_exists(self):
		app = create_test_app()
		rg = create_test_release_group([app])

		current_app_source = frappe.get_doc("App Source", rg.apps[0].source)
		app_source = create_test_app_source(
			current_app_source.versions[0].version,
			app,
			current_app_source.repository_url,
			"develop",
		)

		rg.change_app_branch(app.name, "develop")
		rg.reload()

		# Source must be set to the available `app_source` for `app`
		self.assertEqual(rg.apps[0].source, app_source.name)

	@mock_frappe_branch_major_version
	@patch.object(AppSource, "sync_versions", new=Mock())
	def test_branch_change_app_source_does_not_exist(self):
		app = create_test_app()
		rg = create_test_release_group([app])
		previous_app_source = frappe.get_doc("App Source", rg.apps[0].source)

		rg.change_app_branch(app.name, "develop")
		rg.reload()

		new_app_source = frappe.get_doc("App Source", rg.apps[0].source)
		self.assertEqual(new_app_source.branch, "develop")
		self.assertEqual(new_app_source.versions[0].version, previous_app_source.versions[0].version)
		self.assertEqual(new_app_source.repository_url, previous_app_source.repository_url)
		self.assertEqual(new_app_source.app, app.name)

	@mock_frappe_branch_major_version
	@patch.object(AppSource, "sync_versions", new=Mock())
	def test_branch_change_new_app_source_covers_only_release_group_version(self):
		app = create_test_app()
		rg = create_test_release_group([app])
		previous_app_source = frappe.get_doc("App Source", rg.apps[0].source)
		# Another version shares the same repository and branch, so it is listed on the same source
		create_test_app_source(
			"Version 15",
			app,
			previous_app_source.repository_url,
			previous_app_source.branch,
		)

		rg.change_app_branch(app.name, "develop")
		rg.reload()

		new_app_source = frappe.get_doc("App Source", rg.apps[0].source)
		self.assertEqual([row.version for row in new_app_source.versions], ["Version 14"])

		# Version 15 must still be on the previous source, not moved to the new branch
		previous_app_source.reload()
		self.assertIn("Version 15", [row.version for row in previous_app_source.versions])

	@patch.object(AppSource, "sync_versions", autospec=True)
	def test_branch_change_syncs_versions_for_non_public_source(self, mock_sync_versions):
		app = create_test_app("erpnext", "ERPNext")
		rg = create_test_release_group([create_test_app(), app])

		current_app_source = frappe.get_doc("App Source", rg.apps[1].source)
		app_source = create_test_app_source(
			current_app_source.versions[0].version,
			app,
			current_app_source.repository_url,
			"develop",
		)

		rg.change_app_branch(app.name, "develop")

		self.assertEqual(mock_sync_versions.call_count, 1)
		self.assertEqual(mock_sync_versions.call_args.args[0].name, app_source.name)

	@patch.object(AppSource, "sync_versions", autospec=True)
	def test_branch_change_does_not_sync_versions_for_public_source(self, mock_sync_versions):
		app = create_test_app("erpnext", "ERPNext")
		rg = create_test_release_group([create_test_app(), app])

		current_app_source = frappe.get_doc("App Source", rg.apps[1].source)
		public_app_source = create_test_app_source(
			current_app_source.versions[0].version,
			app,
			current_app_source.repository_url,
			"develop",
		)
		public_app_source.public = 1
		public_app_source.save()

		rg.change_app_branch(app.name, "develop")

		mock_sync_versions.assert_not_called()

	def test_new_release_group_loaded_with_correct_dependencies(self):
		app = create_test_app("frappe", "Frappe Framework")
		frappe_version = frappe.get_doc("Frappe Version", "Version 14")
		group = frappe.get_doc(
			{
				"doctype": "Release Group",
				"title": "Test Group",
				"version": "Version 14",
				"apps": [{"app": app.name, "source": create_test_app_source("Version 14", app).name}],
				"team": self.team,
			}
		).insert()

		self.assertEqual(
			find(group.dependencies, lambda d: d.dependency == "PYTHON_VERSION").version,
			find(frappe_version.dependencies, lambda x: x.dependency == "PYTHON_VERSION").version,
		)

	def test_cant_set_min_greater_than_max_workers(self):
		rg = create_test_release_group([create_test_app()])
		rg.max_gunicorn_workers = 1
		rg.min_gunicorn_workers = 2
		self.assertRaises(frappe.ValidationError, rg.save)
		rg.max_background_workers = 1
		rg.min_background_workers = 2
		self.assertRaises(frappe.ValidationError, rg.save)
		rg.reload()
		try:
			rg.max_gunicorn_workers = 2
			rg.min_gunicorn_workers = 1
			rg.max_background_workers = 2
			rg.min_background_workers = 1
			rg.save()
			rg.max_gunicorn_workers = 0  # default
			rg.min_gunicorn_workers = 2
			rg.max_background_workers = 0  # default
			rg.min_background_workers = 2
			rg.save()
		except frappe.ValidationError:
			self.fail("Should not raise validation error")

	def test_update_available_shows_for_first_deploy(self):
		rg = create_test_release_group([create_test_app()])
		self.assertEqual(deploy_information(rg.name).get("update_available"), True)

	def test_fetch_environment_variables(self):
		rg = create_test_release_group([create_test_app()])
		environment_variables = [
			{"key": "test_key", "value": "test_value", "internal": False},
			{"key": "test_key_2", "value": "test_value", "internal": False},
			{"key": "secret_key", "value": "test_value", "internal": True},
		]
		for env in environment_variables:
			rg.append("environment_variables", env)
		rg.save()
		rg.reload()
		fetched_environment_variable_list = get_list(
			"Release Group Variable",
			fields=["name", "key", "value"],
			filters={"parenttype": "Release Group", "parent": rg.name},
		)
		self.assertEqual(len(fetched_environment_variable_list), 2)
		internal_environment_variables_keys = [env["key"] for env in environment_variables if env["internal"]]
		non_internal_environment_variables_keys = [
			env["key"] for env in environment_variables if not env["internal"]
		]
		for env in fetched_environment_variable_list:
			self.assertNotIn(env.key, internal_environment_variables_keys)
			self.assertIn(env.key, non_internal_environment_variables_keys)

	def test_update_environment_variable_rejects_a_newline_in_the_value(self):
		rg = create_test_release_group([create_test_app()])
		with self.assertRaisesRegex(frappe.ValidationError, "must not contain newlines"):
			rg.update_environment_variable({"MY_VAR": "foo\nRUN touch /tmp/pwned"})
		rg.reload()
		self.assertEqual(rg.environment_variables, [])

	def test_release_group_save_rejects_a_newline_in_the_key(self):
		rg = create_test_release_group([create_test_app()])
		rg.append("environment_variables", {"key": "MY_VAR\nRUN id", "value": "foo"})
		with self.assertRaisesRegex(frappe.ValidationError, "must not contain newlines"):
			rg.save()

	def test_add_environment_variable(self):
		rg = create_test_release_group([create_test_app()])
		rg.update_environment_variable({"test_key": "test_value"})
		rg.reload()
		self.assertEqual(len(rg.environment_variables), 1)
		self.assertEqual(rg.environment_variables[0].key, "test_key")
		self.assertEqual(rg.environment_variables[0].value, "test_value")

	def test_update_environment_variable(self):
		rg = create_test_release_group([create_test_app()])
		rg.append("environment_variables", {"key": "test_key", "value": "test_value", "internal": 0})
		rg.save()
		rg.reload()
		self.assertEqual(len(rg.environment_variables), 1)
		rg.update_environment_variable({"test_key": "new_test_value"})
		rg.reload()
		self.assertEqual(len(rg.environment_variables), 1)
		self.assertEqual(rg.environment_variables[0].value, "new_test_value")

	def test_update_internal_environment_variable(self):
		rg = create_test_release_group([create_test_app()])
		rg.append("environment_variables", {"key": "test_key", "value": "test_value", "internal": 1})
		rg.save()
		rg.reload()
		self.assertEqual(len(rg.environment_variables), 1)

		def update_internal_environment_variable():
			rg.update_environment_variable({"test_key": "new_test_value"})

		self.assertRaisesRegex(
			frappe.ValidationError,
			"Environment variable test_key is internal and cannot be updated",
			update_internal_environment_variable,
		)

	def test_delete_internal_environment_variable(self):
		rg = create_test_release_group([create_test_app()])
		rg.append("environment_variables", {"key": "test_key", "value": "test_value", "internal": 1})
		rg.save()
		rg.reload()
		self.assertEqual(len(rg.environment_variables), 1)
		rg.delete_environment_variable("test_key")
		rg.reload()
		self.assertEqual(len(rg.environment_variables), 1)

	def test_delete_environment_variable(self):
		rg = create_test_release_group([create_test_app()])
		rg.append("environment_variables", {"key": "test_key", "value": "test_value", "internal": 0})
		rg.save()
		rg.reload()
		self.assertEqual(len(rg.environment_variables), 1)
		rg.delete_environment_variable("test_key")
		rg.reload()
		self.assertEqual(len(rg.environment_variables), 0)

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_creating_private_bench_should_not_pick_servers_used_in_restricted_site_plans(
		self,
	):
		from press.api.bench import new
		from press.press.doctype.cluster.test_cluster import create_test_cluster
		from press.press.doctype.proxy_server.test_proxy_server import (
			create_test_proxy_server,
		)
		from press.press.doctype.root_domain.test_root_domain import create_test_root_domain
		from press.press.doctype.server.test_server import create_test_server
		from press.press.doctype.site.test_site import create_test_bench
		from press.press.doctype.site_plan.test_site_plan import create_test_plan

		cluster = create_test_cluster("Default", public=True)
		root_domain = create_test_root_domain("local.fc.frappe.dev")
		frappe.db.set_single_value("Press Settings", "domain", root_domain.name)

		frappe_app = create_test_app(name="frappe")
		new_frappe_app_source = create_test_app_source(version="Version 15", app=frappe_app)

		n1_server = create_test_proxy_server(cluster=cluster.name, domain=root_domain.name)
		f1_server = create_test_server(cluster=cluster.name, proxy_server=n1_server.name)
		f1_server.use_for_new_benches = True
		f1_server.save()
		f1_server.reload()

		n2_server = create_test_proxy_server(cluster=cluster.name, domain=root_domain.name)
		f2_server = create_test_server(cluster=cluster.name, proxy_server=n2_server.name)
		f2_server.use_for_new_benches = True
		f2_server.save()
		f2_server.reload()

		rg = create_test_release_group([frappe_app], servers=[f2_server.name])
		create_test_bench(group=rg)

		create_test_plan("Site", allowed_apps=[], release_groups=[rg.name])

		"""
		Try to create new bench, it should always pick the server which haven't used in any restricted release group
		"""
		group_name = new(
			{
				"title": "Test Bench 55",
				"apps": [{"name": frappe_app.name, "source": new_frappe_app_source.name}],
				"version": "Version 15",
				"cluster": "Default",
				"saas_app": None,
				"server": None,
			}
		)
		new_group = frappe.get_doc("Release Group", group_name)
		self.assertEqual(new_group.servers[0].server, f1_server.name)

	def test_validate_dependant_apps(self):
		release_group: ReleaseGroup = frappe.get_doc(
			{
				"doctype": "Release Group",
				"version": "Nightly",
				"enabled": True,
				"title": f"Test ReleaseGroup {frappe.mock('name')}",
				"team": self.team,
				"public": True,
			}
		)
		frappe_app = create_test_app()
		hrms_app = create_test_app(name="hrms", title="test-hrms")

		hrms_app_source = create_test_app_source(
			"Nightly", hrms_app, "https://github.com/frappe/hrms", "master", team=self.team
		)
		frappe_app_source = create_test_app_source(
			"Nightly", frappe_app, "https://github.com/frappe/frappe", "master", team=self.team
		)

		for app, app_source in [(frappe_app, frappe_app_source), (hrms_app, hrms_app_source)]:
			release_group.append("apps", {"app": app.name, "source": app_source.name})

		release_group.check_dependent_apps = True

		with self.assertRaises(frappe.exceptions.ValidationError):
			release_group.insert()

		# Insert dependant app and check if it works
		erpnext = create_test_app("erpnext", "ERPNext")
		erpnext_app_source = create_test_app_source(
			"Nightly", erpnext, "https://github.com/frappe/erpnext", "master", self.team
		)

		release_group.append("apps", {"app": erpnext.name, "source": erpnext_app_source.name})
		release_group.insert()

	@patch.object(frappe, "enqueue_doc", new=Mock())
	def test_multiple_platform_server_addition(self):
		def create_build_and_succeed(release_group: ReleaseGroup):
			deploy_candidate = release_group.create_deploy_candidate()
			response = deploy_candidate.build()
			deploy_candidate_name = response["message"]
			frappe.db.set_value("Deploy Candidate Build", deploy_candidate_name, "status", "Success")

		from press.press.doctype.cluster.test_cluster import create_test_cluster
		from press.press.doctype.proxy_server.test_proxy_server import (
			create_test_proxy_server,
		)
		from press.press.doctype.root_domain.test_root_domain import create_test_root_domain
		from press.press.doctype.server.test_server import create_test_server

		cluster = create_test_cluster("Default", public=True)
		root_domain = create_test_root_domain("local.fc.frappe.dev")
		n1_server = create_test_proxy_server(cluster=cluster.name, domain=root_domain.name)

		f1_server = create_test_server(cluster=cluster.name, proxy_server=n1_server.name, use_for_build=True)
		f2_server = create_test_server(
			cluster=cluster.name, proxy_server=n1_server.name, platform="arm64", use_for_build=True
		)

		f1_server.save()
		f2_server.save()

		rg = create_test_release_group([create_test_app()], servers=[f1_server.name])
		frappe.db.savepoint("release_group_setup")

		with self.assertRaises(frappe.ValidationError):
			# No previous builds present
			rg.add_server(f2_server.name, True)

		frappe.db.rollback(
			save_point="release_group_setup"
		)  # to simulate different request/transaction after error
		rg.reload()

		create_build_and_succeed(rg)

		# This server addition created a deploy candidate build
		rg.add_server(f2_server.name, True)
		arm_build = frappe.get_value("Deploy Candidate Build", {"group": rg.name, "platform": "arm64"})

		self.assertTrue(arm_build)

		# Assert added deploy candidate build has a `deploy on server` field
		self.assertEqual(
			frappe.get_value("Deploy Candidate Build", arm_build, "deploy_on_server"), f2_server.name
		)

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	@patch.object(BaseServer, "calculated_increase_disk_size", Mock())
	def test_insufficient_space(self):
		from press.press.doctype.server.test_server import create_test_server
		from press.press.doctype.site.test_site import create_test_bench

		app = create_test_app()
		server = create_test_server(auto_increase_storage=False)
		test_release_group = create_test_release_group([app], servers=[server.name])
		create_test_bench(group=test_release_group)

		with (
			patch.object(BaseServer, "free_space", mock_free_space(space_required=54000000000)),
			patch.object(Agent, "get", mock_image_size(5.21)),
		):  # Image size is 5.2gb:  # mocking 50 gib of storage enough space!
			test_release_group.check_app_server_storage()

		with (
			self.assertRaises(frappe.ValidationError),
			patch.object(BaseServer, "free_space", mock_free_space(space_required=5400000000)),
			patch.object(Agent, "get", mock_image_size(6)),
		):  # Image size is 6gb:  # mocking 5 gib of storage enough space!
			test_release_group.check_app_server_storage()

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_storage_check_needs_room_for_the_image_and_the_copied_sites_folder(self):
		from press.press.doctype.server.test_server import create_test_server
		from press.press.doctype.site.test_site import create_test_bench

		server = create_test_server(auto_increase_storage=False)
		test_release_group = create_test_release_group([create_test_app()], servers=[server.name])
		create_test_bench(group=test_release_group)

		with (
			self.assertRaisesRegex(frappe.ValidationError, "Not enough space on server"),
			patch.object(BaseServer, "free_space", mock_free_space(space_required=6 * 1024**3)),
			patch.object(Agent, "get", mock_image_size(5)),
		):  # 6 GiB free fits a 5 GiB image, but not 1.25x of it for the sites copy
			test_release_group.check_app_server_storage()

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	@patch.object(BaseServer, "calculated_increase_disk_size", Mock())
	@patch.object(Agent, "get", mock_image_size(60))
	@patch.object(BaseServer, "free_space", mock_free_space(space_required=5400000000))
	def test_insufficient_space_on_auto_add_storage_servers(self):
		from press.press.doctype.server.test_server import create_test_server
		from press.press.doctype.site.test_site import create_test_bench

		# In case of public and servers with auto increase storage
		# We should avoid throwing space errors instead just increment it for them

		app = create_test_app()
		server = create_test_server(auto_increase_storage=1)
		test_release_group = create_test_release_group([app], servers=[server.name])
		create_test_bench(group=test_release_group)

		test_release_group.check_app_server_storage()

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	# The second bench of a group makes the storage precheck ask the agent for the size of
	# the last deployed image. Nothing is really deployed here, so skip the precheck rather
	# than fake a size for it.
	@patch.object(ReleaseGroup, "check_app_server_storage", new=Mock())
	def test_counts_of_a_group_on_two_servers_are_scoped_to_the_filtered_server(self):
		"""A group runs on two servers. Each server card must count only its own benches and sites."""
		from press.press.doctype.server.test_server import create_test_server
		from press.press.doctype.site.test_site import create_test_bench, create_test_site

		app = create_test_app()
		user = frappe.get_value("Team", self.team, "user")
		first_server = create_test_server(team=self.team).name
		second_server = create_test_server(team=self.team).name
		group = create_test_release_group([app], user=user, servers=[first_server, second_server])

		create_test_site(bench=create_test_bench(group=group, server=first_server).name, team=self.team)
		for _ in range(2):
			create_test_site(bench=create_test_bench(group=group, server=second_server).name, team=self.team)

		frappe.set_user(user)
		before_request()

		def counts_on(server):
			[fetched] = get_list("Release Group", fields=["name"], filters={"server": server})
			return fetched.active_benches, fetched.site_count

		self.assertEqual(counts_on(first_server), (1, 1))
		self.assertEqual(counts_on(second_server), (2, 2))

	def test_list_shows_public_groups_of_the_team_only_to_system_users(self):
		user = frappe.get_value("Team", self.team, "user")
		private = create_test_release_group([create_test_app()], user=user).name
		public = create_test_release_group([create_test_app()], user=user, public=True).name

		def listed_groups(user_type):
			frappe.db.set_value("User", user, "user_type", user_type)
			frappe.set_user(user)
			before_request()
			return {group.name for group in get_list("Release Group", fields=["name"])}

		self.assertEqual(listed_groups("Website User"), {private})
		self.assertEqual(listed_groups("System User"), {private, public})

	def _create_group_in_two_regions(self):
		from press.press.doctype.cluster.test_cluster import create_test_cluster
		from press.press.doctype.server.test_server import create_test_server

		second_cluster = create_test_cluster("Jeddah", public=True).name
		first_server = create_test_server(cluster="Default").name
		second_server = create_test_server(cluster=second_cluster).name
		group = create_test_release_group([create_test_app()], servers=[first_server, second_server])
		return group, second_cluster, second_server

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_remove_region_unlinks_its_servers_and_archives_its_benches(self):
		from press.press.doctype.site.test_site import create_test_bench

		group, region, server = self._create_group_in_two_regions()
		bench = create_test_bench(group=group, server=server)
		frappe.db.set_value("Agent Job", {"bench": bench.name}, "status", "Success")

		group.remove_region(region)
		group.reload()

		self.assertNotIn(server, [row.server for row in group.servers])
		self.assertNotIn(region, group.get_clusters())
		self.assertEqual(frappe.db.get_value("Bench", bench.name, "status"), "Pending")
		self.assertTrue(frappe.db.exists("Agent Job", {"bench": bench.name, "job_type": "Archive Bench"}))

	def test_remove_region_rejects_the_only_region_of_the_group(self):
		from press.press.doctype.server.test_server import create_test_server

		server = create_test_server(cluster="Default").name
		group = create_test_release_group([create_test_app()], servers=[server])

		with self.assertRaisesRegex(frappe.ValidationError, "You cannot remove the only region"):
			group.remove_region("Default")
		self.assertEqual([row.server for row in group.servers], [server])

	def test_remove_region_rejects_a_region_that_still_has_sites(self):
		from press.press.doctype.site.test_site import create_test_bench, create_test_site

		group, region, server = self._create_group_in_two_regions()
		create_test_site(bench=create_test_bench(group=group, server=server).name)

		with self.assertRaisesRegex(frappe.ValidationError, "Move or archive the sites in region"):
			group.remove_region(region)
		self.assertIn(region, group.get_clusters())

	def test_remove_region_rejects_a_region_with_a_deploy_in_progress(self):
		from press.press.doctype.site.test_site import create_test_bench

		group, region, server = self._create_group_in_two_regions()
		bench = create_test_bench(group=group, server=server)
		frappe.db.set_value("Bench", bench.name, "status", "Installing")

		with self.assertRaisesRegex(frappe.ValidationError, "A deploy is in progress in region"):
			group.remove_region(region)
		self.assertIn(region, group.get_clusters())

	def test_remove_region_rejects_a_region_outside_the_group(self):
		group, _, _ = self._create_group_in_two_regions()

		with self.assertRaisesRegex(frappe.ValidationError, "is not part of this bench group"):
			group.remove_region("Mumbai")
