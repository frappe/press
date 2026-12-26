# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import sys
from types import ModuleType
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.marketplace import page_data
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.marketplace_app.test_marketplace_app import create_test_marketplace_app


class TestSearchPage(FrappeTestCase):
	def setUp(self):
		self.create_app("asha_books", "Asha Books", status="Published", average_rating=4.5)
		self.create_app("ravi_stock", "Ravi Stock", status="Published", average_rating=2)
		self.create_app("asha_draft", "Asha Draft", status="Draft", average_rating=5)

	def tearDown(self):
		frappe.db.rollback()

	def create_app(self, name: str, title: str, **values) -> None:
		create_test_app(name, title)
		create_test_marketplace_app(name).db_set({"title": title, **values})

	def search(self, **arguments) -> frappe._dict:
		with patch.dict(frappe.local.form_dict, arguments, clear=True):
			return page_data.get_search_page_data()

	def get_names(self, **arguments) -> set[str]:
		names = {app.name for app in self.search(**arguments).filtered_apps}
		return names & {"asha_books", "ravi_stock", "asha_draft"}

	def test_shows_only_published_apps_that_match(self):
		self.assertEqual(self.get_names(), {"asha_books", "ravi_stock"})
		self.assertEqual(self.get_names(search="asha"), {"asha_books"})
		self.assertEqual(self.get_names(rating="4 stars"), {"asha_books"})
		self.assertEqual(self.get_names(category="No such category"), set())
		self.assertEqual(
			self.get_names(category="All Categories", rating="All Ratings"), {"asha_books", "ravi_stock"}
		)

	def test_input_from_a_visitor_is_safe(self):
		self.assertEqual(self.get_names(rating="abc"), {"asha_books", "ravi_stock"})
		self.assertEqual(self.get_names(search="' OR 1=1 -- "), set())
		self.assertNotIn("<script>", self.search(search="<script>alert(1)</script>").filtered_text)

	def test_shows_only_public_fields(self):
		app = self.search(search="asha").filtered_apps[0]
		self.assertEqual(set(app), {"name", "title", "description", "image", "route"})


class TestAppPage(FrappeTestCase):
	def setUp(self):
		create_test_app("asha_books", "Asha Books")
		self.app = create_test_marketplace_app("asha_books")
		self.app.db_set("after_install_script", "secret text")

	def tearDown(self):
		frappe.db.rollback()

	def get_data(self, name: str = "asha_books") -> frappe._dict:
		with patch.dict(frappe.local.form_dict, {"app_name": name}, clear=True):
			return page_data.get_app_page_data()

	def test_shows_the_app_and_only_its_public_fields(self):
		data = self.get_data()
		self.assertEqual(data.app.title, self.app.title)
		self.assertEqual(data.install_url, "/dashboard/install-app/asha_books")
		self.assertNotIn("secret text", frappe.as_json(data))

	def test_a_review_does_not_show_the_email_of_the_reviewer(self):
		review = frappe._dict(
			name="r1", title="Good", review="Works", rating=4, reviewer="ravi@example.com", user_name="Ravi"
		)
		review.creation = frappe.utils.now_datetime()
		with patch.object(type(self.app), "get_user_reviews", return_value=[review]):
			data = self.get_data()
		self.assertEqual(len(data.user_reviews[0]["stars"]["full"]), 4)
		self.assertEqual(data.page_data["ratings_summary"]["avg_rating"], 4)
		self.assertNotIn("ravi@example.com", frappe.as_json(data))

	def test_an_app_without_a_source_still_has_a_page(self):
		frappe.db.delete("Marketplace App Version", {"parent": "asha_books"})
		frappe.clear_document_cache("Marketplace App", "asha_books")
		self.assertFalse(self.get_data().github_url)

	def test_an_unknown_app_is_not_found(self):
		self.assertRaises(frappe.DoesNotExistError, self.get_data, "no_such_app")

	def test_long_numbers_are_short(self):
		self.assertEqual([page_data.shorten_number(n) for n in (999, 8000, 12345)], ["999", "8k", "12.3k"])


class TestBuilderPage(FrappeTestCase):
	"""The test site does not have Builder, so a small class takes its place."""

	def setUp(self):
		class BuilderPage:
			def __init__(self, route: str):
				self.route = route

			def get_page_data(self, route_variables=None):
				return "own script"

		names = [
			"builder",
			"builder.builder",
			"builder.builder.doctype",
			"builder.builder.doctype.builder_page",
		]
		modules = {name: ModuleType(name) for name in [*names, f"{names[-1]}.builder_page"]}
		modules[f"{names[-1]}.builder_page"].BuilderPage = BuilderPage
		patcher = patch.dict(sys.modules, modules)
		patcher.start()
		self.addCleanup(patcher.stop)
		self.addCleanup(sys.modules.pop, "press.marketplace.builder_page", None)

	def test_press_answers_only_for_its_own_pages(self):
		from press.marketplace.builder_page import PressBuilderPage

		with patch.dict(page_data.PAGE_DATA, {"marketplace/search": lambda: "press"}):
			self.assertEqual(PressBuilderPage("marketplace/search").get_page_data(), "press")
			self.assertEqual(PressBuilderPage("home").get_page_data(), "own script")
