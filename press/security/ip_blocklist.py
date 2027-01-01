import ipaddress
import json
import socket
from urllib.parse import urlsplit

import frappe
import requests
from frappe.utils import get_url
from frappe.utils.caching import redis_cache

from press.security import fail2ban

Network = ipaddress.IPv4Network | ipaddress.IPv6Network

SPAMHAUS_URLS = (
	"https://www.spamhaus.org/drop/drop_v4.json",
	"https://www.spamhaus.org/drop/drop_v6.json",
)
# Servers with a public console of ARTEX, an AI attack tool. ThreatBook updates the list daily.
ARTEX_URL = "https://threatbook.io/hubfs/Feeds/ARTEX.txt"
# Attackers that use ARTEX, and /24 networks with many ARTEX consoles
DEFENSIVE_NETWORKS_URL = (
	"https://raw.githubusercontent.com/Defensive-Networks/ARTEX_IOC_FEED/main/firewall/ip_block_all.txt"
)

RESERVED_NETWORKS = (
	"0.0.0.0/8",
	"10.0.0.0/8",
	"100.64.0.0/10",
	"127.0.0.0/8",
	"169.254.0.0/16",
	"172.16.0.0/12",
	"192.168.0.0/16",
	"::1/128",
	"fc00::/7",
	"fe80::/10",
)
WIDEST_PREFIX = {4: 12, 6: 24}


@frappe.whitelist(allow_guest=True, methods=["GET"])
@redis_cache(ttl=60)
def get() -> list[str]:
	"""Servers load this list without a check. Network Blocklist validates it."""
	networks = last("networks")
	if networks is None:
		frappe.throw("The IP blocklist is not ready. Run press.security.ip_blocklist.refresh.")
	return (networks or "").split()


def refresh():
	"""Spamhaus allows one download an hour, so only a scheduled job calls this."""
	artex = fetch_artex()  # First, so that a retry after it fails does not download Spamhaus again
	spamhaus = [network for url in SPAMHAUS_URLS for network in fetch_spamhaus(url)]
	create("\n".join(spamhaus), "\n".join(artex))


def rebuild():
	"""Apply a change of the Blocked IPs or the exceptions without a download."""
	downloaded = last(["spamhaus_networks", "artex_networks"])
	if downloaded is not None:
		create(*downloaded)


def create(spamhaus: str, artex: str | None):
	frappe.get_doc(doctype="Network Blocklist", spamhaus_networks=spamhaus, artex_networks=artex).insert(
		ignore_permissions=True
	)


def last(field: str | list[str]):
	return frappe.db.get_value("Network Blocklist", {}, field, order_by="creation desc")


def blockable_networks(downloaded: list[str]) -> list[str]:
	protected = protected_networks()
	networks = [network for network in parse([*downloaded, *own_ips()]) if is_blockable(network, protected)]
	return [str(network) for network in merge(exclude(networks, exceptions()))]


def fetch_spamhaus(url: str) -> list[str]:
	response = requests.get(url, timeout=30)
	response.raise_for_status()
	*records, metadata = [json.loads(line) for line in response.text.splitlines()]
	if metadata.get("records") != len(records):
		frappe.throw(f"{url} is incomplete")
	return [str(network) for network in parse([record["cidr"] for record in records])]


def fetch_artex() -> list[str]:
	"""Each ThreatBook line is ip:port. The port is only the console, so block the whole IP."""
	ips = [ipaddress.ip_address(line.rpartition(":")[0]) for line in fetch_lines(ARTEX_URL)]
	networks = [ipaddress.ip_network(value) for value in [*ips, *fetch_lines(DEFENSIVE_NETWORKS_URL)]]
	return [str(network) for network in dict.fromkeys(networks)]


def fetch_lines(url: str) -> list[str]:
	response = requests.get(url, timeout=30)
	response.raise_for_status()
	lines = [line for line in response.text.splitlines() if line and not line.startswith("#")]
	if not lines:
		frappe.throw(f"{url} is empty. Check if the list moved, then change its URL in ip_blocklist.py.")
	return lines


def own_ips() -> list[str]:
	return fail2ban.parse_ips(frappe.db.get_single_value("Press Settings", "blocked_ips"))


def exceptions() -> list[Network]:
	return parse(frappe.get_all("Network Blocklist Exception", pluck="network"))


def protected_networks() -> list[Network]:
	production_ips = fail2ban.parse_ips(frappe.db.get_single_value("Press Settings", "production_server_ip"))
	if not production_ips:
		frappe.throw("The IP blocklist could block Press. Set Production Server IPs in Press Settings.")
	return parse([*RESERVED_NETWORKS, *production_ips, *press_host_ips(), *fail2ban.ignore_ips().split()])


def press_host_ips() -> set[str]:
	"""IPs that servers fetch the list from. A server that blocks them cannot get a corrected list."""
	return {str(info[4][0]) for info in socket.getaddrinfo(urlsplit(get_url()).hostname, None)}


def is_blockable(network: Network, protected: list[Network]) -> bool:
	return not is_too_wide(network) and not any(overlaps(network, other) for other in protected)


def is_too_wide(network: Network) -> bool:
	return network.prefixlen < WIDEST_PREFIX[network.version]


def overlaps(network: Network, other: Network) -> bool:
	return network.version == other.version and network.overlaps(other)


def validate_ips(value):
	fail2ban.validate_ips(value, label="Blocked IPs")
	protected = protected_networks()
	for network in parse(fail2ban.parse_ips(value)):
		if not is_blockable(network, protected):
			frappe.throw(
				f"{network} in Blocked IPs is too wide, or includes a private network, Press, a proxy or a bastion."
			)


def exclude(networks: list[Network], exceptions: list[Network]) -> list[Network]:
	for exception in exceptions:
		networks = [rest for network in networks for rest in cut(network, exception)]
	return networks


def cut(network: Network, exception: Network) -> list[Network]:
	"""The parts of the network outside the exception. They stay blocked."""
	if not overlaps(network, exception):
		return [network]
	if network.prefixlen >= exception.prefixlen:
		return []
	return list(network.address_exclude(exception))  # type: ignore[arg-type]


def merge(networks: list[Network]) -> list[Network]:
	"""nft refuses networks that overlap."""
	ipv4 = [network for network in networks if isinstance(network, ipaddress.IPv4Network)]
	ipv6 = [network for network in networks if isinstance(network, ipaddress.IPv6Network)]
	return [*ipaddress.collapse_addresses(ipv4), *ipaddress.collapse_addresses(ipv6)]


def parse(values: list[str]) -> list[Network]:
	return [ipaddress.ip_network(value, strict=False) for value in values]
