"""The data of the marketplace pages that Builder draws."""

from __future__ import annotations

from typing import TYPE_CHECKING

import frappe
from frappe.utils import cint, cstr, escape_html, fmt_money, pretty_date

if TYPE_CHECKING:
	from press.press.doctype.marketplace_app.marketplace_app import MarketplaceApp

# The app page has an install button for these.
INSTALLABLE_APPS = {
	"frappe",
	"erpnext",
	"payments",
	"hrms",
	"india_compliance",
	"education",
	"wiki",
	"chat",
	"erpnext_telegram_integration",
	"twilio_integration",
	"lms",
	"ecommerce_integrations",
	"email_delivery_service",
	"helpdesk",
	"webshop",
	"insights",
	"raven",
	"non_profit",
	"print_designer",
	"builder",
	"lending",
	"gameplan",
	"crm",
	"erpnext_shipping",
	"drive",
	"healthcare",
}
# The page is public, so it gets only the fields that it shows.
APP_FIELDS = [
	"title",
	"status",
	"image",
	"description",
	"long_description",
	"screenshots",
	"website",
	"support",
	"documentation",
	"privacy_policy",
	"terms_of_service",
]


def get_search_page_data() -> frappe._dict:
	search = cstr(frappe.form_dict.search)
	category = cstr(frappe.form_dict.category)
	apps = get_published_apps(search, category, cstr(frappe.form_dict.rating))

	text = f"{len(apps)} apps"
	if search:
		text += f" for {search}"
	if category:
		text += f" in {category}"

	return frappe._dict(
		site_count=get_site_count(),
		page_data={
			"categories": frappe.get_all("Marketplace App Category", pluck="name", order_by="name asc")
		},
		filtered_apps=apps,
		filtered_text=escape_html(text),
	)


def get_site_count() -> str:
	return fmt_money(frappe.db.count("Site", {"status": "Active", "is_standby": 0}), 0)


def get_published_apps(search: str, category: str, rating: str) -> list[frappe._dict]:
	App = frappe.qb.DocType("Marketplace App")
	query = (
		frappe.qb.from_(App)
		.select(App.name, App.title, App.description, App.image, App.route)
		.where(App.status == "Published")
		.orderby(App.creation)
	)

	if search:
		text = f"%{search}%"
		query = query.where(
			App.title.like(text) | App.description.like(text) | App.long_description.like(text)
		)

	if category and category != "All Categories":
		Category = frappe.qb.DocType("Marketplace App Categories")
		query = query.join(Category).on(Category.parent == App.name).where(Category.category == category)

	# The page sends "4 stars" or "All Ratings". Any other text has no number, so it does not filter.
	if stars := cint(rating[:1]):
		query = query.where(App.average_rating >= stars)

	apps = query.run(as_dict=True)
	for app in apps:
		app.route = f"/{app.route}"
	return apps


def get_app_page_data() -> frappe._dict:
	app: MarketplaceApp = frappe.get_cached_doc("Marketplace App", cstr(frappe.form_dict.app_name))
	reviews = app.get_user_reviews()
	ratings = app.get_user_ratings_summary(reviews)

	return frappe._dict(
		title=f"{app.title} | Frappe Cloud Marketplace",
		site_count=get_site_count(),
		app=frappe._dict({field: app.get(field) for field in APP_FIELDS}),
		app_installs=shorten_number(frappe.db.count("Site App", {"app": app.app})),
		categories=[
			{"category": name} for name in [app.subscription_type, *(c.category for c in app.categories)]
		],
		versions=", ".join(sorted((source.version for source in app.sources), reverse=True)),
		github_url=app.sources and frappe.db.get_value("App Source", app.sources[0].source, "repository_url"),
		publisher_profile=get_publisher(app.team),
		more_apps=get_more_apps(app),
		user_reviews=[get_review(app.name, review) for review in reviews],
		ratings_summary=ratings,
		show_install_app=app.app in INSTALLABLE_APPS,
		install_url=f"/dashboard/install-app/{app.name}",
		install_guide="/docs/installing-an-app",
		is_logged_in=frappe.session.user != "Guest",
		# The scripts of the page read these.
		page_data={"ratings_summary": ratings, "app_name": app.name},
	)


def shorten_number(number: int) -> str:
	return str(number) if number < 1000 else f"{round(number / 1000, 1):g}k"


def get_publisher(team: str) -> frappe._dict | None:
	profile = frappe.db.get_value(
		"Marketplace Publisher Profile", {"team": team}, ["display_name", "contact_email"], as_dict=True
	)
	return profile or frappe.db.get_value(
		"User",
		frappe.db.get_value("Team", team, "user"),
		["full_name as display_name", "email as contact_email"],
		as_dict=True,
	)


def get_more_apps(app: MarketplaceApp) -> list[frappe._dict]:
	apps = frappe.get_all(
		"Marketplace App",
		{"team": app.team, "status": "Published", "name": ("!=", app.name)},
		["title", "image", "description", "route"],
		limit=6,
	)
	for other in apps:
		other.route = f"/{other.route}"
	return apps


def get_review(app: str, review: frappe._dict) -> dict:
	return {
		"title": review.title,
		"review": review.review,
		"user_name": review.user_name,
		"creation": pretty_date(review.creation),
		"developer_reply_route": f"/dashboard/developer-reply/{app}/{review.name}",
		"stars": {"full": ["full"] * review.rating, "empty": ["empty"] * (5 - review.rating)},
	}


def get_internal_docs_page_data() -> frappe._dict:
	products = frappe.get_all(
		"Wiki Space",
		{"custom_show_in_homepage": 1},
		["custom_product_name", "route", "custom_product_image", "custom_tag_line"],
		order_by="custom_listing_order",
	)
	for product in products:
		product.product_name = product.custom_product_name or product.route.title()
		product.product_image = f"https://cloud.frappe.io{product.custom_product_image}"
		product.route = f"/{product.route.removeprefix('/')}"

	return frappe._dict(products=products, no_cache=False)


PAGE_DATA = {
	"marketplace/search": get_search_page_data,
	"marketplace/apps/<app_name>": get_app_page_data,
	"internal": get_internal_docs_page_data,
}
