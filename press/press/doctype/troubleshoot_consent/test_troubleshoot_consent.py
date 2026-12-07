# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.team.test_team import create_test_team

TEST_NOTICE = "Your questions and the data Troubleshoot reads go to an AI model."


def configure_consent(notice: str = TEST_NOTICE, version: int = 1):
	"""Set the consent notice in Troubleshoot Settings, without the save that raises its version."""
	frappe.db.set_single_value(
		"Troubleshoot Settings", {"consent_notice": notice, "consent_version": version}
	)
	frappe.clear_document_cache("Troubleshoot Settings", "Troubleshoot Settings")


def give_consent(user: str, team: str, version: int = 1):
	"""Record that the user agreed to this version of the notice in the team."""
	return frappe.get_doc(
		{
			"doctype": "Troubleshoot Consent",
			"user": user,
			"team": team,
			"version": version,
			"notice": TEST_NOTICE,
		}
	).insert(ignore_permissions=True)


class TestTroubleshootConsent(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_a_consent_cannot_be_changed_once_given(self):
		team = create_test_team()
		consent = give_consent(team.user, team.name)
		consent.version = 2

		with self.assertRaisesRegex(frappe.ValidationError, "can't be changed once it's given"):
			consent.save()

	def test_a_user_agrees_once_per_team_and_version(self):
		team = create_test_team()
		give_consent(team.user, team.name)

		with self.assertRaises(frappe.UniqueValidationError):
			give_consent(team.user, team.name)
		give_consent(team.user, team.name, version=2)
