"""
Press Roles with `allow_creation_on_servers` let members create sites and
release groups on the dedicated servers in the role resources, and nowhere
else. Each new document joins the role, so the member can open it.
"""

import frappe
from frappe import _
from frappe.model.document import Document

CREATION_KEYS = ("allow_site_creation", "allow_bench_creation")


def check(document: Document, key: str):
	"""Throw unless a role of the current user permits this new document."""
	if permits(document, key):
		return
	message = _("You do not have permission to perform the action.")
	if has_server_permission():
		message = _("You can only create a {0} on the dedicated servers of your role.")
	frappe.throw(message.format(_(document.doctype)), frappe.PermissionError)


def permits(document: Document, key: str) -> bool:
	"""Check whether a role of the current user permits this new document."""
	from press.utils import get_current_team

	roles = user_roles(frappe.session.user, get_current_team())
	if any(role[key] for role in roles):
		return True
	return bool(covering_roles(roles, document_servers(document)))


def only_on_servers() -> bool:
	"""Check whether the current user can create sites and benches only on role servers."""
	from press.guards.role_guard import is_restricted
	from press.utils import get_current_team

	if not is_restricted():
		return False
	roles = user_roles(frappe.session.user, get_current_team())
	if any(role[key] for role in roles for key in CREATION_KEYS):
		return False
	return any(role.allow_creation_on_servers for role in roles)


def has_server_permission() -> bool:
	from press.utils import get_current_team

	return any(role.allow_creation_on_servers for role in user_roles(frappe.session.user, get_current_team()))


def creation_servers() -> list[str]:
	"""Dedicated servers the current user can create sites and benches on."""
	from press.utils import get_current_team

	roles = user_roles(frappe.session.user, get_current_team())
	return sorted(set().union(*(role_servers(role) for role in roles if role.allow_creation_on_servers)))


def grant(document: Document, user: str, team: str):
	"""Add a document to each role of `user` that permits it on its servers."""
	for role in covering_roles(user_roles(user, team), document_servers(document)):
		add_resource(role.name, document.doctype, document.name)


def user_roles(user: str, team: str) -> list[frappe._dict]:
	PressRole = frappe.qb.DocType("Press Role")
	PressRoleUser = frappe.qb.DocType("Press Role User")
	return (
		frappe.qb.from_(PressRole)
		.inner_join(PressRoleUser)
		.on(PressRoleUser.parent == PressRole.name)
		.select(
			PressRole.name,
			PressRole.team,
			PressRole.all_servers,
			PressRole.allow_site_creation,
			PressRole.allow_bench_creation,
			PressRole.allow_creation_on_servers,
		)
		.where(PressRole.team == team)
		.where(PressRoleUser.user == user)
		.distinct()
		.run(as_dict=True)
	)


def covering_roles(roles: list[frappe._dict], servers: list[str]) -> list[frappe._dict]:
	"""Roles that permit creation on every server in `servers`. No server means a public one."""
	if not servers:
		return []
	return [role for role in roles if role.allow_creation_on_servers and set(servers) <= role_servers(role)]


def role_servers(role: frappe._dict) -> set[str]:
	"""Dedicated servers of the role. Public servers never count."""
	Server = frappe.qb.DocType("Server")
	query = (
		frappe.qb.from_(Server).select(Server.name).where(Server.team == role.team).where(Server.public == 0)
	)
	if not role.all_servers:
		PressRoleResource = frappe.qb.DocType("Press Role Resource")
		query = query.inner_join(PressRoleResource).on(
			(PressRoleResource.document_name == Server.name)
			& (PressRoleResource.document_type == "Server")
			& (PressRoleResource.parent == role.name)
			& (PressRoleResource.parenttype == "Press Role")
		)
	return set(query.run(pluck=True))


def document_servers(document: Document) -> list[str]:
	if document.doctype == "Release Group":
		return [row.server for row in document.servers]
	if document.server:
		return [document.server]
	if document.bench:
		return [frappe.db.get_value("Bench", document.bench, "server")]
	return []


def add_resource(role: str, document_type: str, document_name: str):
	role_doc = frappe.get_doc("Press Role", role)
	if role_doc.get("resources", {"document_type": document_type, "document_name": document_name}):
		return
	role_doc.append("resources", {"document_type": document_type, "document_name": document_name})
	# The member is not an admin, so skip the admin-only guard on the role.
	role_doc.flags.ignore_permissions = True
	role_doc.save()
