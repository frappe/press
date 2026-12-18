# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import json
from unittest.mock import MagicMock, patch

import frappe
from frappe.model.document import clear_document_cache
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, add_to_date, get_last_day, getdate, now_datetime
from frappe.utils.password import set_encrypted_password

from press.api.troubleshoot import (
	MAX_FEEDBACK_CHARS,
	agree_to_consent,
	answer_access_request,
	dismiss_feedback,
	get_consent,
	get_conversation,
	get_conversations,
	get_resources,
	get_usage,
	rate_conversation,
	reply,
	save_feedback,
	set_access,
	set_bench_access,
	set_database_queries,
	stop_answer,
	submit_browser_fetches,
)
from press.mcp.browser_fetch import NeedsBrowser, fetched
from press.overrides import before_request
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.app_release.test_app_release import create_test_app_release
from press.press.doctype.app_source.app_source import AppSource
from press.press.doctype.press_role.test_press_role import (
	create_permission_role,
	create_test_site_record,
	create_user,
)
from press.press.doctype.release_group.test_release_group import create_test_release_group
from press.press.doctype.site_plan.test_site_plan import create_test_plan
from press.press.doctype.subscription.test_subscription import create_test_subscription
from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.troubleshoot_consent.test_troubleshoot_consent import (
	TEST_NOTICE,
	configure_consent,
	give_consent,
)
from press.press.doctype.troubleshoot_conversation.test_troubleshoot_conversation import openai_response
from press.press.doctype.troubleshoot_conversation.test_usage_limit import add_reply
from press.press.doctype.troubleshoot_conversation.troubleshoot_conversation import (
	ACCESS_IGNORED,
	ACCESS_SKIPPED_FOR_QUESTION,
	ACCESS_WAIT_SECONDS,
	FEEDBACK_TOOL,
	JOB_TIMEOUT_SECONDS,
	LOST_RUN_ERROR,
	LOST_RUN_SECONDS,
	LOST_WAIT_ERROR,
	LOST_WAIT_SECONDS,
	SERVER_FETCH_AFTER_SECONDS,
	SERVER_FETCH_UNTIL_SECONDS,
	TroubleshootConversation,
	continue_ignored_access_requests,
	fetch_for_left_waits,
)
from press.press.doctype.troubleshoot_settings.test_troubleshoot_settings import configure_settings

QUESTION = "My site is slow since 11am"
ARGUMENTS = '{"name": "a.example.com"}'
RUN_TOOL = "press.press.doctype.troubleshoot_conversation.troubleshoot_conversation.run_allowed"
POST = "press.press.doctype.troubleshoot_conversation.chat_model.requests.post"


def configure_model(**settings):
	"""Point Troubleshoot at a fake OpenAI-compatible endpoint, with test prompts."""
	values = {
		"troubleshoot_provider": "OpenAI",
		"troubleshoot_base_url": "https://inference.example.com/openai/v1",
		"troubleshoot_model": "test-model",
		**settings,
	}
	frappe.db.set_single_value("Press Settings", values)
	set_encrypted_password("Press Settings", "Press Settings", "test-key", "troubleshoot_api_key")
	clear_document_cache("Press Settings", "Press Settings")
	configure_settings()


def enable_troubleshoot(team: str, plan: str | None = None):
	"""Turn Troubleshoot on for a team, and give it a paid site, which sets its monthly limit."""
	frappe.db.set_value("Team", team, "troubleshoot_enabled", 1)
	site = f"paid-{frappe.generate_hash(length=6)}.example.com"
	plan = plan or create_test_plan("Site").name
	create_test_site_record(site, site.split(".")[0], team)
	# On the plan already, so the subscription doesn't save the bare site and check its links
	frappe.db.set_value("Site", site, "plan", plan)
	create_test_subscription(site, plan, team)


def sign_in(user: str, team: str):
	"""Sign in with the team picked in the dashboard, the way a request does."""
	frappe.set_user(user)
	frappe.local.request = frappe._dict(method="POST", headers={"X-Press-Team": team})
	before_request()


