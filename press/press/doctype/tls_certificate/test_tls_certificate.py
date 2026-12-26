# Copyright (c) 2020, Frappe and Contributors
# See license.txt

from typing import Literal
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.agent import Agent
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.proxy_server.proxy_server import ProxyServer
from press.press.doctype.proxy_server.test_proxy_server import create_test_proxy_server
from press.press.doctype.root_domain.test_root_domain import create_test_root_domain
from press.press.doctype.tls_certificate.tls_certificate import (
	BaseCA,
	LetsEncrypt,
	TLSCertificate,
	renew_tls_certificates,
)
from press.utils.test_dns import cloudflare_proxied_dns


@patch.object(TLSCertificate, "obtain_certificate", new=Mock())
def create_test_tls_certificate(
	domain: str, wildcard: bool = False, provider: Literal["Let's Encrypt", "Other"] = "Let's Encrypt"
) -> TLSCertificate:
	certificate = frappe.get_doc(
		{
			"doctype": "TLS Certificate",
			"domain": domain,
			"rsa_key_size": 2048,
			"wildcard": wildcard,
			"provider": provider,
		}
	).insert(ignore_if_duplicate=True)
	certificate.reload()
	return certificate


def none_init(self, settings):
	pass


def fake_extract(self):
	return "a", "b", "c", "d"


