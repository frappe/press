# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.troubleshoot_consent.troubleshoot_consent import releases_since_last_agreed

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


def add_release(version: int, summary: str):
	"""A line in Troubleshoot Settings about what this version of the notice added."""
	frappe.get_doc(
		{
			"doctype": "Troubleshoot Consent Release",
			"parent": "Troubleshoot Settings",
			"parenttype": "Troubleshoot Settings",
			"parentfield": "consent_releases",
			"name": frappe.generate_hash(length=10),
			"version": version,
			"summary": summary,
		}
	).db_insert()
	frappe.clear_document_cache("Troubleshoot Settings", "Troubleshoot Settings")


class TestConsentReleases(FrappeTestCase):
	def setUp(self):
		# test_troubleshoot imports this module, so importing it at the top would be circular
		from press.api.tests.test_troubleshoot import sign_in

		self.team = create_test_team()
		sign_in(self.team.user, self.team.name)
		frappe.db.delete("Troubleshoot Consent Release", {"parent": "Troubleshoot Settings"})
		add_release(2, "Searches the Frappe forum")
		add_release(3, "Reads your past support tickets")
		add_release(4, "Not released yet")

	def tearDown(self):
		frappe.set_user("Administrator")
		if hasattr(frappe.local, "request"):
			del frappe.local.request
		frappe.db.rollback()
		frappe.clear_document_cache("Troubleshoot Settings", "Troubleshoot Settings")

	def test_a_returning_user_sees_every_release_since_their_last_agreement_newest_first(self):
		give_consent(self.team.user, self.team.name, version=1)

		self.assertEqual(
			releases_since_last_agreed(3), ["Reads your past support tickets", "Searches the Frappe forum"]
		)

	def test_a_user_who_never_agreed_sees_no_releases(self):
		self.assertEqual(releases_since_last_agreed(3), [])

	def test_a_user_on_the_current_version_sees_no_releases(self):
		give_consent(self.team.user, self.team.name, version=3)

		self.assertEqual(releases_since_last_agreed(3), [])
