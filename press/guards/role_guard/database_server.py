import frappe
from frappe.query_builder.terms import QueryBuilder

from press.guards import role_guard

from .document import check as document_check


def check(base_query: QueryBuilder, document_name: str) -> bool:
	servers = frappe.get_all("Server", {"database_server": primary(document_name)}, pluck="name")
	return any(document_check(base_query, "Server", server) for server in servers)


def primary(database_server: str) -> str:
	# App servers point at the primary, so a replica takes the grants of its primary.
	return frappe.db.get_value("Database Server", database_server, "primary") or database_server


def permitted_condition(field):
	"""Limit `field` to the database servers of app servers the Press Roles permit, or None when they permit all."""
	Server = frappe.qb.DocType("Server")
	permitted = role_guard.permitted_condition("Server", Server.name)
	if permitted is None:
		return None
	primaries, replicas = granted_database_servers(Server, permitted)
	return field.isin(primaries) | field.isin(replicas)


def granted_database_servers(Server, permitted):
	"""Subqueries for the primaries of the permitted app servers, and for the replicas of those primaries."""
	DatabaseServer = frappe.qb.DocType("Database Server")
	primaries = frappe.qb.from_(Server).select(Server.database_server).where(permitted)
	replicas = (
		frappe.qb.from_(DatabaseServer)
		.select(DatabaseServer.name)
		.where(DatabaseServer.primary.isin(primaries))
	)
	return primaries, replicas
