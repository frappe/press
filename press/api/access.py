import frappe
import frappe.utils
from frappe.utils import caching, typing_validations

from press.access import support_access
from press.access.dev_tools import can_use_dev_tools, check_picked_doctype, consent_target, granted_condition
from press.api.client import check_document_access, link_query, search_link

# Each row of the dev tools picker costs a consent check.
MAX_PICKER_ROWS = 50


@frappe.whitelist(methods=["GET"])
def dev_tools_lock(doctype: str, docname: str) -> dict:
	"""Whether the session needs consent to use the dev tools on a document, and where to request it."""
	check_picked_doctype(doctype)
	if not support_access.has_support_access(doctype, docname):
		check_document_access(doctype, docname)
	target_doctype, target_name = consent_target(doctype, docname)
	return {
		"locked": not can_use_dev_tools(doctype, docname),
		"doctype": target_doctype,
		"docname": target_name,
	}


@frappe.whitelist(methods=["GET", "POST"])
def search_dev_tools_link(
	doctype: str,
	query: str | None = None,
	filters: dict | None = None,
	order_by: str | None = None,
	page_length: int | None = None,
) -> list:
	"""`search_link`, with a lock on the sites and benches that still need consent.

	Staff also get the documents of other teams that an accepted Support Access covers, so they need not switch teams.
	"""
	check_picked_doctype(doctype)
	page_length = min(page_length or 10, MAX_PICKER_ROWS)
	granted = granted_rows(doctype, query, filters, order_by, page_length)
	if len(granted) == page_length:
		return granted
	return granted + team_rows(doctype, query, filters, order_by, page_length - len(granted))


def team_rows(doctype: str, query, filters, order_by, page_length: int) -> list:
	rows = search_link(doctype, query, filters, order_by, page_length)
	# Members of the team need no consent, so only outsiders pay for a check per row.
	insider = support_access.is_insider(frappe.local.team().name)
	for row in rows:
		row.locked = not insider and not can_use_dev_tools(doctype, row.value)
	return rows


def granted_rows(doctype: str, query, filters, order_by, page_length: int) -> list:
	"""The documents of other teams that an accepted Support Access covers, named with their team."""
	if not support_access.can_hold_grants():
		return []
	DocType = frappe.qb.DocType(doctype)
	rows = (
		link_query(doctype, query, filters, order_by, page_length)
		.select(DocType.team)
		.where(granted_condition(doctype))
		.where(DocType.team != frappe.local.team().name)
	).run(as_dict=True)
	teams = {row.team for row in rows}
	titles = dict(frappe.get_all("Team", {"name": ("in", teams)}, ["name", "team_title"], as_list=True))
	for row in rows:
		team = row.pop("team")
		row.label = f"{row.value} ({titles.get(team) or team})"
		row.locked = False
	return rows


@frappe.whitelist()
@caching.redis_cache(ttl=60, user=True)
@typing_validations.validate_argument_types
def status(doctype: str, docname: str):
	if not support_access.has_support_access(doctype, docname):
		frappe.throw("You do not have support access to this document", frappe.PermissionError)  # nosemgrep

	AccessRequest = frappe.qb.DocType("Support Access")
	AccessRequestResource = frappe.qb.DocType("Support Access Resource")

	query = (
		frappe.qb.from_(AccessRequest)
		.inner_join(AccessRequestResource)
		.on(AccessRequest.name == AccessRequestResource.parent)
		.select(AccessRequest.star)
		.where(AccessRequest.status == "Accepted")
		.where(AccessRequestResource.document_type == doctype)
		.where(AccessRequestResource.document_name == docname)
		.where(AccessRequest.access_allowed_till > frappe.utils.now_datetime())
		.orderby(AccessRequest.access_allowed_till, order=frappe.qb.desc)
	)

	results = query.run(as_dict=True)

	if len(results) == 0:
		frappe.throw("You do not have support access to this document.", frappe.PermissionError)  # nosemgrep

	until = results[0].access_allowed_till

	def map_permission(permission: str) -> dict:
		label = frappe.get_meta("Support Access").get_field(permission).get("label")
		applicable = list(filter(lambda x: bool(x[permission]), results))
		longest = max(applicable, key=lambda x: x.access_allowed_till) if applicable else None
		return {
			"name": label,
			"allowed": bool(longest),
			"until": longest.access_allowed_till if longest else None,
		}

	def get_permissions() -> list[str]:
		match doctype:
			case "Site":
				return [
					"site_domains",
					"login_as_administrator",
					"site_release_group",
					"bench_ssh",
				]
			case "Release Group":
				return ["bench_ssh"]
			case "Server":
				return ["server_ssh"]
			case _:
				return []

	permissions = [map_permission(permission) for permission in get_permissions()]

	return {
		"until": until,
		"permissions": permissions,
	}
