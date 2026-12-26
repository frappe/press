import json

import frappe
from ansible.playbook import Playbook
from ansible.playbook.play_context import PlayContext
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.server.test_server import create_test_server
from press.runner import ANSIBLE_CONNECTION_TIMEOUT, Ansible
from press.utils.redact import REDACTED


class TestAnsibleConnectionTimeout(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_ansible_play_context_uses_connection_timeout_instead_of_zero(self):
		ansible = Ansible(server=create_test_server(), playbook="ping.yml")
		playbook = Playbook.load(
			ansible.playbook_path, variable_manager=ansible.variable_manager, loader=ansible.loader
		)

		play_context = PlayContext(playbook.get_plays()[0])

		self.assertEqual(play_context.timeout, ANSIBLE_CONNECTION_TIMEOUT)


class TestAnsibleSecrets(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_playbook_gets_secret_but_ansible_play_does_not_save_it(self):
		ansible = Ansible(
			server=create_test_server(),
			playbook="ping.yml",
			variables={"branch": "master"},
			secrets={"agent_github_access_token": "test-token"},
		)

		self.assertEqual(ansible.variable_manager.extra_vars["agent_github_access_token"], "test-token")
		saved = frappe.db.get_value("Ansible Play", ansible.play, "variables")
		self.assertIn("master", saved)
		self.assertNotIn("test-token", saved)

	def test_play_record_hides_the_tls_private_key_but_ansible_still_gets_it(self):
		ansible = Ansible(
			server=create_test_server(),
			playbook="tls.yml",
			variables={"certificate_private_key": "fake-key", "certificate_full_chain": "fake-chain"},
		)

		stored = json.loads(frappe.db.get_value("Ansible Play", ansible.play, "variables"))
		self.assertEqual(stored["certificate_private_key"], REDACTED)
		self.assertEqual(stored["certificate_full_chain"], "fake-chain")
		self.assertEqual(ansible.variable_manager.extra_vars["certificate_private_key"], "fake-key")
