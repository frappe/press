import functools

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cstr

from .support_access import can_perform, needs_grant


def action_guard(action: str):
	"""
	Decorator to guard actions based on team permissions and access rules. This
	decorator should only be used with instance methods of classes that inherit
	from frappe.Document. It validates permissions before allowing the
	decorated method to execute.
	"""

	def decorator(fn):
		@functools.wraps(fn)
		def wrapper(instance: Document, *args, **kwargs):
			team = getattr(instance, "team", None)
			ensure_can_perform(instance.doctype, str(instance.name), team, action)
			return fn(instance, *args, **kwargs)

		return wrapper

	return decorator


def ensure_can_perform(doctype: str, docname: str, team: str | None, action: str) -> None:
	"""Refuse `action` on `docname` when the access rules do not allow it."""
	if not can_perform(doctype, docname, team, action):
		refuse_action(doctype, action)


def can_act(doctype: str, name: str, action: str) -> bool:
	team = cstr(frappe.db.get_value(doctype, name, "team"))
	return can_perform(doctype, name, team, action)


def check_action(doctype: str, name: str, action: str):
	"""The rule of `action_guard`, for whitelisted functions that take a document name."""
	if not can_act(doctype, name, action):
		refuse_action(doctype, action)


def refuse_action(doctype: str, action: str):
	"""Ask for Support Access, when an accepted one can allow the action."""
	rule = getattr(action, "value", action)  # Python 3.12 formats an enum member as its name
	if not needs_grant(doctype, rule):
		frappe.throw(_("You do not have permission to perform this action"), frappe.PermissionError)
	message = _("You do not have permission to perform this action. Request Support Access from the team.")
	frappe.throw(message, frappe.PermissionError)