@patch("press.api.troubleshoot.frappe.enqueue_doc")
class TestTroubleshootReply(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = create_test_team()
		enable_troubleshoot(self.team.name)
		configure_model()
		configure_consent()
		give_consent(self.team.user, self.team.name)
		sign_in(self.team.user, self.team.name)

	def tearDown(self):
		frappe.flags.in_team_context = False
		if hasattr(frappe.local, "request"):
			del frappe.local.request
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_reply_stores_the_question_and_queues_the_answer(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]

		conversation = TroubleshootConversation("Troubleshoot Conversation", name)
		self.assertEqual(
			(conversation.status, conversation.user, conversation.team, conversation.provider),
			("Running", self.team.user, self.team.name, "OpenAI"),
		)
		self.assertEqual(conversation.transcript(), [{"role": "user", "content": QUESTION}])
		enqueue_doc.assert_called_once_with(
			"Troubleshoot Conversation", name, "run", timeout=JOB_TIMEOUT_SECONDS, enqueue_after_commit=True
		)

	def test_reply_keeps_the_browsers_time_zone_and_ignores_one_that_isnt_real(self, enqueue_doc):
		name = reply(message=QUESTION, time_zone="Asia/Kolkata")["conversation"]
		self.assertEqual(frappe.db.get_value("Troubleshoot Conversation", name, "time_zone"), "Asia/Kolkata")

		other = reply(message=QUESTION, time_zone="Mars/Olympus_Mons")["conversation"]
		self.assertIsNone(frappe.db.get_value("Troubleshoot Conversation", other, "time_zone"))

	def test_reply_is_refused_while_the_team_flag_is_off(self, enqueue_doc):
		frappe.db.set_value("Team", self.team.name, "troubleshoot_enabled", 0)
		sign_in(self.team.user, self.team.name)

		with self.assertRaisesRegex(frappe.PermissionError, "Troubleshoot is not enabled for this team"):
			reply(message=QUESTION)
		enqueue_doc.assert_not_called()

	def test_reply_is_refused_when_the_model_is_not_set_up(self, enqueue_doc):
		configure_model(troubleshoot_model=None)

		with self.assertRaisesRegex(frappe.ValidationError, "Troubleshoot's model isn't set up"):
			reply(message=QUESTION)

	def test_reply_is_refused_until_the_user_agrees_to_the_notice(self, enqueue_doc):
		frappe.db.delete("Troubleshoot Consent", {"user": self.team.user})

		with self.assertRaisesRegex(frappe.PermissionError, "Agree to how Troubleshoot uses your data"):
			reply(message=QUESTION)
		enqueue_doc.assert_not_called()

	def test_agreeing_records_the_notice_once(self, enqueue_doc):
		frappe.db.delete("Troubleshoot Consent", {"user": self.team.user})
		self.assertFalse(get_consent()["agreed"])

		agree_to_consent(version=1)
		self.assertTrue(agree_to_consent(version=1)["agreed"])

		rows = frappe.get_all(
			"Troubleshoot Consent", filters={"user": self.team.user}, fields=["team", "version", "notice"]
		)
		self.assertEqual(rows, [{"team": self.team.name, "version": 1, "notice": TEST_NOTICE}])

	def test_agreeing_to_a_notice_that_has_since_changed_is_refused(self, enqueue_doc):
		with self.assertRaisesRegex(frappe.ValidationError, "The notice changed while you read it"):
			agree_to_consent(version=0)

	def test_a_changed_notice_asks_the_user_again(self, enqueue_doc):
		frappe.set_user("Administrator")
		settings = frappe.get_doc("Troubleshoot Settings")
		settings.consent_notice = "Troubleshoot now also reads your backups."
		settings.save()
		self.assertEqual(settings.consent_version, 2)
		sign_in(self.team.user, self.team.name)

		self.assertFalse(get_consent()["agreed"])
		with self.assertRaisesRegex(frappe.PermissionError, "Agree to how Troubleshoot uses your data"):
			reply(message=QUESTION)

	def test_a_changed_notice_says_when_it_changed(self, enqueue_doc):
		frappe.set_user("Administrator")
		settings = frappe.get_doc("Troubleshoot Settings")
		before = frappe.utils.now_datetime().replace(microsecond=0)
		settings.consent_notice = "Troubleshoot now also reads your backups."
		settings.save()
		sign_in(self.team.user, self.team.name)

		self.assertGreaterEqual(frappe.utils.get_datetime(get_consent()["updated"]), before)

	def test_reply_is_refused_when_a_prompt_is_not_set_up(self, enqueue_doc):
		configure_settings(system_prompt="")

		with self.assertRaisesRegex(
			frappe.ValidationError, "Troubleshoot isn't set up: fill in System Prompt"
		):
			reply(message=QUESTION)
		enqueue_doc.assert_not_called()

	def test_reply_is_refused_once_the_team_has_used_its_monthly_limit(self, enqueue_doc):
		# The team's $10 site plan at the test settings' 10% gives a $1 limit
		add_reply(self.team.name, 1.0)

		with self.assertRaisesRegex(
			frappe.ValidationError, "Your team has used all of this month's Troubleshoot limit"
		):
			reply(message=QUESTION)
		enqueue_doc.assert_not_called()

	def test_usage_is_the_percentage_of_the_limit_used_until_next_month(self, enqueue_doc):
		add_reply(self.team.name, 0.25)

		self.assertEqual(
			get_usage(),
			{"percent_used": 25.0, "resets_on": add_days(get_last_day(getdate()), 1)},
		)

	def test_reply_is_refused_while_the_last_answer_is_still_running(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]

		with self.assertRaisesRegex(frappe.ValidationError, "still answering the last question"):
			reply(message="And the database?", conversation=name)

	def test_reply_locks_the_conversation_so_a_second_send_waits_and_sees_it_running(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		frappe.db.set_value("Troubleshoot Conversation", name, "status", "Idle")

		with patch("press.api.troubleshoot.TroubleshootConversation", wraps=TroubleshootConversation) as load:
			reply(message="And the database?", conversation=name)
		load.assert_called_once_with("Troubleshoot Conversation", name, for_update=True)

	def lose_the_run(self, name: str):
		"""Leave the conversation Running past the job timeout, as a killed worker does."""
		started = add_to_date(now_datetime(), seconds=-(LOST_RUN_SECONDS + 1))
		frappe.db.set_value("Troubleshoot Conversation", name, "run_started", started)

	def test_a_run_whose_job_was_lost_shows_as_failed(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		self.lose_the_run(name)

		conversation = get_conversation(name)
		self.assertEqual((conversation["status"], conversation["error"]), ("Failed", LOST_RUN_ERROR))

	def test_a_run_whose_job_was_lost_can_be_retried(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		self.lose_the_run(name)

		reply(conversation=name)
		self.assertEqual(get_conversation(name)["status"], "Running")
		self.assertEqual(enqueue_doc.call_count, 2)

	def test_retry_needs_a_failed_answer(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		frappe.db.set_value("Troubleshoot Conversation", name, "status", "Idle")

		with self.assertRaisesRegex(frappe.ValidationError, "no failed answer to retry"):
			reply(conversation=name)

	def wait_for_the_browser(self, name: str, url: str):
		"""Leave the answer Waiting for the browser to fetch the URL, as a run that read GitHub does."""
		fetches = json.dumps([{"url": url, "kind": "file"}])
		frappe.db.set_value(
			"Troubleshoot Conversation", name, {"status": "Waiting", "browser_fetches": fetches}
		)

	def test_a_waiting_answer_tells_the_browser_what_to_fetch(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		self.wait_for_the_browser(name, "https://raw.githubusercontent.com/acme/myapp/HEAD/hooks.py")

		conversation = get_conversation(name)
		self.assertEqual(conversation["status"], "Waiting")
		self.assertEqual(
			conversation["browser_fetches"],
			[{"url": "https://raw.githubusercontent.com/acme/myapp/HEAD/hooks.py", "kind": "file"}],
		)

	def test_a_question_is_refused_while_the_answer_waits_for_the_browser(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		self.wait_for_the_browser(name, "https://raw.githubusercontent.com/acme/myapp/HEAD/hooks.py")

		with self.assertRaisesRegex(frappe.ValidationError, "still answering the last question"):
			reply(message="And the database?", conversation=name)

	def test_a_retry_while_the_answer_waits_for_the_browser_leaves_it_waiting(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		self.wait_for_the_browser(name, "https://raw.githubusercontent.com/acme/myapp/HEAD/hooks.py")

		reply(conversation=name)
		self.assertEqual(get_conversation(name)["status"], "Waiting")
		self.assertEqual(enqueue_doc.call_count, 1)

	def lose_the_wait(self, name: str):
		"""Leave the answer Waiting past the wait limit, as a closed chat page does."""
		began = add_to_date(now_datetime(), seconds=-(LOST_WAIT_SECONDS + 1))
		frappe.db.set_value("Troubleshoot Conversation", name, "modified", began, update_modified=False)

	def test_an_answer_the_page_stopped_fetching_for_shows_as_failed(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		self.wait_for_the_browser(name, "https://raw.githubusercontent.com/acme/myapp/HEAD/hooks.py")
		self.lose_the_wait(name)

		conversation = get_conversation(name)
		self.assertEqual((conversation["status"], conversation["error"]), ("Failed", LOST_WAIT_ERROR))
		self.assertEqual(conversation["browser_fetches"], [])

	def test_an_answer_waiting_within_the_limit_still_waits(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		self.wait_for_the_browser(name, "https://raw.githubusercontent.com/acme/myapp/HEAD/hooks.py")

		self.assertEqual(get_conversation(name)["status"], "Waiting")

	def test_a_question_is_taken_once_the_page_stopped_fetching(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		self.wait_for_the_browser(name, "https://raw.githubusercontent.com/acme/myapp/HEAD/hooks.py")
		self.lose_the_wait(name)

		reply(message="And the database?", conversation=name)
		status, round_ = frappe.db.get_value("Troubleshoot Conversation", name, ["status", "current_round"])
		self.assertEqual((status, round_), ("Running", 1))
		self.assertEqual(enqueue_doc.call_count, 2)

	def test_a_retry_after_the_page_stopped_fetching_goes_on_in_the_same_round(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		frappe.db.set_value("Troubleshoot Conversation", name, "current_round", 4)
		self.wait_for_the_browser(name, "https://raw.githubusercontent.com/acme/myapp/HEAD/hooks.py")
		self.lose_the_wait(name)

		reply(conversation=name)
		status, round_ = frappe.db.get_value("Troubleshoot Conversation", name, ["status", "current_round"])
		self.assertEqual((status, round_), ("Running", 4))
		self.assertEqual(enqueue_doc.call_count, 2)

	def wait_since(self, name: str, seconds: int):
		began = add_to_date(now_datetime(), seconds=-seconds)
		frappe.db.set_value("Troubleshoot Conversation", name, "modified", began, update_modified=False)

	def fetch_on_the_server(self, body: str = "app_name = 'myapp'"):
		"""Run the scheduled job, with GitHub answering each fetch with the body."""
		with (
			patch("press.mcp.server_fetch.app_token", return_value="app-token"),
			patch(
				"press.mcp.server_fetch.fetch",
				side_effect=lambda fetch, token: {"url": fetch["url"], "status": 200, "body": body},
			) as server,
		):
			fetch_for_left_waits()
		return server

	def test_press_fetches_for_a_wait_whose_page_left_and_the_answer_goes_on(self, enqueue_doc):
		url = "https://raw.githubusercontent.com/acme/myapp/HEAD/hooks.py"
		name = reply(message=QUESTION)["conversation"]
		frappe.db.set_value("Troubleshoot Conversation", name, "current_round", 4)
		self.wait_for_the_browser(name, url)
		self.wait_since(name, SERVER_FETCH_AFTER_SECONDS + 1)

		self.fetch_on_the_server()

		frappe.flags.troubleshoot_conversation = name
		self.assertEqual(fetched(url, "file"), {"status": 200, "body": "app_name = 'myapp'"})
		frappe.flags.troubleshoot_conversation = None
		status, round_ = frappe.db.get_value("Troubleshoot Conversation", name, ["status", "current_round"])
		self.assertEqual((status, round_), ("Running", 4))
		self.assertEqual(enqueue_doc.call_count, 2)

	def test_press_leaves_a_fresh_wait_to_the_page(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		self.wait_for_the_browser(name, "https://raw.githubusercontent.com/acme/myapp/HEAD/hooks.py")

		server = self.fetch_on_the_server()

		server.assert_not_called()
		self.assertEqual(get_conversation(name)["status"], "Waiting")

	def test_press_leaves_a_wait_older_than_a_day(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		self.wait_for_the_browser(name, "https://raw.githubusercontent.com/acme/myapp/HEAD/hooks.py")
		self.wait_since(name, SERVER_FETCH_UNTIL_SECONDS + 60)

		server = self.fetch_on_the_server()

		server.assert_not_called()
		self.assertEqual(enqueue_doc.call_count, 1)

	def test_what_the_browser_fetched_is_kept_and_the_answer_goes_on_in_the_same_round(self, enqueue_doc):
		url = "https://raw.githubusercontent.com/acme/myapp/HEAD/hooks.py"
		name = reply(message=QUESTION)["conversation"]
		frappe.db.set_value("Troubleshoot Conversation", name, "current_round", 4)
		self.wait_for_the_browser(name, url)

		submit_browser_fetches(name, [{"url": url, "status": 200, "body": "app_name = 'myapp'"}])

		frappe.flags.troubleshoot_conversation = name
		self.assertEqual(fetched(url, "file"), {"status": 200, "body": "app_name = 'myapp'"})
		frappe.flags.troubleshoot_conversation = None
		status, round_ = frappe.db.get_value("Troubleshoot Conversation", name, ["status", "current_round"])
		self.assertEqual((status, round_), ("Running", 4))
		self.assertEqual(enqueue_doc.call_count, 2)

	def test_fetches_sent_after_the_answer_went_on_are_ignored(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]

		submit_browser_fetches(name, [{"url": "https://api.github.com/anything", "status": 200, "body": ""}])
		self.assertEqual(enqueue_doc.call_count, 1)

	def test_a_member_sees_and_picks_only_what_their_press_role_allows(self, enqueue_doc):
		frappe.set_user("Administrator")
		granted, hidden = (
			f"{prefix}-{frappe.generate_hash(length=6)}.example.com" for prefix in ("granted", "hidden")
		)
		for site in (granted, hidden):
			create_test_site_record(site, site.split(".")[0], self.team.name)
		member = create_user(f"{frappe.generate_hash(length=8)}@example.com").name
		team = frappe.get_doc("Team", self.team.name)
		team.append("team_members", {"user": member})
		team.save()
		role = create_permission_role(self.team.name)
		role.add_user(member)
		role.add_resource([{"document_type": "Site", "document_name": granted}])
		give_consent(member, self.team.name)
		sign_in(member, self.team.name)

		self.assertEqual({item["name"] for item in get_resources()[0]["items"]}, {granted})
		reply(message=QUESTION, resource_type="Site", resource=granted)
		with self.assertRaisesRegex(frappe.PermissionError, f"You don't have access to Site {hidden}"):
			reply(message=QUESTION, resource_type="Site", resource=hidden)

	def test_a_new_press_role_allows_troubleshoot(self, enqueue_doc):
		frappe.set_user("Administrator")
		self.assertEqual(create_permission_role(self.team.name).allow_troubleshoot, 1)

	def test_a_member_whose_press_role_leaves_out_troubleshoot_is_refused(self, enqueue_doc):
		frappe.set_user("Administrator")
		member = create_user(f"{frappe.generate_hash(length=8)}@example.com").name
		team = frappe.get_doc("Team", self.team.name)
		team.append("team_members", {"user": member})
		team.save()
		role = create_permission_role(self.team.name)
		role.db_set("allow_troubleshoot", 0)
		role.add_user(member)
		give_consent(member, self.team.name)
		sign_in(member, self.team.name)

		with self.assertRaisesRegex(frappe.PermissionError, "doesn't include Troubleshoot"):
			reply(message=QUESTION)
		enqueue_doc.assert_not_called()

	def allowed(self, conversation: str) -> int:
		return frappe.db.get_value("Troubleshoot Conversation", conversation, "allow_database_queries")

	def test_database_queries_are_allowed_only_with_a_picked_resource(self, enqueue_doc):
		site = f"own-{frappe.generate_hash(length=6)}.example.com"
		create_test_site_record(site, site.split(".")[0], self.team.name)

		with_site = reply(message=QUESTION, resource_type="Site", resource=site, allow_database_queries=True)
		without_site = reply(message=QUESTION, allow_database_queries=True)

		self.assertEqual(self.allowed(with_site["conversation"]), 1)
		self.assertEqual(self.allowed(without_site["conversation"]), 0)
		with self.assertRaisesRegex(frappe.ValidationError, "is for a picked site, bench group or server"):
			set_database_queries(without_site["conversation"], True)

	def test_stop_ends_a_running_answer_and_a_new_question_can_follow(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]

		self.assertEqual(stop_answer(name), {"status": "Idle"})
		self.assertEqual(stop_answer(name), {"status": "Idle"})
		messages = get_conversation(name)["messages"]
		self.assertEqual(messages[-1]["stopped"], True)
		self.assertEqual(len(messages), 2)

		reply(message="Something else", conversation=name)
		self.assertEqual(get_conversation(name)["status"], "Running")

	def test_the_user_can_stop_and_restart_database_queries(self, enqueue_doc):
		site = f"own-{frappe.generate_hash(length=6)}.example.com"
		create_test_site_record(site, site.split(".")[0], self.team.name)
		name = reply(message=QUESTION, resource_type="Site", resource=site)["conversation"]

		self.assertEqual(set_database_queries(name, True), {"allow_database_queries": 1})
		self.assertEqual(set_database_queries(name, False), {"allow_database_queries": 0})
		self.assertEqual(get_conversation(name)["allow_database_queries"], 0)

	def own_site(self, prefix: str = "own") -> str:
		site = f"{prefix}-{frappe.generate_hash(length=6)}.example.com"
		create_test_site_record(site, site.split(".")[0], self.team.name)
		return site

	def test_bench_access_is_on_for_a_picked_site_unless_the_first_question_turns_it_off(self, enqueue_doc):
		site = self.own_site()
		on = reply(message=QUESTION, resource_type="Site", resource=site)["conversation"]
		off = reply(message=QUESTION, resource_type="Site", resource=site, allow_bench_access=False)
		nothing_picked = reply(message=QUESTION)["conversation"]

		self.assertEqual(get_conversation(on)["allow_bench_access"], 1)
		self.assertEqual(get_conversation(off["conversation"])["allow_bench_access"], 0)
		self.assertEqual(get_conversation(nothing_picked)["allow_bench_access"], 0)

	def test_the_user_can_stop_and_restart_bench_access_only_on_a_picked_resource(self, enqueue_doc):
		name = reply(message=QUESTION, resource_type="Site", resource=self.own_site())["conversation"]
		unpicked = reply(message=QUESTION)["conversation"]

		self.assertEqual(set_bench_access(name, False), {"allow_bench_access": 0})
		self.assertEqual(set_bench_access(name, True), {"allow_bench_access": 1})
		with self.assertRaisesRegex(
			frappe.ValidationError, "Bench Access is for a picked site, bench group or server"
		):
			set_bench_access(unpicked, True)

	def test_access_to_other_sites_is_saved_only_for_the_teams_own_and_as_each_allows(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		site, elsewhere = self.own_site(), f"elsewhere-{frappe.generate_hash(length=6)}.example.com"
		create_test_site_record(elsewhere, elsewhere.split(".")[0], create_test_team().name)

		saved = set_access(name, [{"resource_type": "Site", "resource": site, "database": 1, "bench": 0}])
		self.assertEqual(
			saved["grants"], [{"resource_type": "Site", "resource": site, "database": 1, "bench": 0}]
		)
		with self.assertRaisesRegex(frappe.PermissionError, f"You don't have access to Site {elsewhere}"):
			set_access(name, [{"resource_type": "Site", "resource": elsewhere, "database": 1}])
		self.assertEqual(get_conversation(name)["grants"], saved["grants"])

	def test_answering_an_access_request_saves_the_ticked_access_and_goes_on(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		site = self.own_site()
		asked = [
			{"resource_type": "Site", "resource": site, "database": 1, "bench": 1, "reason": "Error Log"}
		]
		call = {
			"id": "call-access",
			"type": "function",
			"function": {"name": "request_access", "arguments": "{}"},
		}
		doc = TroubleshootConversation("Troubleshoot Conversation", name)
		doc.add_message({"role": "assistant", "content": None, "tool_calls": [call]})
		doc.db_set({"status": "Waiting", "access_request": json.dumps(asked)})
		enqueue_doc.reset_mock()

		answer_access_request(name, [{"resource_type": "Site", "resource": site, "database": 1, "bench": 0}])

		conversation = get_conversation(name)
		self.assertEqual(
			conversation["grants"], [{"resource_type": "Site", "resource": site, "database": 1, "bench": 0}]
		)
		self.assertEqual(conversation["status"], "Running")
		result = TroubleshootConversation("Troubleshoot Conversation", name).transcript()[-1]
		self.assertEqual(
			result,
			{
				"role": "tool",
				"tool_call_id": "call-access",
				"content": f"Site {site}: the user allowed Site Database Access, and declined Bench Access.",
			},
		)
		enqueue_doc.assert_called_once()

	def waiting_for_access(self) -> str:
		"""A chat whose answer waits on the user's answer to an access request."""
		name = reply(message=QUESTION)["conversation"]
		asked = [{"resource_type": "Site", "resource": self.own_site(), "database": 1, "bench": 0}]
		call = {
			"id": "call-access",
			"type": "function",
			"function": {"name": "request_access", "arguments": "{}"},
		}
		doc = TroubleshootConversation("Troubleshoot Conversation", name)
		doc.add_message({"role": "assistant", "content": None, "tool_calls": [call]})
		doc.db_set({"status": "Waiting", "access_request": json.dumps(asked)})
		return name

	def test_a_new_question_while_access_is_asked_for_declines_it_and_goes_on(self, enqueue_doc):
		name = self.waiting_for_access()

		reply(message="Never mind, why is it slow?", conversation=name)

		doc = TroubleshootConversation("Troubleshoot Conversation", name)
		self.assertEqual(
			[(m["role"], m.get("content")) for m in doc.transcript()[-2:]],
			[("tool", ACCESS_SKIPPED_FOR_QUESTION), ("user", "Never mind, why is it slow?")],
		)
		self.assertEqual((doc.status, doc.access_request), ("Running", None))

	def test_an_access_request_left_unanswered_goes_on_without_it(self, enqueue_doc):
		name = self.waiting_for_access()
		fresh = self.waiting_for_access()
		frappe.db.set_value(
			"Troubleshoot Conversation",
			name,
			"modified",
			add_to_date(now_datetime(), seconds=-ACCESS_WAIT_SECONDS - 5),
			update_modified=False,
		)

		continue_ignored_access_requests()

		doc = TroubleshootConversation("Troubleshoot Conversation", name)
		self.assertEqual(doc.transcript()[-1]["content"], ACCESS_IGNORED)
		self.assertEqual((doc.status, doc.access_request), ("Running", None))
		self.assertEqual(frappe.db.get_value("Troubleshoot Conversation", fresh, "status"), "Waiting")

	def test_a_run_the_scheduler_resumes_acts_as_the_chats_user(self, enqueue_doc):
		name = self.waiting_for_access()
		frappe.db.set_value(
			"Troubleshoot Conversation",
			name,
			"modified",
			add_to_date(now_datetime(), seconds=-ACCESS_WAIT_SECONDS - 5),
			update_modified=False,
		)
		# As the scheduler, and then the job it queues, run: as Administrator, outside a request
		del frappe.local.request
		frappe.flags.in_team_context = False
		frappe.set_user("Administrator")
		continue_ignored_access_requests()

		call = {
			"id": "call-tool",
			"type": "function",
			"function": {"name": "list_doctypes", "arguments": "{}"},
		}
		replies = [
			{"role": "assistant", "content": None, "tool_calls": [call]},
			{"role": "assistant", "content": "Your site looks fine."},
		]
		responses = [
			MagicMock(ok=True, status_code=200, json=MagicMock(return_value=openai_response(message, reason)))
			for message, reason in zip(replies, ["tool_calls", "stop"], strict=True)
		]
		users = []

		def as_whom(call, allowed):
			users.append(frappe.session.user)
			return "[]"

		with (
			patch(RUN_TOOL, side_effect=as_whom),
			patch(POST, side_effect=responses),
		):
			TroubleshootConversation("Troubleshoot Conversation", name).run()

		self.assertEqual(users, [self.team.user])
		self.assertEqual(frappe.db.get_value("Troubleshoot Conversation", name, "status"), "Idle")

	def test_a_conversation_that_fails_to_go_on_doesnt_hold_up_the_others(self, enqueue_doc):
		names = [self.waiting_for_access() for _ in range(2)]
		for name in names:
			frappe.db.set_value(
				"Troubleshoot Conversation",
				name,
				"modified",
				add_to_date(now_datetime(), seconds=-ACCESS_WAIT_SECONDS - 5),
				update_modified=False,
			)
		skip = TroubleshootConversation.skip_access_request

		def broken_first(doc, result):
			if doc.name == names[0]:
				raise frappe.ValidationError("A broken transcript row")
			skip(doc, result)

		with (
			patch.object(
				TroubleshootConversation, "skip_access_request", autospec=True, side_effect=broken_first
			),
			patch("frappe.log_error") as log_error,
		):
			continue_ignored_access_requests()

		self.assertEqual(frappe.db.get_value("Troubleshoot Conversation", names[0], "status"), "Waiting")
		self.assertEqual(frappe.db.get_value("Troubleshoot Conversation", names[1], "status"), "Running")
		self.assertEqual(log_error.call_args.kwargs["reference_name"], names[0])

	def test_an_access_answer_without_a_waiting_request_is_refused(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		with self.assertRaisesRegex(frappe.ValidationError, "isn't waiting for access"):
			answer_access_request(name, [])

	def test_reply_refuses_a_site_of_another_team(self, enqueue_doc):
		elsewhere = f"elsewhere-{frappe.generate_hash(length=6)}.example.com"
		create_test_site_record(elsewhere, elsewhere.split(".")[0], create_test_team().name)

		with self.assertRaisesRegex(frappe.PermissionError, f"You don't have access to Site {elsewhere}"):
			reply(message=QUESTION, resource_type="Site", resource=elsewhere)

	def test_reply_refuses_a_resource_that_cannot_be_picked(self, enqueue_doc):
		with self.assertRaisesRegex(frappe.ValidationError, "Pick a site, bench or server"):
			reply(message=QUESTION, resource_type="Team", resource=self.team.name)

	# Creating the group's app source would poll GitHub for its first release
	@patch.object(AppSource, "create_release", create_test_app_release)
	def test_a_picked_bench_is_named_by_its_title_in_the_system_prompt(self, enqueue_doc):
		frappe.set_user("Administrator")
		group = create_test_release_group([create_test_app()], user=self.team.user)
		sign_in(self.team.user, self.team.name)

		name = reply(message=QUESTION, resource_type="Release Group", resource=group.name)["conversation"]

		conversation = TroubleshootConversation("Troubleshoot Conversation", name)
		self.assertEqual(
			conversation.picked(), f'The user picked the bench "{group.title}" (Release Group {group.name}).'
		)

	def test_the_prompt_says_what_the_chat_may_read_and_to_ask_for_more(self, enqueue_doc):
		site = self.own_site()
		name = reply(message=QUESTION, resource_type="Site", resource=site, allow_database_queries=True)[
			"conversation"
		]

		self.assertEqual(
			TroubleshootConversation("Troubleshoot Conversation", name).picked_resource(),
			f"The user picked the site {site}. This chat has Site Database Access to the sites {site} and "
			f"Bench Access to the sites {site}. Access to a bench group or server covers its benches and "
			"sites. For any other site, bench, bench group or server, call request_access.",
		)

	def test_resources_list_the_teams_sites_benches_and_servers(self, enqueue_doc):
		groups = get_resources()

		self.assertEqual([group["doctype"] for group in groups], ["Site", "Release Group", "Server"])
		self.assertEqual([group["label"] for group in groups], ["site", "bench", "server"])
		self.assertTrue(groups[0]["items"])

	def test_each_listed_site_says_its_bench_group_and_server(self, enqueue_doc):
		site = self.own_site()
		frappe.db.set_value("Site", site, {"group": "group-1", "server": "f1.example.com"})

		sites = get_resources()[0]["items"]

		listed = next(item for item in sites if item["name"] == site)
		self.assertEqual(
			listed, {"name": site, "title": site, "group": "group-1", "server": "f1.example.com"}
		)

	def test_past_conversations_list_the_users_own_in_this_team_newest_first(self, enqueue_doc):
		frappe.set_user("Administrator")
		group = create_test_release_group([create_test_app()], user=self.team.user)
		sign_in(self.team.user, self.team.name)
		first = reply(message="First question")["conversation"]
		frappe.db.set_value("Troubleshoot Conversation", first, "status", "Idle")
		second = reply(message="Second question", resource_type="Release Group", resource=group.name)[
			"conversation"
		]
		frappe.db.set_value(
			"Troubleshoot Conversation",
			first,
			"modified",
			add_days(now_datetime(), -1),
			update_modified=False,
		)

		rows = get_conversations()

		self.assertEqual([row.name for row in rows], [second, first])
		self.assertEqual(rows[0].title, "Second question")
		self.assertEqual(
			(rows[0].resource_type, rows[0].resource, rows[0].resource_title),
			("Release Group", group.name, group.title),
		)

	def test_past_conversations_leave_out_another_members(self, enqueue_doc):
		reply(message=QUESTION)
		member = create_user(f"{frappe.generate_hash(length=8)}@example.com").name
		# Reload: self.team predates the flag, and saving it would turn the flag off
		team = frappe.get_doc("Team", self.team.name)
		team.append("team_members", {"user": member})
		team.save()
		sign_in(member, self.team.name)

		self.assertEqual(get_conversations(), [])

	def ask_for_feedback(self, name: str):
		"""Store a round where the model asked for a rating, then answered."""
		conversation = TroubleshootConversation("Troubleshoot Conversation", name)
		call = {
			"id": "call-feedback",
			"type": "function",
			"function": {"name": FEEDBACK_TOOL, "arguments": "{}"},
		}
		conversation.add_message({"role": "assistant", "content": None, "tool_calls": [call]})
		conversation.add_message(
			{"role": "tool", "tool_call_id": "call-feedback", "content": '{"shown": true}'}
		)
		conversation.add_message({"role": "assistant", "content": "Glad it works now."})

	def test_the_rating_card_shows_once_the_model_asks_for_it(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		self.assertFalse(get_conversation(name)["feedback"]["requested"])

		self.ask_for_feedback(name)

		conversation = get_conversation(name)
		self.assertEqual(
			conversation["feedback"], {"requested": True, "rating": None, "text": "", "dismissed": False}
		)
		# The card is the ask, so the call isn't listed as a step
		self.assertEqual(conversation["messages"][-1]["steps"], [])

	def call_tools(self, name: str, calls: dict[str, str], answered: list[str]):
		"""Store a reply that calls the tools, by call id, and the results of the answered calls."""
		conversation = TroubleshootConversation("Troubleshoot Conversation", name)
		tool_calls = [
			{"id": call_id, "type": "function", "function": {"name": tool, "arguments": ARGUMENTS}}
			for call_id, tool in calls.items()
		]
		conversation.add_message({"role": "assistant", "content": None, "tool_calls": tool_calls})
		for call_id in answered:
			conversation.add_message({"role": "tool", "tool_call_id": call_id, "content": "[]"})

	def test_progress_lists_the_calls_since_the_last_answer_as_done_or_running(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		conversation = TroubleshootConversation("Troubleshoot Conversation", name)
		self.call_tools(name, {"call-old": "bench_get_processes"}, answered=["call-old"])
		conversation.add_message({"role": "assistant", "content": "The workers are busy."})
		conversation.add_message({"role": "user", "content": "Since when?"})
		self.call_tools(name, {"call-cpu": "analytics_get_cpu_usage"}, answered=["call-cpu"])
		self.call_tools(
			name, {"call-logs": "nginx_logs_get", FEEDBACK_TOOL: FEEDBACK_TOOL}, answered=[FEEDBACK_TOOL]
		)

		progress = get_conversation(name)["progress"]
		self.assertEqual(
			progress["steps"],
			[
				{"label": "analytics_get_cpu_usage", "detail": ARGUMENTS, "state": "done"},
				{"label": "nginx_logs_get", "detail": ARGUMENTS, "state": "running"},
			],
		)
		started = frappe.db.get_value("Troubleshoot Conversation", name, "run_started")
		self.assertEqual(progress["run_started"], started)

	def test_progress_shows_the_call_a_waiting_answer_paused_on_as_running(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		self.call_tools(name, {"call-code": "read_github_code"}, answered=[])
		self.wait_for_the_browser(name, "https://raw.githubusercontent.com/acme/myapp/HEAD/hooks.py")

		steps = get_conversation(name)["progress"]["steps"]
		self.assertEqual([(s["label"], s["state"]) for s in steps], [("read_github_code", "running")])

	def test_progress_is_null_once_the_answer_is_in_or_the_run_failed(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		self.call_tools(name, {"call-cpu": "analytics_get_cpu_usage"}, answered=["call-cpu"])
		frappe.db.set_value("Troubleshoot Conversation", name, "status", "Idle")
		self.assertIsNone(get_conversation(name)["progress"])

		frappe.db.set_value("Troubleshoot Conversation", name, "status", "Running")
		self.lose_the_run(name)
		self.assertIsNone(get_conversation(name)["progress"])

	def test_stars_save_as_a_share_of_five_and_a_later_rating_replaces_them(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]

		rate_conversation(name, 2)
		self.assertEqual(rate_conversation(name, 4)["rating"], 4)

		self.assertEqual(frappe.db.get_value("Troubleshoot Conversation", name, "rating"), 0.8)

	def test_a_rating_outside_one_to_five_stars_is_refused(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]

		for stars in (0, 6):
			with self.subTest(stars=stars), self.assertRaisesRegex(frappe.ValidationError, "1 to 5 stars"):
				rate_conversation(name, stars)

	def test_rating_leaves_the_chats_last_activity_alone(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		modified = frappe.db.get_value("Troubleshoot Conversation", name, "modified")

		rate_conversation(name, 5)
		save_feedback(name, "Found it fast.")

		self.assertEqual(frappe.db.get_value("Troubleshoot Conversation", name, "modified"), modified)

	def test_feedback_is_trimmed_and_cut_to_its_limit(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]

		self.assertEqual(save_feedback(name, "  Found it fast.  ")["text"], "Found it fast.")
		self.assertEqual(
			len(save_feedback(name, "x" * (MAX_FEEDBACK_CHARS + 10))["text"]), MAX_FEEDBACK_CHARS
		)

	def test_a_dismissed_card_stays_closed_until_the_user_rates(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		self.ask_for_feedback(name)

		self.assertTrue(dismiss_feedback(name)["dismissed"])
		self.assertTrue(get_conversation(name)["feedback"]["dismissed"])
		self.assertFalse(rate_conversation(name, 3)["dismissed"])

	def test_a_team_member_cannot_rate_another_members_conversation(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		member = create_user(f"{frappe.generate_hash(length=8)}@example.com").name
		# Reload: self.team predates the flag, and saving it would turn the flag off
		team = frappe.get_doc("Team", self.team.name)
		team.append("team_members", {"user": member})
		team.save()
		sign_in(member, self.team.name)

		for action in (
			lambda: rate_conversation(name, 5),
			lambda: save_feedback(name, "x"),
			lambda: dismiss_feedback(name),
		):
			with self.assertRaises(frappe.PermissionError):
				action()

	def test_a_team_member_cannot_read_another_members_conversation(self, enqueue_doc):
		name = reply(message=QUESTION)["conversation"]
		member = create_user(f"{frappe.generate_hash(length=8)}@example.com").name
		# Reload: self.team predates the flag, and saving it would turn the flag off
		team = frappe.get_doc("Team", self.team.name)
		team.append("team_members", {"user": member})
		team.save()
		sign_in(member, self.team.name)

		with self.assertRaisesRegex(frappe.PermissionError, "Not permitted"):
			get_conversation(name)

	def test_a_late_send_for_an_earlier_pause_is_dropped_while_the_answer_waits_on_another_fetch(
		self, enqueue_doc
	):
		tree = "https://api.github.com/repos/acme/myapp/git/trees/HEAD?recursive=1"
		file = "https://raw.githubusercontent.com/acme/myapp/HEAD/hooks.py"
		name = reply(message=QUESTION)["conversation"]
		self.wait_for_the_browser(name, file)

		submit_browser_fetches(name, [{"url": tree, "status": 200, "body": {"truncated": False, "rows": []}}])

		frappe.flags.troubleshoot_conversation = name
		with self.assertRaises(NeedsBrowser):
			fetched(file, "file")
		frappe.flags.troubleshoot_conversation = None
		self.assertEqual(get_conversation(name)["status"], "Waiting")
		self.assertEqual(enqueue_doc.call_count, 1)
