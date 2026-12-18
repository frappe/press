# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import inspect
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.api.bench import cached_processes, get_processes
from press.api.site import current_plan, protected
from press.api.tests.test_troubleshoot import enable_troubleshoot
from press.mcp import check_troubleshoot_enabled
from press.mcp.dashboard import (
	SKIP_TEAM_FILTER,
	get_document,
	list_doctypes,
	list_documents,
	readable_doctypes,
)
from press.mcp.doctypes import DESCRIPTIONS
from press.mcp.whitelist import mcp_whitelist, whitelisted
from press.mcp.whitelisted_tools import api_tool, call_document_method, document_method_tool
from press.overrides import before_request
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.press_role.test_press_role import (
	create_permission_role,
	create_test_site_record,
	create_user,
)
from press.press.doctype.release_group.test_release_group import create_test_release_group
from press.press.doctype.site.site import Site
from press.press.doctype.site_plan.test_site_plan import create_test_plan
from press.press.doctype.team.team import Team
from press.press.doctype.team.test_team import create_test_press_admin_team
from press.utils import get_current_team


@protected("Site")
def read_site(name: str) -> str:
	return name


class TestDashboardTools(FrappeTestCase):
	def setUp(self):
		super().setUp()
		# Owners with only Press User; create_test_team gives every role, which reads past team checks
		self.team = create_test_press_admin_team()
		self.granted = self.create_site(self.team, "granted")
		self.other = self.create_site(self.team, "other")
		self.elsewhere = self.create_site(create_test_press_admin_team(), "elsewhere")

	def tearDown(self):
		frappe.flags.in_team_context = False
		if hasattr(frappe.local, "request"):
			del frappe.local.request
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def create_site(self, team, label: str) -> str:
		name = f"{label}-{frappe.generate_hash(length=6)}.example.com"
		create_test_site_record(name, name.split(".")[0], team.name)
		return name

	def sign_in(self, user: str):
		"""Sign in with the team picked in the dashboard, the way a request does."""
		frappe.set_user(user)
		frappe.local.request = frappe._dict(method="POST", headers={"X-Press-Team": self.team.name})
		before_request()

	def sign_in_as_staff_in_team_context(self):
		"""Staff working in the picked team's context, the way the MCP handler sets it."""
		self.sign_in("Administrator")
		# A request's session has the user type, and get_current_team takes the header only from staff
		frappe.session.data.user_type = "System User"
		frappe.local._current_team = None
		frappe.flags.in_team_context = True

	def add_restricted_member(self) -> str:
		member = create_user(f"{frappe.generate_hash(length=8)}@example.com").name
		self.team.append("team_members", {"user": member})
		self.team.save()
		role = create_permission_role(self.team.name)
		role.add_user(member)
		role.add_resource([{"document_type": "Site", "document_name": self.granted}])
		return member

	def site_names(self, **kwargs) -> set[str]:
		return {row["name"] for row in list_documents("Site", **kwargs)}

	def test_list_documents_returns_only_the_sites_a_press_role_grants(self):
		self.sign_in(self.add_restricted_member())
		self.assertEqual(self.site_names(), {self.granted})

	def test_list_documents_returns_the_teams_sites_and_none_of_another_teams(self):
		self.sign_in(self.team.user)
		names = self.site_names()
		self.assertTrue({self.granted, self.other} <= names)
		self.assertNotIn(self.elsewhere, names)

	def test_list_documents_ignores_the_filter_that_lets_staff_read_across_teams(self):
		self.sign_in("Administrator")
		names = self.site_names(filters={SKIP_TEAM_FILTER: 1})
		self.assertNotIn(self.elsewhere, names)

	def test_get_document_rejects_a_site_the_press_role_does_not_grant(self):
		self.sign_in(self.add_restricted_member())
		with self.assertRaisesRegex(frappe.PermissionError, "permission to access this Site"):
			get_document("Site", self.other)

	def test_get_document_names_the_site_when_it_belongs_to_another_team(self):
		self.sign_in(self.team.user)
		with self.assertRaisesRegex(
			frappe.PermissionError, f"You don't have access to Site {self.elsewhere}"
		):
			get_document("Site", self.elsewhere)

	def test_payment_method_is_not_available_to_the_assistant_even_for_its_team(self):
		self.sign_in(self.team.user)
		with self.assertRaisesRegex(
			frappe.PermissionError, "Stripe Payment Method is not available to the assistant"
		):
			list_documents("Stripe Payment Method")

	def test_list_doctypes_leaves_out_payment_details_and_credentials(self):
		doctypes = list_doctypes()
		self.assertIn("Site", doctypes)
		for hidden in ("Stripe Payment Method", "Razorpay Mandate", "User SSH Key", "Site Database User"):
			self.assertNotIn(hidden, doctypes)

	def test_every_readable_doctype_is_described_and_no_other(self):
		self.assertEqual(set(DESCRIPTIONS), set(readable_doctypes()))
		self.assertIn("steps", list_doctypes()["Agent Job"])

	def test_troubleshoot_is_refused_while_the_team_flag_is_off(self):
		frappe.db.set_value("Team", self.team.name, "troubleshoot_enabled", 0)
		self.sign_in(self.team.user)
		with self.assertRaisesRegex(frappe.PermissionError, "Troubleshoot is not enabled for this team"):
			check_troubleshoot_enabled()

	def test_troubleshoot_is_allowed_for_a_flagged_team_with_a_paid_site(self):
		enable_troubleshoot(self.team.name)
		self.sign_in(self.team.user)
		check_troubleshoot_enabled()

	def test_troubleshoot_is_refused_for_a_flagged_team_without_a_paid_site_or_server(self):
		frappe.db.set_value("Team", self.team.name, "troubleshoot_enabled", 1)
		self.sign_in(self.team.user)
		with self.assertRaisesRegex(frappe.PermissionError, "for teams with a paid site or server"):
			check_troubleshoot_enabled()

	def test_a_trial_plan_does_not_count_as_a_paid_site(self):
		enable_troubleshoot(self.team.name, plan=create_test_plan("Site", is_trial_plan=True).name)
		self.sign_in(self.team.user)
		with self.assertRaisesRegex(frappe.PermissionError, "for teams with a paid site or server"):
			check_troubleshoot_enabled()

	def test_mcp_whitelist_rejects_a_function_outside_press_api(self):
		def helper():
			"""Reads something."""

		with self.assertRaisesRegex(ValueError, "works on press.api functions and doctype methods"):
			mcp_whitelist()(helper)

	def test_mcp_whitelist_needs_a_docstring_to_describe_the_tool(self):
		def undocumented():
			pass

		undocumented.__module__ = "press.api.site"
		with self.assertRaisesRegex(ValueError, "needs a docstring"):
			mcp_whitelist()(undocumented)

	def test_bench_processes_are_a_tool_named_after_the_api(self):
		self.assertIn(get_processes, whitelisted)
		self.assertEqual(api_tool(get_processes).__name__, "bench_get_processes")

	def test_site_plan_usage_is_a_tool_named_after_the_api(self):
		self.assertIn(current_plan, whitelisted)
		self.assertEqual(api_tool(current_plan).__name__, "site_current_plan")

	def test_site_plan_usage_gives_the_plan_without_the_fields_the_dashboard_hides(self):
		group = create_test_release_group([create_test_app()]).name
		plan = create_test_plan("Site", release_groups=[group]).name
		frappe.db.set_value("Site", self.granted, "plan", plan)

		with patch("press.api.analytics.get_current_cpu_usage", return_value=0):
			shown = current_plan(self.granted)["current_plan"]

		self.assertEqual((shown["name"], shown["price_usd"]), (plan, 10.0))
		self.assertNotIn("release_groups", shown)
		self.assertNotIn("roles", shown)

	def test_bench_processes_for_the_assistant_run_supervisorctl_once_in_30_seconds(self):
		bench = Mock(supervisorctl_status=Mock(return_value=[{"name": "web", "status": "Running"}]))
		cached_processes.clear_cache()
		with patch("press.api.bench.frappe.get_doc", return_value=bench):
			cached_processes("bench-1")
			self.assertEqual(cached_processes("bench-1"), [{"name": "web", "status": "Running"}])
		bench.supervisorctl_status.assert_called_once()
		cached_processes.clear_cache()

	def test_document_method_tool_takes_the_document_name_and_the_method_arguments(self):
		tool = document_method_tool(Site.set_redirect)

		self.assertEqual(tool.__name__, "site_set_redirect")
		self.assertEqual(list(inspect.signature(tool).parameters), ["name", "domain"])
		self.assertEqual(tool.__doc__, Site.set_redirect.__doc__)

	def test_document_method_refuses_a_method_the_dashboard_cannot_call(self):
		self.sign_in(self.team.user)
		with self.assertRaisesRegex(frappe.PermissionError, "Not permitted"):
			call_document_method("Site", self.granted, "validate", {})

	def test_document_method_refuses_a_site_of_another_team(self):
		self.sign_in(self.team.user)
		with self.assertRaisesRegex(frappe.PermissionError, "Not permitted"):
			call_document_method("Site", self.elsewhere, "set_redirect", {"domain": self.elsewhere})

	@patch.object(Site, "get_doc", new=Mock(return_value={}))
	def test_staff_in_team_context_read_a_site_of_the_picked_team(self):
		# The bare test site has no bench group for get_doc to describe
		self.sign_in_as_staff_in_team_context()
		self.assertEqual(get_document("Site", self.granted)["name"], self.granted)

	def test_staff_in_team_context_cannot_read_a_site_of_another_team(self):
		self.sign_in_as_staff_in_team_context()
		with self.assertRaisesRegex(
			frappe.PermissionError, f"You don't have access to Site {self.elsewhere}"
		):
			get_document("Site", self.elsewhere)

	def test_staff_in_team_context_cannot_run_a_method_on_a_site_of_another_team(self):
		self.sign_in_as_staff_in_team_context()
		with self.assertRaisesRegex(frappe.PermissionError, "Not permitted"):
			call_document_method("Site", self.elsewhere, "set_redirect", {"domain": self.elsewhere})

	def work_in_team_as_background_job(self) -> Team:
		"""A member of this team who owns another one, in a job that works in this team, as run() sets it."""
		own_team = create_test_press_admin_team()
		self.team.append("team_members", {"user": own_team.user})
		self.team.save()
		frappe.set_user(own_team.user)
		frappe.local._current_team = frappe.get_doc("Team", self.team.name)
		return own_team

	def test_protected_lets_a_member_read_a_site_of_the_team_the_job_works_in(self):
		self.work_in_team_as_background_job()
		self.assertEqual(read_site(name=self.granted), self.granted)

	def test_press_roles_limit_a_member_in_a_job_that_works_in_the_team(self):
		frappe.set_user(self.add_restricted_member())
		frappe.local._current_team = frappe.get_doc("Team", self.team.name)
		self.assertEqual(get_current_team(), self.team.name)
		self.assertEqual(self.site_names(), {self.granted})

	def test_protected_refuses_the_members_own_team_while_the_job_works_in_another(self):
		own_site = self.create_site(self.work_in_team_as_background_job(), "own")
		with self.assertRaisesRegex(frappe.PermissionError, "Not Permitted"):
			read_site(name=own_site)
