"""Consent for the dev tools: any accepted Support Access of the site, release group or server."""

import frappe
from frappe.utils import cstr, now_datetime

from .actions import ServerActions, SiteActions
from .decorators import can_act, refuse_action
from .server_access import consenting_servers

# Site and Release Group name the action the same.
DEV_TOOLS = SiteActions.DevTools.value

# The documents that the pickers of the dev tools pages list, and the document that holds their consent.
# A bench takes it from its release group, as bench SSH does.
CONSENT_DOCTYPES = {"Site": "Site", "Bench": "Release Group"}


def check_picked_doctype(doctype: str):
	if doctype not in CONSENT_DOCTYPES:
		frappe.throw(f"The dev tools do not open {doctype} documents", frappe.ValidationError)


def consent_target(doctype: str, name: str) -> tuple[str, str]:
	"""The document that holds the consent."""
	if doctype == "Bench":
		return CONSENT_DOCTYPES[doctype], cstr(frappe.db.get_value("Bench", name, "group"))
	return doctype, name


def granted_condition(doctype: str):
	"""Rows of `doctype` that an accepted, unexpired Support Access covers now.

	Incidents and public groups also open the dev tools, but only grants make a picker list a document.
	"""
	Access = frappe.qb.DocType("Support Access")
	Resource = frappe.qb.DocType("Support Access Resource")
	granted = (
		frappe.qb.from_(Access)
		.join(Resource)
		.on(Resource.parent == Access.name)
		.select(Resource.document_name)
		.where(Access.status == "Accepted")
		.where(Access.access_allowed_till > now_datetime())
		.where(Resource.document_type == CONSENT_DOCTYPES[doctype])
	)
	DocType = frappe.qb.DocType(doctype)
	if doctype == "Bench":
		return DocType.group.isin(granted) & (DocType.status != "Archived")
	return DocType.name.isin(granted)


def can_use_dev_tools(doctype: str, name: str) -> bool:
	return can_act(*consent_target(doctype, name), DEV_TOOLS)


def check_dev_tools(doctype: str, name: str):
	target_doctype, target_name = consent_target(doctype, name)
	if not can_act(target_doctype, target_name, DEV_TOOLS):
		refuse_action(target_doctype, DEV_TOOLS)


def check_server_dev_tools(name: str):
	"""Slow queries of a host hold the query text of every site on it, so they need consent on the server.
	A database server takes the consent of its app servers, as server SSH does."""
	doctype = "Database Server" if frappe.db.exists("Database Server", name) else "Server"
	servers = consenting_servers(doctype, name)
	if not any(can_act("Server", server, ServerActions.DevTools) for server in servers):
		refuse_action("Server", ServerActions.DevTools)
