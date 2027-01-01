# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from contextlib import contextmanager
from unittest.mock import MagicMock, Mock, patch

from dns.rdatatype import AAAA, A
from dns.resolver import NoAnswer, Resolver
from frappe.tests.utils import FrappeTestCase

from press.exceptions import AAAARecordExists
from press.utils.dns import _change_dns_record, check_dns_cname, check_dns_cname_a


def dns_answer(*values):
	answer = MagicMock()
	answer.__len__.return_value = len(values)
	answer.__iter__.side_effect = lambda: iter([Mock(to_text=Mock(return_value=v)) for v in values])
	answer.__getitem__.side_effect = lambda i: Mock(to_text=Mock(return_value=values[i]))
	answer.rrset.to_text.return_value = "\n".join(values)
	return answer


@contextmanager
def cloudflare_proxied_dns():
	"""Resolve every domain the way Cloudflare's proxy does: two A and two AAAA anycast records."""
	records = {
		A: dns_answer("104.21.0.1", "172.67.0.1"),
		AAAA: dns_answer("2606:4700:3030::1", "2606:4700:3031::1"),
	}

	def query(self, domain, rdtype):
		if rdtype in records:
			return records[rdtype]
		raise NoAnswer

	with (
		patch.object(Resolver, "query", new=query),
		patch("press.utils.dns.requests.head", return_value=Mock(headers={"server": "cloudflare"})),
	):
		yield


def route53_client(existing_records=()):
	client = Mock()
	client.list_hosted_zones_by_name.return_value = {
		"HostedZones": [{"Name": "fc.dev.", "Id": "/hostedzone/ZONE"}]
	}
	client.list_resource_record_sets.return_value = {"ResourceRecordSets": list(existing_records)}
	return client


def root_domain():
	domain = Mock(generic_dns_provider=False, aws_region="ap-south-1")
	domain.name = "fc.dev"  # Mock(name=...) names the mock, it doesn't set the attribute
	return domain


def cname(target, ttl):
	return {"Name": "site.fc.dev.", "Type": "CNAME", "TTL": ttl, "ResourceRecords": [{"Value": target}]}


def sent_record(client):
	return client.change_resource_record_sets.call_args.kwargs["ChangeBatch"]["Changes"][0][
		"ResourceRecordSet"
	]


class TestChangeDNSRecord(FrappeTestCase):
	def change(self, client, method, target):
		with patch("press.utils.dns.boto3.client", return_value=client):
			_change_dns_record(method, root_domain(), target, record_name="site.fc.dev")

	def test_dns_record_upsert_sends_ttl_600(self):
		client = route53_client()
		self.change(client, "UPSERT", "n2.fc.dev")
		self.assertEqual(sent_record(client)["TTL"], 600)

	def test_dns_record_delete_sends_the_ttl_route53_has_for_an_older_record(self):
		client = route53_client([cname("n1.fc.dev", 900)])
		self.change(client, "DELETE", "n1.fc.dev")
		self.assertEqual(sent_record(client), cname("n1.fc.dev", 900))

	def test_dns_record_delete_does_not_take_a_record_pointing_at_another_proxy(self):
		client = route53_client([cname("n3.fc.dev", 900)])
		self.change(client, "DELETE", "n1.fc.dev")
		self.assertEqual(sent_record(client)["ResourceRecords"], [{"Value": "n1.fc.dev"}])
		self.assertEqual(sent_record(client)["TTL"], 600)


class TestCheckDNS(FrappeTestCase):
	def test_cname_check_matches_with_the_installed_dnspython_resolver(self):
		answer = MagicMock()
		answer.__len__.return_value = 1
		answer[0].to_text.return_value = "site.fc.dev."
		with patch.object(Resolver, "query", return_value=answer):  # patch the real class, no mock attributes
			result = check_dns_cname("site.fc.dev", "custom.example.com")
		self.assertTrue(result["matched"], result["answer"])

	def test_renewal_dns_check_passes_for_a_cloudflare_proxied_domain(self):
		with cloudflare_proxied_dns():
			result = check_dns_cname_a("site.fc.dev", "erp.example.com", ignore_proxying=True)
		self.assertTrue(result["matched"])

	def test_verification_dns_check_still_rejects_the_aaaa_records_of_a_proxied_domain(self):
		with cloudflare_proxied_dns(), self.assertRaisesRegex(AAAARecordExists, "has an AAAA record"):
			check_dns_cname_a("site.fc.dev", "erp.example.com")
