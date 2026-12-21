# Copyright (c) 2020, Frappe and Contributors
# See license.txt

from __future__ import annotations

import typing

import frappe
from frappe.tests.utils import FrappeTestCase

if typing.TYPE_CHECKING:
	from press.press.doctype.app_release.app_release import AppRelease
	from press.press.doctype.app_source.app_source import AppSource


def create_test_app_release(app_source: AppSource, hash: str | None = None) -> "AppRelease":
	"""Create test app release given App source."""
	hash = hash or frappe.mock("sha1")
	app_release = frappe.get_doc(
		{
			"doctype": "App Release",
			"app": app_source.app,
			"source": app_source.name,
			"hash": hash,
			"message": "Test Msg",
			"author": "Test Author",
			"deployable": True,
			"status": "Approved",
		}
	).insert(ignore_if_duplicate=True)
	app_release.reload()
	return app_release


def new_release(source: AppSource) -> AppRelease:
	# new_doc marks the release as new, as insert does before it checks the permission
	return frappe.new_doc(  # type: ignore[return-value]
		"App Release", app=source.app, source=source.name, hash=frappe.mock("sha1")
	)


class TestAppRelease(FrappeTestCase):
	def setUp(self):
		from press.press.doctype.app.test_app import create_test_app
		from press.press.doctype.app_source.test_app_source import create_test_app_source
		from press.press.doctype.team.test_team import create_test_press_admin_team

		self.team = create_test_press_admin_team()
		other_team = create_test_press_admin_team()
		app = create_test_app()
		self.own_source = create_test_app_source("Version 15", app, team=self.team.name)
		self.other_source = create_test_app_source("Version 15", app, branch="develop", team=other_team.name)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_team_can_create_a_release_of_its_own_source(self):
		frappe.set_user(self.team.user)

		self.assertTrue(new_release(self.own_source).has_permission("create"))

	def test_team_inserts_a_release_of_its_own_source_without_setting_the_team(self):
		frappe.set_user(self.team.user)

		release = new_release(self.own_source).insert()

		self.assertEqual(release.team, self.team.name)

	def test_team_cannot_create_a_release_of_a_private_source_of_another_team(self):
		frappe.set_user(self.team.user)

		self.assertFalse(new_release(self.other_source).has_permission("create"))

	def test_team_cannot_claim_a_private_source_of_another_team_with_its_own_team(self):
		frappe.set_user(self.team.user)
		release = new_release(self.other_source)
		release.team = self.team.name

		self.assertFalse(release.has_permission("create"))

	def test_team_cannot_mark_a_release_of_a_private_source_public(self):
		frappe.set_user(self.team.user)
		release = new_release(self.other_source)
		release.public = 1

		self.assertFalse(release.has_permission("create"))

	def test_team_can_create_a_release_of_a_public_source(self):
		self.other_source.db_set("public", 1)
		frappe.set_user(self.team.user)

		self.assertTrue(new_release(self.other_source).has_permission("create"))
