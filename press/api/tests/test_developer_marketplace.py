# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.api.developer.marketplace import change_site_plan
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.site_plan.test_site_plan import create_test_plan
from press.press.doctype.team.test_team import create_test_team


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestDeveloperMarketplaceApi(FrappeTestCase):
	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_change_site_plan_refuses_free_plan_for_secret_key_holder(self):
		team = create_test_team()
		frappe.db.set_value("User", team.user, "user_type", "Website User")
		frappe.clear_cache(doctype="User")
		paid_plan = create_test_plan("Site", price_usd=10, price_inr=820)
		free_plan = create_test_plan("Site", price_usd=0, price_inr=0)
		site = create_test_site(team=team.name, subscription_plan=paid_plan.name, public_server=True)
		frappe.db.set_value(
			"Subscription", {"document_name": site.name}, {"secret_key": "test-secret", "site": site.name}
		)

		with self.assertRaisesRegex(frappe.ValidationError, "You are not allowed to use this plan"):
			change_site_plan("test-secret", free_plan.name)

		self.assertEqual(frappe.db.get_value("Site", site.name, "plan"), paid_plan.name)
