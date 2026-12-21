# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Mark read-only dashboard functions that the Troubleshoot assistant may call."""

from collections.abc import Callable

whitelisted: list[Callable] = []


def mcp_whitelist():
	"""Serve a read-only dashboard function to the assistant as a tool.

	Put it above every other decorator, so the tool gets the guarded function.
	Works on press.api functions and on doctype methods with @dashboard_whitelist.
	"""

	def wrapper(fn: Callable) -> Callable:
		check_whitelistable(fn)
		whitelisted.append(fn)
		return fn

	return wrapper


def check_whitelistable(fn: Callable):
	if not (is_document_method(fn) or fn.__module__.startswith("press.api.")):
		raise ValueError(
			f"@mcp_whitelist works on press.api functions and doctype methods, not {fn.__qualname__}"
		)
	if not (fn.__doc__ or "").strip():
		raise ValueError(f"{fn.__qualname__} needs a docstring: it is the tool's description for the model")


def is_document_method(fn: Callable) -> bool:
	return "." in fn.__qualname__ and "<locals>" not in fn.__qualname__
