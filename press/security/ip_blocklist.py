import ipaddress
import json
import socket
from urllib.parse import urlsplit

import frappe
import requests
from frappe.utils import cstr, get_url
from frappe.utils.caching import redis_cache

from press.security import fail2ban

Network = ipaddress.IPv4Network | ipaddress.IPv6Network

SPAMHAUS_URLS = (
	"https://www.spamhaus.org/drop/drop_v4.json",
	"https://www.spamhaus.org/drop/drop_v6.json",
)
# Servers with a public console of ARTEX, an AI attack tool. ThreatBook updates the list daily.
ARTEX_URL = "https://threatbook.io/hubfs/Feeds/ARTEX.txt"
# Tor exits and open proxies. Together they do not fit in a Cloudflare list, so only servers get them.
PROXY_URLS = (
	"https://check.torproject.org/torbulkexitlist",
	"https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/all/data.txt",
	"https://raw.githubusercontent.com/databay-labs/free-proxy-list/master/http.txt",
	"https://raw.githubusercontent.com/firehol/blocklist-ipsets/master/sslproxies_7d.ipset",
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
# Many sites and WARP users share these addresses, and some proxy lists include them.
# From https://www.cloudflare.com/ips/, and 104.28.0.0/16 for WARP.
CLOUDFLARE_NETWORKS = (
	"173.245.48.0/20",
	"103.21.244.0/22",
	"103.22.200.0/22",
	"103.31.4.0/22",
	"141.101.64.0/18",
	"108.162.192.0/18",
	"190.93.240.0/20",
	"188.114.96.0/20",
	"197.234.240.0/22",
	"198.41.128.0/17",
	"162.158.0.0/15",
	"104.16.0.0/13",
	"104.24.0.0/14",
	"104.28.0.0/16",
	"172.64.0.0/13",
	"131.0.72.0/22",
	"2400:cb00::/32",
	"2606:4700::/32",
	"2803:f800::/32",
	"2405:b500::/32",
	"2405:8100::/32",
	"2a06:98c0::/29",
	"2c0f:f248::/32",
)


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
	# Spamhaus is last, so that a retry after another download fails does not download it again
	artex = fetch_artex()
	proxies = fetch_proxies() if blocks_public_proxies() else []
	spamhaus = [network for url in SPAMHAUS_URLS for network in fetch_spamhaus(url)]
	create("\n".join(spamhaus), "\n".join(artex), "\n".join(proxies))


def rebuild():
	"""Apply a change of the Blocked IPs or the exceptions without a download."""
	downloaded = last(["spamhaus_networks", "artex_networks", "proxy_networks"])
	if downloaded is not None:
		create(*downloaded)


def create(spamhaus: str, artex: str | None, proxies: str | None = None):
	frappe.get_doc(
		doctype="Network Blocklist",
		spamhaus_networks=spamhaus,
		artex_networks=artex,
		proxy_networks=proxies,
	).insert(ignore_permissions=True)


def last(field: str | list[str]):
	return frappe.db.get_value("Network Blocklist", {}, field, order_by="creation desc")


def server_networks(downloaded: list[str], proxies: list[str]) -> list[str]:
	public_proxies = proxies if blocks_public_proxies() else []
	return blockable_networks(
		[*downloaded, *public_proxies, *own_ips("blocked_ips"), *own_ips("blocked_proxy_ips")]
	)


def cloudflare_networks() -> list[str]:
	"""The last list without the proxies. The limit of Cloudflare is 10,000 items for all lists of an account."""
	spamhaus, artex = last(["spamhaus_networks", "artex_networks"])
	return blockable_networks([*cstr(spamhaus).split(), *cstr(artex).split(), *own_ips("blocked_ips")])


def blockable_networks(values: list[str]) -> list[str]:
	protected = protected_networks()
	networks = [network for network in parse(values) if is_blockable(network, protected)]
	return [str(network) for network in merge(exclude(networks, exceptions()))]


def fetch_spamhaus(url: str) -> list[str]:
	response = requests.get(url, timeout=30)
	response.raise_for_status()
	*records, metadata = [json.loads(line) for line in response.text.splitlines()]
	if metadata.get("records") != len(records):
		frappe.throw(f"{url} is incomplete")
	return [str(network) for network in parse([record["cidr"] for record in records])]


def fetch_artex() -> list[str]:
	"""Each line is ip:port. The port is only the console, so block the whole IP."""
	response = requests.get(ARTEX_URL, timeout=30)
	response.raise_for_status()
	endpoints = [line for line in response.text.splitlines() if line and not line.startswith("#")]
	if not endpoints:
		frappe.throw(f"{ARTEX_URL} is empty. Check if ThreatBook moved the list, then change ARTEX_URL.")
	ips = dict.fromkeys(endpoint.rpartition(":")[0] for endpoint in endpoints)
	return [str(ipaddress.ip_network(ipaddress.ip_address(ip))) for ip in ips]


def fetch_proxies() -> list[str]:
	shared = parse(list(CLOUDFLARE_NETWORKS))
	networks = dict.fromkeys(network for url in PROXY_URLS for network in fetch_proxy_list(url))
	return [str(network) for network in networks if not any(overlaps(network, other) for other in shared)]


def fetch_proxy_list(url: str) -> list[Network]:
	"""Skips invalid lines. Anyone can add to these lists, and one line must not stop the other downloads."""
	response = requests.get(url, timeout=30)
	response.raise_for_status()
	networks = [network for line in response.text.splitlines() if (network := parse_proxy(line))]
	if not networks:
		frappe.throw(f"{url} has no IP addresses. Check if the list moved, then change PROXY_URLS.")
	return networks


def parse_proxy(line: str) -> Network | None:
	"""An IP or a network up to /24, with or without a scheme and a port."""
	try:
		network = ipaddress.IPv4Network(line.rpartition("://")[2].partition(":")[0])
	except ValueError:
		return None
	return network if network.prefixlen >= 24 else None


def blocks_public_proxies() -> bool:
	return bool(frappe.db.get_single_value("Press Settings", "block_public_proxies"))


def own_ips(field: str) -> list[str]:
	return fail2ban.parse_ips(frappe.db.get_single_value("Press Settings", field))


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


def validate_ips(value, label: str):
	fail2ban.validate_ips(value, label=label)
	protected = protected_networks()
	for network in parse(fail2ban.parse_ips(value)):
		if not is_blockable(network, protected):
			frappe.throw(
				f"{network} in {label} is too wide, or includes a private network, Press, a proxy or a bastion."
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
