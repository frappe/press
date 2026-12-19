# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

from unittest.mock import Mock, patch

import frappe
from frappe.model.base_document import get_controller
from frappe.tests.utils import FrappeTestCase

from press.access import ownership
from press.api.client import (
	ALLOWED_DOCTYPES,
	check_document_access,
	check_document_write_access,
	get,
	get_list,
	insert,
	run_doc_method,
	set_value,
	values_being_set,
	writable_values,
)
from press.marketplace.doctype.marketplace_app_plan.test_marketplace_app_plan import (
	create_test_marketplace_app_plan,
)
from press.marketplace.doctype.marketplace_app_subscription.test_marketplace_app_subscription import (
	create_test_marketplace_app_subscription,
)
from press.overrides import before_request
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.agent_job.test_agent_job import create_test_agent_job
from press.press.doctype.ansible_play.test_ansible_play import create_test_ansible_play
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.cluster.test_cluster import create_test_cluster
from press.press.doctype.marketplace_app.test_marketplace_app import create_test_marketplace_app
from press.press.doctype.release_group.release_group import ReleaseGroup
from press.press.doctype.release_group.test_release_group import create_test_release_group
from press.press.doctype.server.test_server import create_test_server
from press.press.doctype.site.test_site import create_test_bench, create_test_site
from press.press.doctype.site_plan.test_site_plan import create_test_plan
from press.press.doctype.subscription.test_subscription import create_test_subscription
from press.press.doctype.team.test_team import create_test_press_admin_team


def sign_in_as(team):
	"""Put the request-scoped team in place the way `before_request` does."""
	frappe.set_user(team.user)
	before_request()


class TestOwnershipPolicy(FrappeTestCase):
	"""Every doctype the dashboard can reach has to say who owns it."""

	def test_every_allowed_doctype_says_who_owns_it(self):
		undeclared = []
		for doctype in set(ALLOWED_DOCTYPES):
			meta = frappe.get_meta(doctype)
			if meta.istable or meta.has_field("team"):
				continue
			if (
				doctype in ownership.GLOBAL_DOCTYPES
				or doctype in ownership.TEAM_FIELDS
				or doctype in ownership.USER_FIELDS
				or doctype in ownership.LINKED_OWNERS
				or doctype in ownership.ANY_LINKED_OWNERS
				or doctype in ownership.DYNAMICALLY_LINKED_OWNERS
			):
				continue
			undeclared.append(doctype)

		self.assertEqual(
			undeclared,
			[],
			f"Add {undeclared} to press.access.ownership or drop them from ALLOWED_DOCTYPES",
		)

	def test_declared_owner_fields_exist(self):
		for doctype, fieldnames in ownership.TEAM_FIELDS.items():
			meta = frappe.get_meta(doctype)
			for fieldname in fieldnames:
				self.assertTrue(
					fieldname == "name" or meta.has_field(fieldname),
					f"{doctype} has no field {fieldname}",
				)

		for doctype, fieldname in ownership.USER_FIELDS.items():
			self.assertTrue(frappe.get_meta(doctype).has_field(fieldname))

	def test_linked_owners_point_at_doctypes_that_carry_a_team(self):
		links = [(doctype, link) for doctype, link in ownership.LINKED_OWNERS.items()]
		links += [
			(doctype, link) for doctype, options in ownership.ANY_LINKED_OWNERS.items() for link in options
		]
		for doctype, (link_field, linked_doctype) in links:
			self.assertTrue(frappe.get_meta(doctype).has_field(link_field))
			self.assertTrue(
				frappe.get_meta(linked_doctype).has_field("team"),
				f"{linked_doctype} has no team field, so {doctype} cannot be scoped through it",
			)

	def test_global_doctypes_are_reference_data_only(self):
		"""Nothing a team owns may be declared global."""
		for doctype in ownership.GLOBAL_DOCTYPES:
			self.assertFalse(
				frappe.get_meta(doctype).has_field("team"),
				f"{doctype} has a team field, so it is not global reference data",
			)


