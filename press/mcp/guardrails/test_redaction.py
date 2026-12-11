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
