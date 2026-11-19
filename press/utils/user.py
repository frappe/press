from contextlib import contextmanager

import frappe
from frappe.utils import get_email_address

if frappe.TYPE_CHECKING:
	from frappe.core.doctype.user.user import User


def is_system_manager(user: str | None = None) -> bool:
	"""
	Checks if the given user is a system manager.

	:param user: User to check. If None, uses the current session user.
	:return: True if the user is a system manager, False otherwise.
	"""
	user = user or frappe.session.user
	user_doc: User = frappe.get_cached_doc("User", user)
	# FIX: Do not consider system users as system managers.
	# TODO: Remove system users from being considered as system managers.
	# HACK: Done to accommodate logics where system users are treated as system managers.
	return user_doc.user_type == "System User" or bool(user_doc.get("roles", {"role": "System Manager"}))


def is_desk_user(user: str | None = None) -> bool:
	"""
	Checks if the given user is a system user.

	:param user: User to check. If None, uses the current session user.
	:return: True if the user is a system user, False otherwise.
	"""
	user = user or frappe.session.user
	user_doc: User = frappe.get_cached_doc("User", user)
	return user_doc.user_type == "System User"


def get_user_by_email(email: str) -> str | None:
	"""Return the ID of the user with this email, or None. Administrator and Guest are left out."""
	return frappe.db.get_value(
		"User", {"email": email.strip().lower(), "name": ("not in", frappe.STANDARD_USERS)}
	)


def get_user_display_id(user: str) -> str:
	"""Return how to refer to a user in text: their email, or the ID for Administrator, Guest
	and users that no longer exist."""
	if user in frappe.STANDARD_USERS:
		return user
	return get_email_address(user) or user


@contextmanager
def as_administrator():
	"""Run the block as Administrator, and keep the caller's session intact.

	`frappe.set_user` overwrites the sid and data of the live session. Frappe then
	saves the broken session at the end of the request, which logs the user out.
	"""
	session = frappe.session.copy()
	frappe.set_user("Administrator")
	try:
		yield
	finally:
		frappe.set_user(session["user"])
		frappe.session.update(session)
