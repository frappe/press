from collections.abc import Callable
from functools import wraps

import frappe
from frappe import _

from press.exceptions import ResourceDeletionBlocked


def ensure_resource_deletion_allowed(resource: str) -> None:
	"""Stop a deletion that a person or an API call asked for, and say why."""
	if not is_resource_deletion_blocked():
		return

	frappe.throw(
		_(
			"{0} cannot be deleted right now. Frappe Cloud has paused the deletion of servers, snapshots and backups for a short time. Please try again later, or contact support at support.frappe.io if you need help."
		).format(resource),
		exc=ResourceDeletionBlocked,
		title=_("Deletion is paused"),
	)


def skip_if_resource_deletion_blocked(cleanup: Callable) -> Callable:
	"""Skip a scheduled cleanup. The next run after the block ends deletes what it left."""

	@wraps(cleanup)
	def wrapper(*args, **kwargs):
		if is_resource_deletion_blocked():
			return None
		return cleanup(*args, **kwargs)

	return wrapper


def is_resource_deletion_blocked() -> bool:
	return bool(frappe.db.get_single_value("Press Settings", "block_resource_deletion"))
