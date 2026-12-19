"""Masks secret columns in SQL query results, whose rows come back as lists with no keys to redact by."""

from typing import Any

from press.mcp.guardrails.redaction import REDACTED, is_sensitive_key

# Frappe keeps each user's two-factor secret in tabDefaultValue, as <user>_otpsecret
OTP_SECRET = "_otpsecret"  # pragma: allowlist secret
# Its `key` column is a secret link, but EXPLAIN and DESCRIBE also return a `key` column
SHARE_KEYS = "document share key"


def mask_secret_columns(response: Any, statement: str) -> Any:
	"""The Agent's query response, with the cells of secret columns masked."""
	if not isinstance(response, dict) or not isinstance(response.get("data"), list):
		return response
	statement = statement.lower()
	for result in response["data"]:
		output = result.get("output") if isinstance(result, dict) else None
		if isinstance(output, dict) and isinstance(output.get("data"), list):
			columns = [str(column).lower() for column in output.get("columns") or []]
			output["data"] = [mask_row(columns, row, statement) for row in output["data"]]
	return response


def mask_row(columns: list[str], row: list, statement: str) -> list:
	otp_row = is_otp_row(columns, row, statement)
	return [
		REDACTED if value is not None and is_secret(column, statement, otp_row) else value
		for column, value in zip(columns, row, strict=False)
	]


def is_otp_row(columns: list[str], row: list, statement: str) -> bool:
	defkey = dict(zip(columns, row, strict=False)).get("defkey")
	return OTP_SECRET in statement or str(defkey).endswith(OTP_SECRET)


def is_secret(column: str, statement: str, otp_row: bool) -> bool:
	if column == "key":
		return SHARE_KEYS in statement
	return is_sensitive_key(column) or (otp_row and column == "defvalue")
