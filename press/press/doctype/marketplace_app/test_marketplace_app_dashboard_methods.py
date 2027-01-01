# Copyright (c) 2026, Frappe and Contributors
# See license.txt
"""Marketplace App methods called the way the dashboard calls them, through `run_doc_method`."""

from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.app_release.test_app_release import create_test_app_release
from press.press.doctype.app_source.app_source import AppSource
from press.press.doctype.app_source.test_app_source import create_test_app_source
from press.press.doctype.marketplace_app.test_marketplace_app import create_test_marketplace_app
from press.press.doctype.team.test_team import create_test_press_admin_team
from press.utils.test import call_from_dashboard


@patch.object(AppSource, "create_release", new=Mock())
class TestMarketplaceAppDashboardMethods(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		app = create_test_app(f"mp_{frappe.generate_hash(length=8).lower()}", "Listed App")
		self.source = create_test_app_source("Version 15", app, team=self.team.name)
		self.app = create_test_marketplace_app(
			app.name, team=self.team.name, sources=[{"version": "Version 15", "source": self.source.name}]
		)
		self.release = create_test_app_release(self.source)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def call(self, method: str, args: dict | None = None):
		return call_from_dashboard(self.team, "Marketplace App", self.app.name, method, args)

	def test_yank_marks_the_release_yanked(self):
		self.call("yank_app_release", {"app_release": self.release.name, "hash": self.release.hash})

		self.assertEqual(frappe.db.get_value("App Release", self.release.name, "status"), "Yanked")

	def test_unyank_approves_the_release_again(self):
		self.call("yank_app_release", {"app_release": self.release.name, "hash": self.release.hash})

		self.call("unyank_app_release", {"hash": self.release.hash})

		self.assertEqual(frappe.db.get_value("App Release", self.release.name, "status"), "Approved")
		self.assertFalse(frappe.db.exists("Yanked App Release", {"hash": self.release.hash}))

	def test_update_listing_takes_the_form_as_one_dict(self):
		# `update_listing(*args)` gets the whole form as its first positional argument
		self.call("update_listing", {"title": "New Title", "description": "Short", "website": "https://a.b"})

		self.app.reload()
		self.assertEqual(
			(self.app.title, self.app.description, self.app.website), ("New Title", "Short", "https://a.b")
		)

	def test_only_version_of_a_published_app_is_not_removed(self):
		self.app.db_set("status", "Published")

		with self.assertRaisesRegex(frappe.ValidationError, "Need at least 1 version for a published app"):
			self.call("remove_version", {"version": "Version 15"})

	def test_remove_version_of_a_draft_app(self):
		self.call("remove_version", {"version": "Version 15"})

		self.assertEqual(self.app.reload().sources, [])

	def test_cancel_review_without_a_request(self):
		with self.assertRaisesRegex(frappe.ValidationError, "no review request to cancel"):
			self.call("cancel_approval_request", {"app_release": self.release.name})
