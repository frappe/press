import unittest

from press.mcp.guardrails.redaction import REDACTED, redact

# Made up for the test
SECRET = "sk-9fQ2xLp7Vb3Rt8Kd1Zm4Hs6Wc0Ny5Je"  # pragma: allowlist secret
SHA = "a3f1c2e4b5d6978812ab34cd56ef7890a1b2c3d4"  # pragma: allowlist secret


class TestRedactConsoleLines(unittest.TestCase):
	def test_a_value_after_a_quoted_secret_name_is_redacted(self):
		for line in (
			'frappe.db.set_single_value("Press Settings", "troubleshoot_api_key", "abc123")',
			"frappe.db.set_value('Site', 'a.example.com', 'admin_password', 'Hunter2!')",
			'set_value("Database Server", "db1", "mariadb_root_password", "p")',
		):
			with self.subTest(line=line):
				redacted = redact(line)
				self.assertIn(REDACTED, redacted)
				self.assertNotIn("abc123", redacted)
				self.assertNotIn("Hunter2!", redacted)

	def test_a_long_random_quoted_string_is_redacted_inside_text(self):
		self.assertEqual(redact(f'In [3]: key = "{SECRET}"'), f'In [3]: key = "{REDACTED}"')

	def test_ordinary_quoted_names_and_hashes_stay(self):
		line = f'frappe.get_doc("Sales Invoice", "SINV-2026-00012").db_set("remarks", "{SHA}")'
		self.assertEqual(redact(line), line)


class TestRedactTracebacks(unittest.TestCase):
	def test_site_config_printed_as_a_python_dict_is_redacted(self):
		config = (
			"{'db_name': '_a1b2c3', 'db_password': 'Fake1234Abcd5678', "  # pragma: allowlist secret
			"'encryption_key': 'FakeKeyFakeKeyFakeKey12345678=', "  # pragma: allowlist secret
			"'fc_communication_secret': 'fakesecret1234567890', 'db_type': 'mariadb'}"  # pragma: allowlist secret
		)
		redacted = redact(f"ValueError: too many values to unpack\nconf = {config}")
		for value in ("Fake1234Abcd5678", "FakeKeyFakeKeyFakeKey12345678=", "fakesecret1234567890"):
			self.assertNotIn(value, redacted)
		self.assertIn("'db_name': '_a1b2c3'", redacted)
		self.assertIn("'db_type': 'mariadb'", redacted)

	def test_a_password_attached_to_a_mysql_flag_is_redacted(self):
		self.assertNotIn("Fake1234", redact("mariadb -h db -u _db1 -pFake1234 _db1"))

	def test_an_encryption_key_field_is_redacted(self):
		self.assertEqual(redact({"encryption_key": "abc"}), {"encryption_key": REDACTED})
