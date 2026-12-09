# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Helpdesk's field conditions (`depends_on`, `mandatory_depends_on`) as data the form and Press can check.

The conditions are JavaScript. Running Helpdesk's JavaScript in the dashboard would run another site's
code in the customer's session, so the few shapes Helpdesk uses are parsed instead:
`doc.field == 'value'`, `!=` (also `===`, `!==`), `['a', 'b'].includes(doc.field)`, `&&` between them,
and the literals `true` and `false`. A condition in any other shape is unsupported.
"""

import re

COMPARISON = re.compile(r"^doc\.(\w+)\s*(===|!==|==|!=)\s*(['\"])(.*?)\3$")
MEMBERSHIP = re.compile(r"^\[(.*)\]\s*\.includes\(\s*doc\.(\w+)\s*\)$")
QUOTED = re.compile(r"(['\"])(.*?)\1")


class Unsupported(ValueError):
	pass


def parse(expression: str | None) -> dict | None:
	"""A condition as {"all": [terms]}; None when there is no condition. Raises Unsupported."""
	text = (expression or "").strip().removeprefix("eval:").strip()
	if not text:
		return None
	if text == "true":
		return {"all": []}
	if text == "false":
		return {"all": [], "never": True}
	if "||" in text:
		raise Unsupported(expression)
	return {"all": [term(part.strip()) for part in text.split("&&")]}


def term(text: str) -> dict:
	if match := COMPARISON.match(text):
		field, operator, _, value = match.groups()
		return {"field": field, "is" if operator in ("==", "===") else "is_not": value}
	if match := MEMBERSHIP.match(text):
		return {"field": match.group(2), "in": [value for _, value in QUOTED.findall(match.group(1))]}
	raise Unsupported(text)


def parse_or(expression: str | None, fallback: dict | None) -> dict | None:
	"""The condition, or `fallback` when Helpdesk's is in a shape this module doesn't read."""
	try:
		return parse(expression)
	except Unsupported:
		return fallback


def holds(condition: dict | None, values: dict) -> bool:
	"""Whether a condition holds for the form's values, as Frappe's eval would decide it."""
	if condition is None:
		return True
	if condition.get("never"):
		return False
	return all(term_holds(part, values.get(part["field"]) or "") for part in condition["all"])


def term_holds(part: dict, value) -> bool:
	if "is" in part:
		return value == part["is"]
	if "is_not" in part:
		return value != part["is_not"]
	return value in part["in"]
