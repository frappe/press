from __future__ import annotations

import json
from base64 import b64encode, urlsafe_b64decode, urlsafe_b64encode
from datetime import datetime
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlencode, urlparse

import frappe
from frappe.tests.ui_test_helpers import create_test_user
from frappe.tests.utils import FrappeTestCase


class TestCompatibleFrappeVersionFromPyproject(FrappeTestCase):
	def test_pyproject_without_frappe_dependency_is_rejected(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Could not find a compatible Frappe version"):
			self._get_compatible_frappe_version('[project]\nname = "app"\n')

	def test_pyproject_with_frappe_dependency_returns_version_spec(self):
		pyproject = '[tool.bench.frappe-dependencies]\nfrappe = ">=15.0.0,<16.0.0-dev"\n'
		self.assertEqual(self._get_compatible_frappe_version(pyproject), ">=15.0.0,<16.0.0-dev")

	def _get_compatible_frappe_version(self, pyproject: str) -> str:
		from press.api.github import _get_compatible_frappe_version_from_pyproject

		with patch("press.api.github.requests.get") as get:
			get.return_value.json.return_value = {"content": b64encode(pyproject.encode()).decode()}
			return _get_compatible_frappe_version_from_pyproject("owner", "app", {"name": "develop"}, {})


class TestAptDependenciesFromPyproject(FrappeTestCase):
	def test_extract_apt_dependencies_merges_legacy_and_tool_keys_without_duplicates(self):
		from press.api.github import extract_apt_dependencies

		pyproject = {
			"deploy": {"dependencies": {"apt": {"packages": [" libxml2-dev ", "libxslt1-dev", ""]}}},
			"tool": {"frappe-cloud": {"apt-dependencies": ["libxslt1-dev", "ffmpeg"]}},
		}
		self.assertEqual(extract_apt_dependencies(pyproject), ["libxml2-dev", "libxslt1-dev", "ffmpeg"])

	def test_get_apt_dependencies_from_commit_caches_successful_fetch(self):
		from press.api.github import get_apt_dependencies_from_commit

		commit = frappe.mock("sha1")
		pyproject = {"tool": {"frappe-cloud": {"apt-dependencies": ["ffmpeg"]}}}
		with patch("press.api.github._get_pyproject_from_commit", return_value=pyproject) as fetch:
			self.assertEqual(get_apt_dependencies_from_commit("app-source", commit), ["ffmpeg"])
			self.assertEqual(get_apt_dependencies_from_commit("app-source", commit), ["ffmpeg"])
			fetch.assert_called_once_with("app-source", commit)


class TestGitHubAuthorization(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.team = self._create_test_team()
		self._ensure_team_membership(self.team, self.team.user)
		frappe.set_user(self.team.user)
		self._set_form_dict()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_encode_github_oauth_state_binds_redirect_and_user(self):
		state = self._encode_github_oauth_state(
			self.team.name,
			f"{frappe.utils.get_url()}/dashboard/sites?tab=apps#new",
		)

		payload = self._decode_github_oauth_state(state)

		self.assertEqual(payload["team"], self.team.name)
		self.assertEqual(payload["redirect_url"], "/dashboard/sites?tab=apps#new")

	def test_decode_github_oauth_state_allows_same_user_after_session_change(self):
		state = self._encode_github_oauth_state(self.team.name, "/dashboard/sites")
		original_sid = frappe.session.sid
		frappe.session.sid = frappe.generate_hash(length=10)

		try:
			payload = self._decode_github_oauth_state(state)
		finally:
			frappe.session.sid = original_sid

		self.assertEqual(payload["team"], self.team.name)
		self.assertEqual(payload["redirect_url"], "/dashboard/sites")

	def test_decode_github_oauth_state_accepts_state_just_inside_max_age(self):
		from press.api.github import GITHUB_OAUTH_STATE_MAX_AGE

		state, _ = self._make_aged_state(
			self.team.name,
			"/dashboard/sites",
			age_seconds=int(GITHUB_OAUTH_STATE_MAX_AGE.total_seconds()) - 60,
		)

		self.assertEqual(self._decode_github_oauth_state(state)["team"], self.team.name)

	def test_decode_github_oauth_state_rejects_state_past_max_age(self):
		from press.api.github import GITHUB_OAUTH_STATE_MAX_AGE, InvalidGitHubOAuthState

		state, _ = self._make_aged_state(
			self.team.name,
			"/dashboard/sites",
			age_seconds=int(GITHUB_OAUTH_STATE_MAX_AGE.total_seconds()) + 60,
		)

		with self.assertRaisesRegex(InvalidGitHubOAuthState, "Invalid GitHub authorization state"):
			self._decode_github_oauth_state(state)

	def test_get_installation_url_mints_fresh_state_for_current_team(self):
		from press.api.github import get_installation_url

		before = int(datetime.now().timestamp())
		with (
			patch("press.api.github.get_current_team", return_value=self.team.name),
			patch(
				"press.api.github.frappe.db.get_single_value",
				return_value="https://github.com/apps/frappe-cloud",
			),
		):
			data = get_installation_url(f"{frappe.utils.get_url()}/dashboard/groups/bench-1/apps")

		self.assertEqual(data["installation_url"], "https://github.com/apps/frappe-cloud/installations/new")
		payload = self._decode_state_payload(data["state"])
		self.assertEqual(payload["team"], self.team.name)
		self.assertEqual(payload["redirect_url"], "/dashboard/groups/bench-1/apps")
		self.assertGreaterEqual(payload["issued_at"], before)

	def test_options_does_not_mint_state(self):
		from press.api.github import options

		frappe.db.set_value("Team", self.team.name, "github_installations_enabled", 0)
		with patch("press.api.github.get_current_team", return_value=self.team.name):
			data = options()

		self.assertEqual(data, {"authorized": False, "installations": []})

	def test_get_context_redirects_guest_to_login_with_callback(self):
		state = self._encode_github_oauth_state(self.team.name, "/dashboard/sites")
		frappe.set_user("Guest")
		self._set_form_dict(code="oauth-code", state=state)
		callback_url = f"/github/authorize?{urlencode({'code': 'oauth-code', 'state': state})}"
		login_url = frappe.utils.get_url(f"/dashboard/login?{urlencode({'redirect': callback_url})}")

		with self.assertRaises(frappe.Redirect):
			self._get_context()(None)

		self.assertEqual(frappe.flags.redirect_location, login_url)

	def test_get_context_rejects_tampered_state(self):
		state = self._encode_github_oauth_state(self.team.name, "/dashboard/sites")
		payload = self._decode_state_payload(state)
		payload["team"] = self._create_test_team().name
		tampered_state = self._replace_state_payload(state, payload)

		self._set_form_dict(code="oauth-code", state=tampered_state)

		with (
			self.assertRaises(frappe.Redirect),
			patch("press.www.github.authorize.obtain_access_token") as obtain_access_token,
			patch("press.www.github.authorize.log_error") as log_error,
			patch("press.www.github.authorize.frappe.db.commit", new=Mock()),
		):
			self._get_context()(None)

		obtain_access_token.assert_not_called()
		log_error.assert_called_once()
		self.assertNotIn("code", log_error.call_args.kwargs)
		self.assertEqual(frappe.flags.redirect_location, frappe.utils.get_url("/dashboard"))

	def test_get_context_rejects_team_removed_after_state_was_issued(self):
		shared_team = self._create_test_team()
		self._ensure_team_membership(shared_team, shared_team.user)
		self._ensure_team_membership(shared_team, self.team.user)
		self.assertIn(
			shared_team.name,
			{team_doc["name"] for team_doc in self._get_valid_teams_for_user(self.team.user)},
		)

		state = self._encode_github_oauth_state(shared_team.name, "/dashboard/sites")
		self._remove_team_member(shared_team, self.team.user)
		self._set_form_dict(code="oauth-code", state=state)

		with (
			self.assertRaises(frappe.Redirect),
			patch("press.www.github.authorize.obtain_access_token") as obtain_access_token,
			patch("press.www.github.authorize.log_error") as log_error,
			patch("press.www.github.authorize.frappe.db.commit", new=Mock()),
		):
			self._get_context()(None)

		obtain_access_token.assert_not_called()
		log_error.assert_called_once()
		self.assertNotIn("code", log_error.call_args.kwargs)
		self.assertEqual(frappe.flags.redirect_location, frappe.utils.get_url("/dashboard"))

	def test_get_context_saves_token_for_team_owner_without_member_row(self):
		self._remove_team_member(self.team, self.team.user)
		state = self._encode_github_oauth_state(self.team.name, "/dashboard/sites")
		self._set_form_dict(code="oauth-code", state=state)

		with (
			self.assertRaises(frappe.Redirect),
			patch(
				"press.www.github.authorize.obtain_access_token", return_value="token"
			) as obtain_access_token,
			patch("press.www.github.authorize.save_access_token") as save_access_token,
			patch("press.www.github.authorize.log_error") as log_error,
			patch("press.www.github.authorize.frappe.db.commit", new=Mock()),
		):
			self._get_context()(None)

		obtain_access_token.assert_called_once()
		save_access_token.assert_called_once_with(self.team.name, "token")
		log_error.assert_not_called()
		self.assertEqual(frappe.flags.redirect_location, frappe.utils.get_url("/dashboard/sites"))

	def test_get_context_starts_user_authorization_when_install_callback_has_no_code(self):
		from press.api.github import GITHUB_OAUTH_AUTHORIZE_URL

		state = self._encode_github_oauth_state(self.team.name, "/dashboard/sites")
		self._set_form_dict(state=state, installation_id="123", setup_action="install")

		with (
			self.assertRaises(frappe.Redirect),
			patch(
				"press.api.github.frappe.db.get_single_value",
				return_value="client-id",
			),
			patch("press.www.github.authorize.obtain_access_token") as obtain_access_token,
		):
			self._get_context()(None)

		obtain_access_token.assert_not_called()
		self.assertTrue(frappe.flags.redirect_location.startswith(GITHUB_OAUTH_AUTHORIZE_URL))
		self.assertIn("client_id=client-id", frappe.flags.redirect_location)
		reissued_state = parse_qs(urlparse(frappe.flags.redirect_location).query)["state"][0]
		self.assertEqual(self._decode_state_payload(reissued_state)["team"], self.team.name)

	def test_get_context_reissues_state_so_oauth_leg_gets_fresh_expiry_window(self):
		from press.api.github import GITHUB_OAUTH_AUTHORIZE_URL, GITHUB_OAUTH_STATE_MAX_AGE

		# A state that is still valid but one minute from expiry, simulating a slow install wizard
		aged_state, aged_payload = self._make_aged_state(
			self.team.name,
			"/dashboard/sites",
			age_seconds=int(GITHUB_OAUTH_STATE_MAX_AGE.total_seconds()) - 60,
		)
		self._set_form_dict(state=aged_state, installation_id="123", setup_action="install")

		with (
			self.assertRaises(frappe.Redirect),
			patch("press.api.github.frappe.db.get_single_value", return_value="client-id"),
		):
			self._get_context()(None)

		self.assertTrue(frappe.flags.redirect_location.startswith(GITHUB_OAUTH_AUTHORIZE_URL))
		reissued_state = parse_qs(urlparse(frappe.flags.redirect_location).query)["state"][0]
		self.assertNotEqual(reissued_state, aged_state)

		reissued_payload = self._decode_state_payload(reissued_state)
		self.assertEqual(reissued_payload["team"], self.team.name)
		self.assertEqual(reissued_payload["redirect_url"], "/dashboard/sites")
		self.assertGreater(reissued_payload["issued_at"], aged_payload["issued_at"])

	def test_get_context_does_not_start_authorization_when_user_denied_install(self):
		state = self._encode_github_oauth_state(self.team.name, "/dashboard/sites")
		self._set_form_dict(state=state, error="access_denied")

		with self.assertRaises(frappe.Redirect):
			self._get_context()(None)

		self.assertEqual(frappe.flags.redirect_location, frappe.utils.get_url("/dashboard"))

	def test_get_github_callback_login_redirect_preserves_state_without_code(self):
		from press.api.github import get_github_callback_login_redirect

		state = self._encode_github_oauth_state(self.team.name, "/dashboard/sites")
		callback_url = f"/github/authorize?{urlencode({'state': state})}"
		expected = frappe.utils.get_url(f"/dashboard/login?{urlencode({'redirect': callback_url})}")

		self.assertEqual(get_github_callback_login_redirect(None, state), expected)

	def test_obtain_access_token_redacts_oauth_code_and_token_from_logs(self):
		response = {
			"error": "bad_verification_code",
			"error_description": "The code passed is incorrect or expired.",
			"error_uri": "https://docs.github.com",
		}

		with (
			patch("press.www.github.authorize.requests.post") as post,
			patch("press.www.github.authorize.log_error") as log_error,
			patch(
				"press.www.github.authorize.frappe.db.get_single_value",
				side_effect=["client-id", "client-secret"],
			),
		):
			post.return_value.json.return_value = response
			token = self._obtain_access_token()("oauth-code", self.team.name)

		self.assertIsNone(token)
		log_error.assert_called_once()
		self.assertNotIn("code", log_error.call_args.kwargs)
		self.assertEqual(
			log_error.call_args.kwargs["response"],
			{
				"error": "bad_verification_code",
				"error_description": "The code passed is incorrect or expired.",
				"error_uri": "https://docs.github.com",
				"has_access_token": False,
				"scope": None,
				"token_type": None,
			},
		)

	def _make_aged_state(self, team: str, redirect_url: str, age_seconds: int) -> tuple[str, dict]:
		from press.api.github import (
			_encode_github_state_payload,
			_sign_github_oauth_state,
			get_safe_github_redirect_url,
		)

		payload = {
			"issued_at": int(datetime.now().timestamp()) - age_seconds,
			"redirect_url": get_safe_github_redirect_url(redirect_url),
			"team": team,
			"user": frappe.session.user,
		}
		encoded_payload = _encode_github_state_payload(payload)
		return f"{encoded_payload}.{_sign_github_oauth_state(encoded_payload)}", payload

	def _decode_state_payload(self, state: str) -> dict[str, str]:
		encoded_payload = state.rsplit(".", 1)[0]
		padding = "=" * (-len(encoded_payload) % 4)
		return json.loads(urlsafe_b64decode(f"{encoded_payload}{padding}").decode())

	def _decode_github_oauth_state(self, state: str) -> dict[str, str]:
		from press.api.github import decode_github_oauth_state

		return decode_github_oauth_state(state)

	def _encode_github_oauth_state(self, team: str, redirect_url: str) -> str:
		from press.api.github import encode_github_oauth_state

		return encode_github_oauth_state(team, redirect_url)

	def _ensure_team_membership(self, team, user: str):
		if frappe.db.exists("Team Member", {"parent": team.name, "user": user}):
			return

		now = frappe.utils.now()
		TeamMember = frappe.qb.DocType("Team Member")
		frappe.qb.into(TeamMember).columns(
			"name",
			"creation",
			"modified",
			"modified_by",
			"owner",
			"docstatus",
			"idx",
			"parent",
			"parentfield",
			"parenttype",
			"user",
		).insert(
			frappe.generate_hash(length=10),
			now,
			now,
			"Administrator",
			"Administrator",
			0,
			1,
			team.name,
			"team_members",
			"Team",
			user,
		).run()

	def _create_test_team(self):
		user = frappe.mock("email")
		create_test_user(user)
		now = frappe.utils.now()
		team = frappe._dict(name=frappe.generate_hash(length=10), user=user)
		Team = frappe.qb.DocType("Team")
		frappe.qb.into(Team).columns(
			"name",
			"creation",
			"modified",
			"modified_by",
			"owner",
			"docstatus",
			"idx",
			"enabled",
			"user",
			"country",
			"currency",
			"billing_name",
		).insert(
			team.name,
			now,
			now,
			"Administrator",
			"Administrator",
			0,
			0,
			1,
			team.user,
			"India",
			"INR",
			team.user,
		).run()
		return team

	def _get_context(self):
		from press.www.github.authorize import get_context

		return get_context

	def _obtain_access_token(self):
		from press.www.github.authorize import obtain_access_token

		return obtain_access_token

	def _get_valid_teams_for_user(self, user: str):
		from press.utils import get_valid_teams_for_user

		return get_valid_teams_for_user(user)

	def _remove_team_member(self, team, user: str):
		frappe.db.delete("Team Member", {"parent": team.name, "user": user})

	def _replace_state_payload(self, state: str, payload: dict[str, str]) -> str:
		encoded_payload, signature = state.rsplit(".", 1)
		encoded_payload = (
			urlsafe_b64encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
			.decode()
			.rstrip("=")
		)
		return f"{encoded_payload}.{signature}"

	def _set_form_dict(self, **kwargs):
		frappe.flags.redirect_location = None
		frappe.local.form_dict = frappe._dict(kwargs)
