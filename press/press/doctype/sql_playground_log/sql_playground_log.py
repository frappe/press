# Copyright (c) 2024, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.query_builder import Interval
from frappe.query_builder.functions import Now
from frappe.utils import cstr

from press import utils as press_utils
from press.access.actions import SiteActions
from press.access.decorators import check_action
from press.access.support_access import is_insider
from press.overrides import get_permission_query_conditions_for_doctype


class SQLPlaygroundLog(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		committed: DF.Check
		query: DF.SmallText | None
		site: DF.Link | None
		source: DF.Literal["Dashboard", "Troubleshoot"]
		team: DF.Link | None
	# end: auto-generated types

	DOCTYPE = "SQL Playground Log"
	dashboard_fields = (
		"site",
		"query",
		"committed",
		"source",
	)

	@staticmethod
	def clear_old_logs(days: int = 365):
		"""The query text can hold personal data from the customer's site."""
		logs = frappe.qb.DocType("SQL Playground Log")
		frappe.db.delete(logs, filters=logs.creation < Now() - Interval(days=days))

	def get_doc(self, doc: dict) -> dict:
		"""A log holds the text of its query, so reading one needs the consent of the team too."""
		if self.site:
			check_action("Site", self.site, SiteActions.DevTools)
		return doc

	def get_list_query(query, filters: dict | None = None, **list_args):
		"""The history holds the text of each query, so it needs the consent of the site's team."""
		filters = filters or {}
		if site := cstr(filters.get("site")):
			check_action("Site", site, SiteActions.DevTools)
		elif filters.get("skip_team_filter_for_system_user_and_support_agent") or not is_insider(
			press_utils.get_current_team()
		):
			# Staff may list the logs of other teams, so they must name the site they have consent for
			frappe.throw(_("Select a site to see its SQL Playground history"), frappe.ValidationError)
		return query


get_permission_query_conditions = get_permission_query_conditions_for_doctype("SQL Playground Log")
