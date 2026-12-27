# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from contextlib import contextmanager
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.api.security_report import get_site_report, get_team_report
from press.press.doctype.press_role.test_press_role import create_permission_role, create_user
from press.press.doctype.security_breach_type.security_breach_type import create_december_2026_breach_types
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.team.test_team import create_test_press_admin_team


class TestSecurityReport(FrappeTestCase):
	def setUp(self):
		super().setUp()
		create_december_2026_breach_types()
		frappe.db.set_single_value("Press Settings", "show_site_security_reports", 1)
		self.team = create_test_press_admin_team()
		self.site = create_test_site(team=self.team.name).name

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_team_report_lists_only_own_sites_with_the_most_affected_first(self):
		likely = create_test_site(team=self.team.name).name
		affected = create_test_site(team=self.team.name).name
		other = create_test_site().name
		create_incident(likely, confidence="Probable")
		create_incident(affected)
		create_incident(other)

		with self.as_user(self.team.user):
			sites = get_team_report()["sites"]

		self.assertEqual(
			[(row["site"], row["result"]) for row in sites],
			[
				(affected, "Affected"),
				(likely, "Likely affected"),
				(self.site, "Nothing specific found"),
			],
		)

	def test_archived_site_is_listed_only_with_a_record(self):
		archived = create_test_site(team=self.team.name).name
		frappe.db.set_value("Site", {"name": ("in", [self.site, archived])}, "status", "Archived")
		create_incident(archived)

		with self.as_user(self.team.user):
			sites = get_team_report()["sites"]

		self.assertEqual([row["site"] for row in sites], [archived])

	def test_site_report_leaves_out_evidence_notes_and_breach_types_not_shown_in_dashboard(self):
		create_breach_type("Staff only type", "Staff only text.")
		create_incident(
			self.site,
			breaches=[{"breach_type": "Site Config Read"}, {"breach_type": "Staff only type"}],
			evidence="internal evidence",
			notes="internal notes",
		)

		with self.as_user(self.team.user):
			report = get_site_report(self.site)

		self.assertEqual(len(report["breaches"]), 1)
		self.assertIn("read your site config", report["breaches"][0]["explanation"])
		self.assertNotIn("internal", str(report))
		self.assertNotIn("Staff only", str(report))

	def test_site_with_only_hidden_breaches_still_shows_as_affected(self):
		create_breach_type("Staff only type", "Staff only text.")
		create_incident(self.site, breaches=[{"breach_type": "Staff only type"}])

		with self.as_user(self.team.user):
			report = get_site_report(self.site)

		self.assertEqual((report["result"], report["breaches"]), ("Affected", []))

	def test_site_without_a_record_still_gets_every_step(self):
		with self.as_user(self.team.user):
			report = get_site_report(self.site)

		self.assertEqual(report["result"], "Nothing specific found")
		self.assertTrue(report["steps"])
		self.assertFalse(any(step["done"] for step in report["steps"]))

	def test_key_changed_in_the_dashboard_marks_the_step_as_done(self):
		frappe.get_doc(
			{"doctype": "Site Encryption Key Rotation", "site": self.site, "status": "Success"}
		).db_insert()

		with self.as_user(self.team.user):
			report = get_site_report(self.site)

		done = [step["text"] for step in report["steps"] if step["done"]]
		self.assertEqual(len(done), 1)
		self.assertIn("encryption key", done[0])

	def test_customers_see_nothing_while_the_switch_is_off_but_staff_get_a_preview(self):
		frappe.db.set_single_value("Press Settings", "show_site_security_reports", 0)

		with self.as_user(self.team.user):
			self.assert_refused(get_team_report)
			self.assert_refused(get_site_report, self.site)

		self.assertTrue(get_site_report(self.site)["is_preview"])

	def test_other_teams_are_refused(self):
		stranger = create_test_press_admin_team()

		with self.as_user(stranger.user, team=stranger.name):
			self.assert_refused(get_site_report, self.site)
			self.assert_refused(get_site_report, "missing.example.com")

	def test_member_limited_by_a_role_is_refused(self):
		member = create_user(f"{frappe.generate_hash(length=8)}@example.com").name
		self.team.append("team_members", {"user": member})
		self.team.save()
		create_permission_role(self.team.name).add_user(member)

		with self.as_user(member):
			self.assert_refused(get_team_report)

	def assert_refused(self, method, *args):
		with self.assertRaisesRegex(frappe.PermissionError, "Only team admins can see the security report"):
			method(*args)

	@contextmanager
	def as_user(self, user: str, team: str | None = None):
		team = team or self.team.name
		frappe.set_user(user)
		try:
			with (
				patch("press.api.security_report.get_current_team", return_value=team),
				patch("press.guards.role_guard.get_current_team", return_value=team),
			):
				yield
		finally:
			frappe.set_user("Administrator")


def create_incident(site: str, **kwargs):
	return frappe.get_doc({"doctype": "Site Security Incident", "site": site, **kwargs}).insert()


def create_breach_type(name: str, definition: str):
	return frappe.get_doc(
		{"doctype": "Security Breach Type", "breach_type": name, "category": "Data", "definition": definition}
	).insert()
