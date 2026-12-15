# Copyright (c) 2026, Frappe and Contributors
# See license.txt
"""Proxy nginx access log lines of one site, read from the log server."""

from __future__ import annotations

from typing import Final

import frappe
from frappe.utils import convert_utc_to_timezone, get_datetime

from press.access.actions import SiteActions
from press.access.decorators import check_action
from press.api.analytics import parse_iso_datetime
from press.api.log_histogram import histogram_aggregation, log_server_client, time_range, to_histogram
from press.api.site import protected
from press.guards import site
from press.mcp.whitelist import mcp_whitelist

LIMIT: Final[int] = 200
MINIMUM_STATUS: Final[dict[str, int]] = {"All": 0, "Errors (4xx, 5xx)": 400, "Server Errors (5xx)": 500}
STATUS_FIELD: Final[str] = "http.response.status_code"
# No url.query: login and password reset links carry keys in it
FIELDS: Final[list[str]] = [
	"@timestamp",
	"http.request.method",
	"url.path",
	STATUS_FIELD,
	"http.request.duration",
	"source.ip",
]


@mcp_whitelist()
@frappe.whitelist()
@protected("Site")
@site.feature("monitor_access", site_key="name")
def get(name: str, timezone: str, start: str, end: str, status: str = "All") -> dict:
	"""Site: the latest NGINX access log lines and a status code histogram. Use it for 502 and 504 errors. Needs monitor access on the plan.

	Args:
		name: The site's name, such as "example.frappe.cloud".
		timezone: An IANA time zone for the returned dates, such as "Asia/Kolkata".
		start: Start of the window, ISO 8601, such as "2026-12-07T05:00:00Z".
		end: End of the window, ISO 8601.
		status: "All", "Errors (4xx, 5xx)" or "Server Errors (5xx)".
	"""
	check_action("Site", name, SiteActions.DevTools)
	start_time, end_time = parse_iso_datetime(start), parse_iso_datetime(end)
	query = site_query(name)
	query["bool"]["filter"] += [
		time_range(start_time, end_time),
		{"range": {STATUS_FIELD: {"gte": MINIMUM_STATUS[status]}}},
	]
	response = log_server_client().search(
		index="filebeat-*",
		query=query,
		sort=[{"@timestamp": "desc"}],
		size=LIMIT,
		source=FIELDS,
		aggs={"histogram": histogram_aggregation(start_time, end_time, timezone, STATUS_FIELD)},
	)
	return {
		"rows": [to_row(hit["_source"], timezone) for hit in response["hits"]["hits"]],
		"histogram": to_histogram(response["aggregations"]["histogram"]["buckets"]),
	}


def site_query(site_name: str) -> dict:
	"""Match the lines of this site on its proxy, and never the lines of a neighbor site."""
	server = frappe.db.get_value("Site", site_name, "server")
	proxy = frappe.db.get_value("Server", server, "proxy_server")
	domains = {site_name, *frappe.get_all("Site Domain", {"site": site_name}, pluck="domain")}
	return {
		"bool": {
			"filter": [{"term": {"agent.name": proxy}}],
			"should": [{"term": {"http.request.site": domain}} for domain in sorted(domains)],
			"minimum_should_match": 1,
		}
	}


def to_row(source: dict, timezone: str) -> dict:
	http = source.get("http", {})
	timestamp = get_datetime(source["@timestamp"]).replace(tzinfo=None)
	return {
		"timestamp": convert_utc_to_timezone(timestamp, timezone),
		"method": http.get("request", {}).get("method"),
		"path": source.get("url", {}).get("path"),
		"status": http.get("response", {}).get("status_code"),
		"duration": http.get("request", {}).get("duration"),
		"ip": source.get("source", {}).get("ip"),
	}
