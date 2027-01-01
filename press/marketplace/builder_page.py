import frappe
from builder.builder.doctype.builder_page.builder_page import BuilderPage

from press.marketplace.page_data import PAGE_DATA


class PressBuilderPage(BuilderPage):
	"""Gets the data of some pages from Press. Other pages still use their own data script."""

	@frappe.whitelist()
	def get_page_data(self, route_variables: str | dict | None = None) -> frappe._dict:
		if get_data := PAGE_DATA.get(self.route):
			return get_data()
		return super().get_page_data(route_variables)
