# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Serve the functions marked with @mcp_whitelist as tools, behind the dashboard's checks."""

import functools
import importlib
import inspect
import pkgutil
import typing
from collections.abc import Callable

import frappe
from frappe.model.base_document import get_controller

import press.api
from press.api import client
from press.mcp import READ_ONLY, dashboard_mcp
from press.mcp.dashboard import to_result
from press.mcp.whitelist import is_document_method, whitelisted


def register_whitelisted_tools():
	import_whitelisted_modules()
	for fn in whitelisted:
		dashboard_mcp.tool(annotations=READ_ONLY)(
			document_method_tool(fn) if is_document_method(fn) else api_tool(fn)
		)


def import_whitelisted_modules():
	# A decorator only runs once its module is imported, and a request may not have imported it yet
	for module in pkgutil.walk_packages(press.api.__path__, "press.api."):
		if not any(part.startswith("test") for part in module.name.split(".")):
			importlib.import_module(module.name)
	for doctype in client.ALLOWED_DOCTYPES:
		get_controller(doctype)


def api_tool(fn: Callable) -> Callable:
	"""A tool that calls the press.api function itself, with its @protected and role guards."""

	@functools.wraps(fn)
	def tool(**kwargs):
		return to_result(fn(**kwargs))

	tool.__name__ = f"{fn.__module__.rsplit('.', 1)[-1]}_{fn.__name__}"
	return tool


def document_method_tool(method: Callable) -> Callable:
	"""A tool that takes the document's name and the method's own arguments."""
	doctype = method_doctype(method)
	parameters = list(inspect.signature(method).parameters.values())[1:]
	if any(parameter.name == "name" for parameter in parameters):
		raise ValueError(
			f"{method.__qualname__} has a 'name' argument, which the tool keeps for the document"
		)

	def tool(name: str, **args):
		return to_result(call_document_method(doctype, name, method.__name__, args))

	name = inspect.Parameter("name", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=str)
	tool.__signature__ = inspect.Signature([name, *parameters])  # type: ignore[attr-defined]
	tool.__annotations__ = {"name": str, **type_hints(method)}
	tool.__name__ = f"{frappe.scrub(doctype)}_{method.__name__}"
	tool.__doc__ = method.__doc__
	return tool


def call_document_method(doctype: str, name: str, method: str, args: dict):
	"""Run a document's method the way the dashboard's run_doc_method does."""
	client.check_doc_method_access(doctype, name, method)
	return frappe.get_doc(doctype, name, check_permission=True).run_method(method, **args)


def method_doctype(method: Callable) -> str:
	module = method.__module__.rsplit(".", 1)[-1]
	for doctype in client.ALLOWED_DOCTYPES:
		if frappe.scrub(doctype) == module:
			return doctype
	raise ValueError(f"{method.__qualname__} is on a doctype that the dashboard can't read")


def type_hints(method: Callable) -> dict:
	try:
		hints = typing.get_type_hints(method)
	except (NameError, TypeError):
		# Hints under TYPE_CHECKING don't resolve at runtime; the schema leaves those arguments untyped
		return {}
	hints.pop("return", None)
	hints.pop("self", None)
	return hints


register_whitelisted_tools()
