# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import set_request

from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.team_deletion_request.team_deletion_request import TeamDeletionRequest
from press.saas.api import whitelist_saas_api


@whitelist_saas_api
def protected_saas_method():
	return frappe.session.user


class TestSaasTeamAccess(FrappeTestCase):
	def setUp(self):
		self.team = create_test_team()
		token = frappe.generate_hash(length=24)
		set_request(
			method="POST",
			path="/api/method/press.saas.api.test",
			headers={"x-site": "test", "x-site-token": token},
		)
		self.site = frappe._dict(
			name="test",
			team=self.team.name,
			is_standby=0,
			standby_for_product=None,
			saas_communication_secret=token,
		)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.request = None
		frappe.db.rollback()

	def test_site_token_can_access_an_enabled_team(self):
		with patch("frappe.get_value", side_effect=[self.site, self.team.user]):
			self.assertEqual(protected_saas_method(), self.team.user)

	def test_site_token_can_access_a_team_disabled_for_another_reason(self):
		self.team.db_set("enabled", 0)
		with patch("frappe.get_value", side_effect=[self.site, self.team.user]):
			self.assertEqual(protected_saas_method(), self.team.user)

	def test_site_token_cannot_access_a_team_marked_for_deletion(self):
		with patch("frappe.sendmail"):
			request = self.team.delete(workflow=True)
		assert isinstance(request, TeamDeletionRequest)
		request.db_set("status", "Deletion Verified")
		with (
			patch("frappe.get_value", return_value=self.site),
			self.assertRaisesRegex(frappe.AuthenticationError, "Team is marked for deletion"),
		):
			protected_saas_method()
