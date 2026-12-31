# ip_blocklist

This role blocks known abusive networks on a server, in both directions.

`press.security.ip_blocklist.get` returns the list. It contains:

- the [Spamhaus DROP](https://www.spamhaus.org/blocklists/do-not-route-or-peer/) list
- the [ThreatBook ARTEX](https://threatbook.io/hubfs/Feeds/ARTEX.txt) list: servers with a public console of ARTEX, an AI attack tool
- the IP addresses in **Press Settings > General > Blocked IPs** and **Blocked Proxy IPs**
- Tor exits and public lists of open proxies, when **Press Settings > General > Block Tor and Public Proxies** is on. `PROXY_URLS` in `press/security/ip_blocklist.py` has the sources.

A job downloads the lists every 2 hours. When one download fails, Press keeps the last version of all lists.

The ARTEX list shows where ARTEX is installed. It does not prove that a server attacks others, so expect more false positives than from Spamhaus.

The proxy lists are public and change all the time. Expect false positives there also: a customer can use a listed address, and servers cannot connect to it. Press leaves out the networks of Cloudflare, because many sites share them.

To unblock a false positive, add a **Network Blocklist Exception**. Press removes only that IP address or network from the list. The rest of a larger blocked network stays blocked. An exception also applies to the **Blocked IPs** and the **Blocked Proxy IPs**.

Each download, and each change of these settings or the exceptions, makes a **Network Blocklist** document. The last document is the current list. Log Settings deletes documents after 30 days.

Press validates the list, and the servers load it without a check. Press leaves out each network that:

- includes a private network, the Press host, a proxy, a bastion or a Fail2Ban ignored IP address
- is wider than `/12` (IPv4) or `/24` (IPv6)

## On the server

`ip-blocklist.timer` starts `/usr/local/sbin/ip-blocklist` at boot and every 5 to 6 minutes. The script loads the list into its own nftables table, `inet ip_blocklist`. It does not use `iptables` or `ufw`, and does not change the rules of Docker.

- Incoming packets are dropped before Docker redirects them, so published ports are covered.
- Outgoing connections are rejected, from the server and from its containers. The kernel log shows them as `ip-blocklist-out:`.
- When an update fails, the server keeps the last list. The blocks expire 24 hours after the last successful update.
- nft 0.9.3 (Ubuntu 20.04) refuses a list in which a loaded network changed its size, for example from `/31` to `/32`. The script then deletes the sets and loads the list again. For that moment, the server blocks nothing.

The endpoint needs no login, so anyone can read the list, also the **Blocked IPs** and the **Blocked Proxy IPs**.

## On Cloudflare

Hosts behind the Cloudflare proxy, such as `cloud.frappe.io`, get their traffic from Cloudflare IP addresses. The nftables rules do not see the client there, so Cloudflare must block it.

Each new **Network Blocklist** replaces the items of the Cloudflare IP list in **Press Settings > Cloudflare**. A WAF custom rule of the zone blocks the list: `ip.src in $press_ip_blocklist`. Press does not make the list or the rule.

Cloudflare does not get the proxy lists and the **Blocked Proxy IPs**. All lists of an account together can have 10,000 items, or 500,000 with an Enterprise plan.

- Put the rule before each rule that skips the other custom rules. A request that matches such a rule is not blocked.
- When Cloudflare rejects an update, it keeps the last list, and the Error Log shows the error. Cloudflare runs one update at a time, so two changes within a few seconds can cause this. The next list, at most 2 hours later, repairs it.
- Cloudflare applies an update in the background. Press does not check the result.
- The blocks do not expire.

## Use

Use **Setup IP Blocklist** and **Remove IP Blocklist** on the server form. The setup playbooks of the servers do not include this role.

```bash
systemctl status ip-blocklist.service               # last update. The timer stays active when updates fail
nft list counters table inet ip_blocklist           # blocked packets
nft get element inet ip_blocklist networks4 '{ 203.0.113.7 }'
nft delete table inet ip_blocklist                  # unblock all until the next update
```