# Support Access mails the target team on insert and on every status change.
@patch("frappe.sendmail", new=Mock())
class TestDocumentAccess(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		self.other_team = create_test_press_admin_team()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def create_support_access(self, requested_team, target_team):
		"""`target_team` is derived from the resources the request asks for."""
		site = create_test_site(team=target_team.name)
		return frappe.get_doc(
			{
				"doctype": "Support Access",
				"requested_by": requested_team.user,
				"requested_team": requested_team.name,
				"reason": "Debugging",
				"status": "Pending",
				"resources": [{"document_type": "Site", "document_name": site.name}],
			}
		).insert(ignore_permissions=True)

	def test_get_list_hides_support_access_of_other_teams(self):
		mine = self.create_support_access(self.team, self.other_team)
		self.create_support_access(self.other_team, self.other_team)

		sign_in_as(self.team)
		names = [row.name for row in get_list("Support Access", limit=100)]

		self.assertEqual(names, [mine.name])

	def test_get_denies_support_access_of_another_team(self):
		theirs = self.create_support_access(self.other_team, self.other_team)

		sign_in_as(self.team)
		with self.assertRaises(frappe.PermissionError):
			get("Support Access", theirs.name)

	def test_check_document_access_denies_a_document_with_no_owning_team(self):
		theirs = self.create_support_access(self.other_team, self.other_team)

		sign_in_as(self.team)
		with self.assertRaises(frappe.PermissionError):
			check_document_access("Support Access", theirs.name)

	def test_check_document_access_allows_the_owning_team(self):
		mine = self.create_support_access(self.team, self.other_team)

		sign_in_as(self.team)
		check_document_access("Support Access", mine.name)

	def test_reference_data_is_readable_but_not_writable(self):
		plan = frappe.get_all("Site Plan", limit=1, pluck="name")
		if not plan:
			self.skipTest("no Site Plan on this site")

		sign_in_as(self.team)
		check_document_access("Site Plan", plan[0])
		with self.assertRaises(frappe.PermissionError):
			check_document_write_access("Site Plan", plan[0])

	def test_set_value_cannot_change_reference_data(self):
		sign_in_as(self.team)
		with self.assertRaises(frappe.PermissionError):
			set_value("Press Settings", "Press Settings", {"partnership_fee_inr": 1})

	def test_ssh_key_belongs_to_the_user_that_added_it(self):
		key = frappe.get_doc(
			{
				"doctype": "User SSH Key",
				"user": self.other_team.user,
				"ssh_public_key": "ssh-ed25519 AAAA test",
				"is_removed": 1,
			}
		).insert(ignore_permissions=True)

		sign_in_as(self.team)
		self.assertFalse(ownership.has_document_access("User SSH Key", key.name))

		sign_in_as(self.other_team)
		self.assertTrue(ownership.has_document_access("User SSH Key", key.name))

	def test_child_row_is_owned_by_whoever_owns_its_parent(self):
		site = create_test_site(team=self.other_team.name)
		site.append("configuration", {"key": "test_key", "value": "test_value", "type": "String"})
		site.save(ignore_permissions=True)
		row = site.configuration[-1]

		sign_in_as(self.team)
		self.assertFalse(ownership.has_document_access("Site Config", row.name))

		sign_in_as(self.other_team)
		self.assertTrue(ownership.has_document_access("Site Config", row.name))

	def test_child_rows_are_bound_to_the_parent_doctype_the_caller_named(self):
		"""A caller naming a parent doctype it owns must not reach other children.

		The team check runs against whichever parent table `parenttype` picks, so
		the query also has to require that the rows really hang off that doctype.
		"""
		site = create_test_site(team=self.team.name)
		site.append("configuration", {"key": "test_key", "value": "test_value", "type": "String"})
		site.save(ignore_permissions=True)

		sign_in_as(self.team)
		mine = get_list(
			"Site Config",
			fields=["name", "key"],
			filters={"parenttype": "Site", "parent": site.name},
		)
		self.assertIn("test_key", [row.key for row in mine])

		lying = get_list(
			"Lead Followup",
			fields=["name"],
			filters={"parenttype": "Site", "parent": site.name},
		)
		self.assertEqual(lying, [])


@patch("frappe.sendmail", new=Mock())
class TestSitesInArchivedCluster(FrappeTestCase):
	"""A site in an archived region cannot be managed or dropped, so the dashboard omits it."""

	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		self.cluster = create_test_cluster(name="Bahrain")
		frappe.db.set_value("Cluster", self.cluster.name, "status", "Archived")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def create_site_in(self, cluster: str) -> str:
		server = create_test_server(cluster=cluster)
		return create_test_site(server=server.name, team=self.team.name).name

	def listed_sites(self, **kwargs) -> list[str]:
		sign_in_as(self.team)
		return [row.name for row in get_list("Site", limit=100, **kwargs)]

	def test_get_list_omits_a_site_in_an_archived_region(self):
		archived = self.create_site_in(self.cluster.name)
		live = self.create_site_in("Default")

		names = self.listed_sites()

		self.assertNotIn(archived, names)
		self.assertIn(live, names)

	def test_get_list_omits_a_site_in_an_archived_region_under_an_explicit_status_filter(self):
		"""An explicit status takes its own branch of the query, which has to hide the region too."""
		archived = self.create_site_in(self.cluster.name)
		live = self.create_site_in("Default")

		names = self.listed_sites(filters={"status": "Active"})

		self.assertNotIn(archived, names)
		self.assertIn(live, names)

	def test_get_list_lists_the_site_again_once_the_region_is_active(self):
		site = self.create_site_in(self.cluster.name)
		frappe.db.set_value("Cluster", self.cluster.name, "status", "Active")

		self.assertIn(site, self.listed_sites())


@patch("frappe.sendmail", new=Mock())
class TestInfrastructureInArchivedCluster(FrappeTestCase):
	"""Servers, benches and bench groups in an archived region cannot be reached either."""

	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		self.archived = create_test_cluster(name="Bahrain")
		frappe.db.set_value("Cluster", self.archived.name, "status", "Archived")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def server_in(self, cluster: str) -> str:
		return create_test_server(cluster=cluster, team=self.team.name).name

	def bench_in(self, cluster: str) -> str:
		bench = create_test_bench(server=self.server_in(cluster))
		frappe.db.set_value("Bench", bench.name, "team", self.team.name)
		return bench.name

	def listed(self, doctype: str) -> list[str]:
		sign_in_as(self.team)
		return [row.name for row in get_list(doctype, limit=100)]

	def test_get_list_omits_a_server_in_an_archived_region(self):
		archived = self.server_in(self.archived.name)
		live = self.server_in("Default")

		names = self.listed("Server")

		self.assertNotIn(archived, names)
		self.assertIn(live, names)

	def test_get_list_omits_a_bench_in_an_archived_region(self):
		archived = self.bench_in(self.archived.name)
		live = self.bench_in("Default")

		names = self.listed("Bench")

		self.assertNotIn(archived, names)
		self.assertIn(live, names)

	def test_get_list_omits_a_bench_group_whose_only_server_is_in_an_archived_region(self):
		app = create_test_app()
		dead = create_test_release_group(
			[app], user=self.team.user, servers=[self.server_in(self.archived.name)]
		)
		live = create_test_release_group([app], user=self.team.user, servers=[self.server_in("Default")])

		names = self.listed("Release Group")

		self.assertNotIn(dead.name, names)
		self.assertIn(live.name, names)

	def test_get_list_keeps_a_bench_group_that_still_has_a_server_outside_the_archived_region(self):
		"""Half a group in an archived region still works in the other, so it stays listed."""
		app = create_test_app()
		group = create_test_release_group(
			[app],
			user=self.team.user,
			servers=[self.server_in(self.archived.name), self.server_in("Default")],
		)

		self.assertIn(group.name, self.listed("Release Group"))

	def test_get_list_keeps_a_bench_group_that_has_no_servers_yet(self):
		app = create_test_app()
		group = create_test_release_group([app], user=self.team.user)

		self.assertIn(group.name, self.listed("Release Group"))

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	# The second bench of a group makes the storage precheck ask the agent for the size of
	# the last deployed image. Nothing is really deployed here, so skip the precheck.
	@patch.object(ReleaseGroup, "check_app_server_storage", new=Mock())
	def test_counts_of_a_mixed_region_group_leave_out_the_archived_region(self):
		"""The group stays listed, so its counts must name only what the dashboard shows."""
		app = create_test_app()
		archived_server = self.server_in(self.archived.name)
		live_server = self.server_in("Default")
		group = create_test_release_group([app], user=self.team.user, servers=[archived_server, live_server])
		for server in (archived_server, live_server):
			create_test_site(bench=create_test_bench(group=group, server=server).name, team=self.team.name)

		sign_in_as(self.team)
		[listed] = get_list("Release Group", filters={"name": group.name})

		self.assertEqual((listed.active_benches, listed.site_count), (1, 1))


@patch("frappe.sendmail", new=Mock())
class TestJobAndPlayAccess(FrappeTestCase):
	"""Jobs and plays name no team of their own, and used to be readable by anyone.

	A pen test read another team's Agent Job and Ansible Play straight off
	`press.api.client.get`, which handed back the `owner` of each — the email
	address of whoever on that team ran it.
	"""

	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		self.other_team = create_test_press_admin_team()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def create_job_on_bench_of(self, team):
		bench = create_test_bench()
		frappe.db.set_value("Bench", bench.name, "team", team.name)
		job = create_test_agent_job(server=bench.server)
		job.db_set("bench", bench.name)
		return bench, job

	def test_agent_job_belongs_to_whoever_owns_its_bench(self):
		_, job = self.create_job_on_bench_of(self.other_team)

		sign_in_as(self.team)
		self.assertFalse(ownership.has_document_access("Agent Job", job.name))

		sign_in_as(self.other_team)
		self.assertTrue(ownership.has_document_access("Agent Job", job.name))

	def test_get_denies_an_agent_job_belonging_to_another_team(self):
		_, job = self.create_job_on_bench_of(self.other_team)

		sign_in_as(self.team)
		with self.assertRaises(frappe.PermissionError):
			get("Agent Job", job.name)

	def test_get_returns_an_agent_job_on_my_bench_without_a_docperm_read(self):
		_, job = self.create_job_on_bench_of(self.team)

		sign_in_as(self.team)
		self.assertFalse(frappe.has_permission("Agent Job", "read", job.name))
		self.assertEqual(get("Agent Job", job.name).name, job.name)

	def test_get_returns_an_ansible_play_on_my_server_without_a_docperm_read(self):
		server = create_test_server(team=self.team.name)
		play = create_test_ansible_play("Set mysqld variable", "mysqld.yml", "Server", server.name)

		sign_in_as(self.team)
		self.assertEqual(get("Ansible Play", play.name).name, play.name)

	def create_site_job_on_shared_bench(self, site_team):
		bench, job = self.create_job_on_bench_of(self.other_team)
		site = create_test_site(bench=bench.name, team=site_team.name)
		job.db_set("site", site.name)
		return job

	def test_get_returns_the_job_of_my_site_on_a_bench_another_team_owns(self):
		job = self.create_site_job_on_shared_bench(site_team=self.team)

		sign_in_as(self.team)
		self.assertEqual(get("Agent Job", job.name).name, job.name)

	def test_get_denies_the_job_of_another_teams_site_on_a_shared_bench(self):
		third_team = create_test_press_admin_team()
		job = self.create_site_job_on_shared_bench(site_team=third_team)

		sign_in_as(self.team)
		with self.assertRaises(frappe.PermissionError):
			get("Agent Job", job.name)

	def test_ansible_play_belongs_to_whoever_owns_the_server_it_ran_on(self):
		server = create_test_server(team=self.other_team.name)
		play = create_test_ansible_play("Set mysqld variable", "mysqld.yml", "Server", server.name)

		sign_in_as(self.team)
		self.assertFalse(ownership.has_document_access("Ansible Play", play.name))

		sign_in_as(self.other_team)
		self.assertTrue(ownership.has_document_access("Ansible Play", play.name))

	def test_get_denies_an_ansible_play_on_another_teams_server(self):
		server = create_test_server(team=self.other_team.name)
		play = create_test_ansible_play("Set mysqld variable", "mysqld.yml", "Server", server.name)

		sign_in_as(self.team)
		with self.assertRaises(frappe.PermissionError):
			get("Ansible Play", play.name)

	def test_get_list_denies_agent_jobs_filtered_by_another_teams_bench(self):
		"""`bench` alone satisfied the "name something" check but had no owner check."""
		bench, _ = self.create_job_on_bench_of(self.other_team)

		sign_in_as(self.team)
		with self.assertRaises(frappe.PermissionError):
			get_list("Agent Job", fields=["name"], filters={"bench": bench.name})

	def test_get_list_refuses_agent_jobs_when_the_caller_names_nothing(self):
		sign_in_as(self.team)
		with self.assertRaises(frappe.PermissionError):
			get_list("Agent Job", fields=["name"])


class TestEditableFields(FrappeTestCase):
	"""`dashboard_fields` says what may be read. It must not decide what may be written."""

	def test_editable_fields_are_readable_and_real(self):
		for doctype in set(ALLOWED_DOCTYPES):
			controller = get_controller(doctype)
			editable = getattr(controller, "dashboard_editable_fields", ())
			if not editable:
				continue

			meta = frappe.get_meta(doctype)
			readable = getattr(controller, "dashboard_fields", ())
			for field in editable:
				self.assertTrue(meta.has_field(field), f"{doctype} has no field {field}")
				self.assertIn(
					field,
					readable,
					f"{doctype}.{field} is editable but not in dashboard_fields, so it cannot be read back",
				)

	def test_fields_a_doctype_never_offers_up_stay_unwritable(self):
		"""The fields the reported issue named, plus the ones that would give a site away."""
		site_fields = get_controller("Site").dashboard_editable_fields
		for field in ("plan", "team", "bench", "server", "status", "group"):
			self.assertNotIn(field, site_fields)

		self.assertEqual(getattr(get_controller("Subscription"), "dashboard_editable_fields", ()), ())

	def test_values_being_set_reads_every_calling_convention(self):
		self.assertEqual(values_being_set({"plan": "x", "team": "y"}, None), {"plan": "x", "team": "y"})
		self.assertEqual(values_being_set("plan", "x"), {"plan": "x"})
		self.assertEqual(values_being_set('{"plan": "x"}', None), {"plan": "x"})
		# A bare fieldname is not JSON, and frappe treats it as one field set to ""
		self.assertEqual(values_being_set("plan", None), {"plan": ""})

	def test_writable_values_drops_the_fields_a_dashboard_save_carries_along(self):
		values = {
			"owner": "someone@example.com",
			"creation": "2026-08-26 21:51:49.591602",
			"modified": "2026-08-26 21:51:49.591602",
			"modified_by": "someone@example.com",
			"docstatus": 1,
			"idx": 0,
			"tabs_access": {},
			"actions_access": {},
			"enabled": 0,
		}

		self.assertEqual(writable_values(values), {"enabled": 0})


@patch("frappe.sendmail", new=Mock())
class TestSetValue(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_set_value_refuses_to_change_a_site_plan(self):
		site = create_test_site(team=self.team.name)
		plan = frappe.get_all("Site Plan", limit=1, pluck="name")
		if not plan:
			self.skipTest("no Site Plan on this site")

		sign_in_as(self.team)
		with self.assertRaises(frappe.PermissionError):
			set_value("Site", site.name, {"plan": plan[0]})

		self.assertNotEqual(frappe.db.get_value("Site", site.name, "plan"), plan[0])

	def test_set_value_refuses_to_hand_a_site_to_another_team(self):
		site = create_test_site(team=self.team.name)
		other_team = create_test_press_admin_team()

		sign_in_as(self.team)
		with self.assertRaises(frappe.PermissionError):
			set_value("Site", site.name, "team", other_team.name)

		self.assertEqual(frappe.db.get_value("Site", site.name, "team"), self.team.name)

	def test_set_value_allows_a_field_the_doctype_offers_up(self):
		site = create_test_site(team=self.team.name)

		sign_in_as(self.team)
		set_value("Site", site.name, {"skip_auto_updates": 1})

		self.assertEqual(frappe.db.get_value("Site", site.name, "skip_auto_updates"), 1)

	def test_set_value_refuses_a_doctype_that_offers_up_nothing(self):
		site = create_test_site(team=self.team.name)
		plan = create_test_plan("Site")
		subscription = create_test_subscription(site.name, plan.name, self.team.name)

		sign_in_as(self.team)
		with self.assertRaises(frappe.PermissionError):
			set_value("Subscription", subscription.name, {"enabled": 0})

		self.assertEqual(frappe.db.get_value("Subscription", subscription.name, "enabled"), 1)


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
@patch("press.press.doctype.site.site._change_dns_record", new=Mock())
class TestInsertSite(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		self.team.allocate_credit_amount(1000, source="Prepaid Credits", remark="Test")
		self.team.payment_mode = "Prepaid Credits"
		self.team.save()
		self.bench = create_test_bench(user=self.team.user)
		self.domain = frappe.db.get_single_value("Press Settings", "domain")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def site_payload(self, subdomain: str, **extra) -> dict:
		"""What the bench list's Add Site dialog sends."""
		return {
			"doctype": "Site",
			"subdomain": subdomain,
			"apps": [{"app": "frappe"}],
			"cluster": self.bench.cluster,
			"group": self.bench.group,
			"domain": self.domain,
			**extra,
		}

	def test_insert_refuses_a_site_without_a_plan_so_it_cannot_go_unbilled(self):
		sign_in_as(self.team)
		with self.assertRaisesRegex(frappe.ValidationError, "Please select a plan for the site"):
			insert(self.site_payload("no-plan-site"))

		self.assertFalse(frappe.db.exists("Site", {"subdomain": "no-plan-site"}))


class TestSupportAgentTeamFilter(FrappeTestCase):
	"""The dashboard shows a support agent a page it must also fill with data.

	A support agent reads another team's agent job, but `get_list` pins every
	doctype with a `team` field to the agent's own team. The error banner above
	the job page stayed empty until the agent impersonated the customer.
	"""

	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		self.other_team = create_test_press_admin_team()
		self.notification = self.create_notification_for(self.other_team)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def create_notification_for(self, team):
		return frappe.get_doc(
			{
				"doctype": "Press Notification",
				"team": team.name,
				"type": "Agent Job Failure",
				"document_type": "Agent Job",
				"document_name": create_test_agent_job().name,
				"class": "Error",
				"is_actionable": True,
				"title": "Server out of memory error",
			}
		).insert(ignore_permissions=True)

	def make_support_agent(self, team):
		frappe.get_doc("User", team.user).add_roles("Press Employee")

	def banner_filters(self, skip_team_filter):
		return {
			"document_type": "Agent Job",
			"document_name": self.notification.document_name,
			"is_actionable": True,
			"class": "Error",
			"skip_team_filter_for_system_user_and_support_agent": skip_team_filter,
		}

	def test_support_agent_reads_the_notification_of_another_team(self):
		self.make_support_agent(self.team)

		sign_in_as(self.team)
		names = [
			row.name
			for row in get_list("Press Notification", fields=["name"], filters=self.banner_filters(True))
		]

		self.assertEqual(names, [self.notification.name])

	def test_support_agent_reads_nothing_without_the_skip_filter(self):
		self.make_support_agent(self.team)

		sign_in_as(self.team)
		names = [
			row.name
			for row in get_list("Press Notification", fields=["name"], filters=self.banner_filters(False))
		]

		self.assertEqual(names, [])

	def test_plain_user_reads_nothing_even_with_the_skip_filter(self):
		sign_in_as(self.team)
		names = [
			row.name
			for row in get_list("Press Notification", fields=["name"], filters=self.banner_filters(True))
		]

		self.assertEqual(names, [])


@patch("frappe.sendmail", new=Mock())
class TestRunDocMethod(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_a_repeat_dashboard_call_reaches_a_method_that_takes_params(self):
		"""frappe-ui re-sends the last request as `args` when `submit()` gets no params (ticket 85114)."""
		site = create_test_site(team=self.team.name)
		first_call = {"dt": "Site", "dn": site.name, "method": "restore_tables", "args": None}
		repeat_call = {"dt": "Site", "dn": site.name, "method": "restore_tables", "args": first_call}

		sign_in_as(self.team)
		frappe.local.request = frappe._dict(method="POST", headers={})
		self.addCleanup(delattr, frappe.local, "request")
		with self.assertRaisesRegex(frappe.ValidationError, "This site has no failed update"):
			run_doc_method(**repeat_call)


class TestSubscriptionList(FrappeTestCase):
	"""Subscriptions are listed only as the subscribers of the team's own Marketplace App."""

	def setUp(self):
		super().setUp()
		self.publisher = create_test_press_admin_team()
		app = create_test_app(frappe.mock("name"), frappe.mock("name")).name
		self.app = create_test_marketplace_app(app, team=self.publisher.name).name
		plan = create_test_marketplace_app_plan(self.app)
		self.subscriber_site = create_test_marketplace_app_subscription(app=self.app, plan=plan.name).site

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def subscribers(self, **filters) -> list[str]:
		return [row.site for row in get_list("Subscription", filters=filters)]

	def test_publisher_lists_the_subscribers_of_their_own_marketplace_app(self):
		sign_in_as(self.publisher)

		sites = self.subscribers(document_type="Marketplace App", document_name=self.app)

		self.assertEqual(sites, [self.subscriber_site])

	def test_another_team_cannot_list_the_subscribers_of_a_marketplace_app(self):
		sign_in_as(create_test_press_admin_team())

		with self.assertRaisesRegex(frappe.PermissionError, "subscribers of your own Marketplace App"):
			self.subscribers(document_type="Marketplace App", document_name=self.app)

	def test_subscriptions_cannot_be_listed_without_naming_a_marketplace_app(self):
		sign_in_as(self.publisher)

		with self.assertRaisesRegex(frappe.PermissionError, "subscribers of your own Marketplace App"):
			self.subscribers()

	def test_an_operator_filter_on_the_app_cannot_widen_the_subscriber_list(self):
		sign_in_as(self.publisher)

		with self.assertRaisesRegex(frappe.PermissionError, "subscribers of your own Marketplace App"):
			self.subscribers(document_name=["like", "%"])
