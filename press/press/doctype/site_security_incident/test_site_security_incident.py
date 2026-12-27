# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.security_breach_type.security_breach_type import create_december_2026_breach_types
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.troubleshoot_conversation.test_usage_limit import subscribe_to_site_plan


def create_incident(site, **kwargs):
	return frappe.get_doc({"doctype": "Site Security Incident", "site": site, **kwargs}).insert()


class TestSiteSecurityIncident(FrappeTestCase):
	def setUp(self):
		create_december_2026_breach_types()

	def tearDown(self):
		frappe.db.rollback()

	def test_team_is_fetched_and_breaches_keep_their_order(self):
		site = create_test_site()
		doc = create_incident(
			site.name,
			breaches=[{"breach_type": "Site Database Scanned"}, {"breach_type": "API Key Created"}],
		)

		self.assertEqual(doc.name, site.name)
		self.assertEqual(doc.team, site.team)
		self.assertEqual(
			[row.breach_type for row in doc.breaches], ["Site Database Scanned", "API Key Created"]
		)
		self.assertTrue(doc.breaches[0].definition)
		self.assertEqual(doc.status, "Uncommunicated")
		self.assertTrue(doc.status_changed_on)
		self.assertFalse(doc.notified_on)

	def test_notified_on_is_set_when_status_leaves_uncommunicated(self):
		doc = create_incident(create_test_site().name)
		doc.status = "Communication Sent"
		doc.save()

		self.assertEqual(str(doc.notified_on), frappe.utils.today())

	def test_status_changed_on_moves_only_with_status(self):
		doc = create_incident(create_test_site().name)
		doc.db_set("status_changed_on", "2026-12-24 10:00:00")
		doc.reload()

		doc.notes = "Customer asked for a call"
		doc.save()
		self.assertEqual(str(doc.status_changed_on), "2026-12-24 10:00:00")

		doc.status = "Awaiting Our Acknowledgement"
		doc.save()
		self.assertGreater(doc.status_changed_on, frappe.utils.get_datetime("2026-12-24 10:00:00"))

	def test_one_record_per_site(self):
		site = create_test_site()
		create_incident(site.name)

		with self.assertRaises(frappe.DuplicateEntryError):
			create_incident(site.name)

	def test_last_seen_before_first_seen_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			create_incident(
				create_test_site().name,
				first_seen="2026-12-23 22:00:00",
				last_seen="2026-12-23 18:00:00",
			)

	def test_email_draft_lists_breaches_in_order(self):
		site = create_test_site()
		doc = create_incident(
			site.name,
			breaches=[
				{"breach_type": "Stored Passwords and Secrets Read", "seen_at": "2026-12-23 19:00:00"},
				{"breach_type": "Site Config Read", "seen_at": "2026-12-23 18:00:00"},
			],
			confidence="Probable",
			sessions_revoked="Completed",
			admin_password_reset="Completed",  # pragma: allowlist secret
			database_users_removed="Pending",
			encryption_key_rotated="Completed",
		)

		draft = doc.get_email_draft()
		message = draft["message"]

		self.assertIn(site.name, draft["subject"])
		self.assertLess(
			message.index("The attacker read passwords and API secrets"),
			message.index("The attacker read your site config"),
		)
		self.assertIn("23 Dec, 19:00", message)
		self.assertIn("and read passwords and API secrets saved in it", message)
		self.assertNotIn("full copy of your site database", message)
		self.assertIn("We cannot confirm every item", message)
		self.assertIn("We logged out all sessions", message)
		self.assertIn("We reset the Administrator password", message)
		self.assertNotIn("We removed all database users", message)
		self.assertNotIn("Change encryption key action", message)
		self.assertIn("Change the login passwords of all users", message)
		self.assertIn('href="https://support.frappe.io"', message)
		self.assertIn('href="mailto:security@frappe.io"', message)
		self.assertIn('<p style="margin: 0 0 16px 0">', message)
		self.assertIn(
			'<p style="margin: 24px 0 8px 0"><strong>Please reply to confirm:</strong></p>', message
		)
		self.assertIn(frappe.db.get_value("Team", site.team, "user"), draft["recipients"])

	def test_partner_site_is_set_at_creation_only(self):
		team = create_test_team()
		frappe.db.set_value("Team", team.name, "erpnext_partner", 1)
		doc = create_incident(create_test_site(team=team.name).name)
		self.assertTrue(doc.is_partner_site)

		frappe.db.set_value("Team", team.name, "erpnext_partner", 0)
		doc.save()
		self.assertTrue(doc.reload().is_partner_site)

	def test_customer_of_partner_is_partner_site(self):
		team = create_test_team()
		frappe.db.set_value("Team", team.name, "partner_email", "partner@example.com")
		self.assertTrue(create_incident(create_test_site(team=team.name).name).is_partner_site)

	def test_monthly_subscription_is_paid_plans_in_team_currency(self):
		team = create_test_team()
		subscribe_to_site_plan(team.name, price_usd=20)
		site = frappe.db.get_value("Site", {"team": team.name})

		doc = create_incident(site)

		self.assertEqual(doc.subscription_currency, team.currency)
		self.assertEqual(doc.monthly_subscription_amount, 750 if team.currency == "INR" else 20)

	def test_other_site_is_not_partner_site(self):
		self.assertFalse(create_incident(create_test_site().name).is_partner_site)

	def test_email_draft_greets_team_owner_and_is_signed_by_sender(self):
		site = create_test_site()
		owner = frappe.db.get_value("Team", site.team, "user")
		frappe.db.set_value("User", owner, {"first_name": "Asha", "last_name": "<b>Rao</b>"})

		message = create_incident(site.name).get_email_draft()["message"]

		self.assertIn("Hi Asha &lt;b&gt;Rao&lt;/b&gt;,", message)
		self.assertIn(frappe.utils.get_fullname(), message)
		self.assertIn(frappe.db.get_value("User", frappe.session.user, "email"), message)

	def test_email_draft_without_breaches_does_not_claim_access(self):
		message = create_incident(create_test_site().name).get_email_draft()["message"]

		self.assertIn("We found no activity aimed at your site", message)
		self.assertNotIn("may have accessed", message)
		self.assertNotIn("What happened", message)

	def test_email_draft_thanks_customer_when_every_step_is_done(self):
		from press.press.doctype.site_security_incident.site_security_incident import CUSTOMER_STEPS

		doc = create_incident(create_test_site().name, **{field: "Completed" for field in CUSTOMER_STEPS})

		message = doc.get_email_draft()["message"]

		self.assertIn("Thank you for completing every step", message)
		self.assertNotIn("What you need to do", message)

	def test_remediation_defaults_to_pending(self):
		from press.press.doctype.site_security_incident.site_security_incident import (
			CUSTOMER_STEPS,
			RESPONSE_ACTIONS,
		)

		doc = create_incident(create_test_site().name)

		self.assertEqual({doc.get(field) for field in [*RESPONSE_ACTIONS, *CUSTOMER_STEPS]}, {"Pending"})

	def test_email_draft_skips_not_required_steps(self):
		doc = create_incident(
			create_test_site().name,
			sessions_revoked="Not Required",
			user_passwords_changed="Not Required",  # pragma: allowlist secret
		)

		message = doc.get_email_draft()["message"]

		self.assertNotIn("We logged out all sessions", message)
		self.assertNotIn("Change the login passwords of all users", message)
		self.assertIn("Review Users, roles, API keys", message)

	def test_email_draft_puts_repeated_breach_on_one_line(self):
		doc = create_incident(
			create_test_site().name,
			breaches=[
				{"breach_type": "API Key Created", "seen_at": "2026-12-23 10:20:00"},
				{"breach_type": "Site Config Read", "seen_at": "2026-12-23 10:15:00"},
				{"breach_type": "API Key Created", "seen_at": "2026-12-23 10:10:00"},
				{"breach_type": "API Key Created", "seen_at": "2026-12-24 00:05:00"},
			],
		)

		breaches = doc.get_email_breaches()

		self.assertEqual(len(breaches), 2)
		self.assertEqual(breaches[0]["seen_at"], "23 Dec, 10:10 and 10:20; 24 Dec, 00:05")
		self.assertEqual(breaches[1]["seen_at"], "23 Dec, 10:15")
		self.assertEqual(doc.get_email_draft()["message"].count("generated API keys"), 1)

	def test_text_draft_is_markdown_for_review(self):
		doc = create_incident(
			create_test_site().name,
			breaches=[{"breach_type": "Site Config Read", "seen_at": "2026-12-23 18:00:00"}],
			sessions_revoked="Completed",
		)

		draft = doc.get_text_draft()
		message = draft["message"]

		self.assertEqual(draft["recipients"], doc.get_email_draft()["recipients"])
		self.assertNotIn("<p", message)
		self.assertNotIn("\n\n\n", message)
		self.assertIn("- **23 Dec, 18:00:** The attacker read your site config", message)
		self.assertIn("- We logged out all sessions on your site.", message)
		self.assertIn("1. Change the login passwords of all users", message)
		self.assertIn("[security@frappe.io](mailto:security@frappe.io)", message)

	def test_edited_text_draft_renders_into_email_layout(self):
		doc = create_incident(create_test_site().name)

		html = doc.render_email_html("Hi Asha,\n\n**What we have done**\n\n- Reset the encryption_key\n")

		self.assertIn('<p style="margin: 0 0 16px 0">Hi Asha,</p>', html)
		self.assertIn('<p style="margin: 24px 0 8px 0"><strong>What we have done</strong></p>', html)
		self.assertIn("<li>Reset the encryption_key</li>", html)
		self.assertIn("from-markdown", html)

	def test_signature_lines_stay_on_separate_lines(self):
		doc = create_incident(create_test_site().name)

		html = doc.render_email_html("Regards,\n\n**Asha**\nasha@example.com\nFrappe\n")

		self.assertIn("<strong>Asha</strong><br />\nasha@example.com<br />\nFrappe", html)

	def test_preview_wraps_edited_message_like_a_sent_email(self):
		doc = create_incident(create_test_site().name)

		html = doc.preview_email("Hi Asha,\n\n- Reset the encryption_key\n")

		self.assertIn("<title>", html)
		self.assertIn("Hi Asha,", html)
		self.assertIn("<li>Reset the encryption_key</li>", html)