@patch.object(AgentJob, "after_insert", new=Mock())
@patch.object(LetsEncrypt, "_obtain", new=Mock())
@patch.object(BaseCA, "_extract", new=fake_extract)
@patch.object(TLSCertificate, "_extract_certificate_details", new=Mock())
class TestTLSCertificate(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_renewal_of_secondary_wildcard_domains_updates_server(self):
		erpnext_domain = create_test_root_domain("erpnext.xyz")
		fc_domain = create_test_root_domain("fc.dev")
		create_test_proxy_server(  # creates n1.fc.dev by default
			"n1", domains=[{"domain": fc_domain.name}, {"domain": erpnext_domain.name}]
		)

		cert = create_test_tls_certificate(erpnext_domain.name, wildcard=True)

		with (
			patch.object(LetsEncrypt, "__init__", new=none_init),
			patch.object(ProxyServer, "setup_wildcard_hosts") as mock_setup_wildcard_hosts,
		):
			cert._obtain_certificate()
		mock_setup_wildcard_hosts.assert_called_once()

	def test_renewal_of_primary_wildcard_domains_doesnt_call_setup_wildcard_domains(self):
		erpnext_domain = create_test_root_domain("erpnext.xyz")
		fc_domain = create_test_root_domain("fc.dev")
		create_test_proxy_server("n1", domains=[{"domain": fc_domain.name}, {"domain": erpnext_domain.name}])

		cert = create_test_tls_certificate(fc_domain.name, wildcard=True)
		cert.reload()  # already created with proxy server

		with (
			patch.object(LetsEncrypt, "__init__", new=none_init),
			patch.object(TLSCertificate, "trigger_server_tls_setup_callback", new=Mock()),
			patch.object(ProxyServer, "setup_wildcard_hosts") as mock_setup_wildcard_hosts,
		):
			cert._obtain_certificate()

		mock_setup_wildcard_hosts.assert_not_called()

	def test_private_key_is_encrypted_at_rest_and_readable_via_accessor(self):
		cert = create_test_tls_certificate("enc-test.dev")
		private_key = "-----BEGIN PRIVATE KEY-----\nMIItestkeymaterial\n-----END PRIVATE KEY-----"  # pragma: allowlist secret

		cert.private_key = private_key
		cert.save(ignore_permissions=True)

		# The raw DB column must never hold the plaintext key.
		stored = frappe.db.get_value("TLS Certificate", cert.name, "private_key")
		self.assertNotEqual(stored, private_key)
		self.assertEqual(set(stored), {"*"})  # dummy mask that Password fields store

		# The accessor is the only supported way to read it back.
		cert.reload()
		self.assertEqual(cert.get_private_key(), private_key)

	def create_certificate_with_key(self, domain: str, wildcard: bool = False) -> TLSCertificate:
		certificate = create_test_tls_certificate(domain, wildcard=wildcard)
		certificate.update(
			{"private_key": "fake-key", "full_chain": "fake-full-chain", "intermediate_chain": "fake-chain"}
		)
		return certificate.save(ignore_permissions=True)

	def assert_only_the_request_has_the_key(self, job: AgentJob, get_host):
		self.assertNotIn("fake-key", frappe.db.get_value("Agent Job", job.name, "request_data"))

		with patch.object(Agent, "request", return_value={"job": 1}) as request:
			job.create_http_request()

		self.assertEqual(
			get_host(request.call_args.args[2])["certificate"],
			{"chain.pem": "fake-chain", "fullchain.pem": "fake-full-chain", "privkey.pem": "fake-key"},
		)
		self.assertNotIn("fake-key", frappe.db.get_value("Agent Job", job.name, "request_data"))

	def test_wildcard_hosts_job_sends_the_private_key_but_does_not_store_it(self):
		domain = create_test_root_domain("wildcard-key.dev")
		self.create_certificate_with_key(domain.name, wildcard=True)
		proxy = create_test_proxy_server("n1", domains=[{"domain": "fc.dev"}, {"domain": domain.name}])

		self.assert_only_the_request_has_the_key(proxy.setup_wildcard_hosts(), lambda data: data[0])

	def test_new_host_job_sends_the_private_key_but_does_not_store_it(self):
		certificate = self.create_certificate_with_key("host-key.dev")
		proxy = create_test_proxy_server("n1")
		site_domain = frappe._dict(domain="host-key.dev", site=None, tls_certificate=certificate.name)

		with patch.object(AgentJob, "_validate_links", new=Mock()):  # the Site Domain does not exist
			job = Agent(proxy.name, server_type="Proxy Server").new_host(site_domain)
			self.assert_only_the_request_has_the_key(job, lambda data: data)

	def test_patch_moves_existing_plaintext_private_key_into_encrypted_store(self):
		from frappe.utils.password import get_decrypted_password, remove_encrypted_password

		from press.patches.v0_8_0.encrypt_tls_private_keys_at_rest import execute

		cert = create_test_tls_certificate("patch-test.dev")
		private_key = "-----BEGIN PRIVATE KEY-----\nplaintextkeyfrombeforemigration\n-----END PRIVATE KEY-----"  # pragma: allowlist secret

		# Simulate the pre-migration state: plaintext sits in the column and
		# nothing is in the encrypted store.
		frappe.db.set_value("TLS Certificate", cert.name, "private_key", private_key, update_modified=False)
		remove_encrypted_password("TLS Certificate", cert.name, "private_key")

		with patch.object(frappe.db, "commit", new=Mock()):
			execute()

		stored = frappe.db.get_value("TLS Certificate", cert.name, "private_key")
		self.assertEqual(set(stored), {"*"})
		self.assertEqual(get_decrypted_password("TLS Certificate", cert.name, "private_key"), private_key)

	def test_renewal_of_primary_domain_calls_update_tls_certificates(self):
		# Use a diffferent domain to avoid any chance of
		# Reusing same non wildcard domain in tests
		# Because, in create_test_tls_certificate, we ignore certificate creation if it already exists
		create_test_root_domain("fc2.dev")
		cert = create_test_tls_certificate("fc2.dev", wildcard=True)
		create_test_proxy_server("n2", domain="fc2.dev")
		with (
			patch.object(LetsEncrypt, "__init__", new=none_init),
			patch.object(
				TLSCertificate, "trigger_server_tls_setup_callback"
			) as mock_trigger_server_tls_setup,
			patch.object(ProxyServer, "setup_wildcard_hosts", new=Mock()),
		):
			cert._obtain_certificate()
		mock_trigger_server_tls_setup.assert_called()

	@patch("press.press.doctype.site.site._change_dns_record", new=Mock())
	def test_renewal_obtains_a_new_certificate_for_a_cloudflare_proxied_custom_domain(self):
		from press.press.doctype.site.test_site import create_test_site
		from press.press.doctype.site_domain.test_site_domain import create_test_site_domain

		site = create_test_site("proxiedrenewal")
		site_domain = create_test_site_domain(site.name, "erp.proxied-renewal.com")
		frappe.db.set_value(
			"TLS Certificate",
			site_domain.tls_certificate,
			{"status": "Active", "retry_count": 0, "expires_on": frappe.utils.add_days(None, 10)},
		)

		with (
			cloudflare_proxied_dns(),
			patch.object(frappe.db, "commit", new=Mock()),
			patch.object(TLSCertificate, "_obtain_certificate") as mock_obtain_certificate,
		):
			renew_tls_certificates()

		mock_obtain_certificate.assert_called_once()
		certificate = frappe.db.get_value(
			"TLS Certificate", site_domain.tls_certificate, ["status", "retry_count", "error"], as_dict=True
		)
		self.assertEqual((certificate.status, certificate.retry_count), ("Active", 0), certificate.error)
		self.assertEqual(frappe.db.get_value("Site Domain", site_domain.name, "status"), "Active")
