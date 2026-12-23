# ip_blocklist

This role blocks known abusive networks on a server, in both directions.

`press.security.ip_blocklist.get` returns the list. It contains:

- the [Spamhaus DROP](https://www.spamhaus.org/blocklists/do-not-route-or-peer/) list
- the [ThreatBook ARTEX](https://threatbook.io/hubfs/Feeds/ARTEX.txt) list: servers with a public console of ARTEX, an AI attack tool
- the IP addresses in **Press Settings > General > Blocked IPs**

A job downloads both lists every 2 hours. When one download fails, Press keeps the last version of both lists.

The ARTEX list shows where ARTEX is installed. It does not prove that a server attacks others, so expect more false positives than from Spamhaus.

To unblock a false positive, add a **Network Blocklist Exception**. Press removes only that IP address or network from the list. The rest of a larger blocked network stays blocked. An exception also applies to the **Blocked IPs**.

Each download, and each change of the **Blocked IPs** or the exceptions, makes a **Network Blocklist** document. The last document is the current list. Log Settings deletes documents after 30 days.

Press validates the list, and the servers load it without a check. Press leaves out each network that:

- includes a private network, the Press host, a proxy, a bastion or a Fail2Ban ignored IP address
- is wider than `/12` (IPv4) or `/24` (IPv6)

## On the server

`ip-blocklist.timer` starts `/usr/local/sbin/ip-blocklist` at boot and every 5 to 6 minutes. The script loads the list into its own nftables table, `inet ip_blocklist`. It does not use `iptables` or `ufw`, and does not change the rules of Docker.

- Incoming packets are dropped before Docker redirects them, so published ports are covered.
- Outgoing connections are rejected, from the server and from its containers. The kernel log shows them as `ip-blocklist-out:`.
- When an update fails, the server keeps the last list. The blocks expire 24 hours after the last successful update.

The endpoint needs no login, so anyone can read the list, also the **Blocked IPs**.

## Use

Use **Setup IP Blocklist** and **Remove IP Blocklist** on the server form. The setup playbooks of the servers do not include this role.

```bash
systemctl status ip-blocklist.service               # last update
nft list counters table inet ip_blocklist           # blocked packets
nft get element inet ip_blocklist networks4 '{ 203.0.113.7 }'
nft delete table inet ip_blocklist                  # unblock all until the next update
```
