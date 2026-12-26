"""The data of the marketplace pages that Builder draws."""

import frappe
from frappe.utils import cint, cstr, escape_html, fmt_money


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
		site_count=fmt_money(frappe.db.count("Site", {"status": "Active", "is_standby": 0}), 0),
		page_data={
			"categories": frappe.get_all("Marketplace App Category", pluck="name", order_by="name asc")
		},
		filtered_apps=apps,
		filtered_text=escape_html(text),
	)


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
	"internal": get_internal_docs_page_data,
}
