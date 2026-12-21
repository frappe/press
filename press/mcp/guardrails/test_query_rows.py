import unittest

from press.mcp.guardrails.query_rows import mask_secret_columns
from press.mcp.guardrails.redaction import REDACTED

TOKEN = "3f9c1a7e0b"  # pragma: allowlist secret


def response(columns: list, *rows: list) -> dict:
	return {"success": True, "data": [{"query": "", "output": {"columns": columns, "data": list(rows)}}]}


def rows_of(result: dict) -> list:
	return result["data"][0]["output"]["data"]


class TestMaskSecretColumns(unittest.TestCase):
	def test_cells_of_token_and_session_columns_are_masked(self):
		result = mask_secret_columns(
			response(["name", "access_token", "sid"], ["oauth-1", TOKEN, TOKEN]),
			"SELECT name, access_token, sid FROM `tabOAuth Bearer Token`",
		)
		self.assertEqual(rows_of(result), [["oauth-1", REDACTED, REDACTED]])

	def test_a_users_two_factor_secret_is_masked_but_other_defaults_stay(self):
		result = mask_secret_columns(
			response(["defkey", "defvalue"], ["jane@example.com_otpsecret", TOKEN], ["company", "Acme"]),
			"SELECT defkey, defvalue FROM tabDefaultValue",
		)
		self.assertEqual(rows_of(result), [["jane@example.com_otpsecret", REDACTED], ["company", "Acme"]])

	def test_a_query_for_two_factor_secrets_has_its_values_masked_without_the_key(self):
		result = mask_secret_columns(
			response(["defvalue"], [TOKEN]),
			"SELECT defvalue FROM tabDefaultValue WHERE defkey LIKE '%_otpsecret'",
		)
		self.assertEqual(rows_of(result), [[REDACTED]])

	def test_share_keys_are_masked_but_the_index_column_of_explain_stays(self):
		shares = mask_secret_columns(response(["key"], [TOKEN]), "SELECT `key` FROM `tabDocument Share Key`")
		explain = mask_secret_columns(response(["key"], ["modified"]), "EXPLAIN SELECT name FROM tabUser")
		self.assertEqual((rows_of(shares), rows_of(explain)), ([[REDACTED]], [["modified"]]))

	def test_a_failed_query_comes_back_unchanged(self):
		failed = {"success": False, "data": "Unknown column 'x'"}
		self.assertEqual(mask_secret_columns(failed, "SELECT x FROM tabUser"), failed)
