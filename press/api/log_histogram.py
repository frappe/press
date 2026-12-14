# Copyright (c) 2026, Frappe and Contributors
# See license.txt
"""Request histograms for the site log reports, read from the log server."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import frappe
from elasticsearch import Elasticsearch
from frappe.utils.password import get_decrypted_password

from press.api.analytics import auto_timespan_timegrain, parse_iso_datetime
from press.api.site import protected
from press.guards import site
from press.mcp.whitelist import mcp_whitelist

if TYPE_CHECKING:
	from datetime import datetime

STATUS_CLASSES: Final[list[dict]] = [
	{"key": "2xx, 3xx", "to": 400},
	{"key": "4xx", "from": 400, "to": 500},
	{"key": "5xx", "from": 500},
]


@mcp_whitelist()
@frappe.whitelist()
@protected("Site")
@site.feature("monitor_access", site_key="name")
def request_logs(name: str, timezone: str, start: str, end: str) -> dict:
	"""Site: Frappe requests per time bucket and HTTP status code. Needs monitor access on the plan.

	Args:
		name: The site's name, such as "example.frappe.cloud".
		timezone: An IANA time zone for the returned dates, such as "Asia/Kolkata".
		start: Start of the window, ISO 8601, such as "2026-12-07T05:00:00Z".
		end: End of the window, ISO 8601.
	"""
	start_time, end_time = parse_iso_datetime(start), parse_iso_datetime(end)
	query = {
		"bool": {
			"filter": [
				{"term": {"json.transaction_type": "request"}},
				{"term": {"json.site": name}},
				time_range(start_time, end_time),
			],
			"must_not": [{"term": {"json.request.path": "/api/method/ping"}}],
		}
	}
	aggregation = histogram_aggregation(start_time, end_time, timezone, "json.request.status_code")
	response = log_server_client().search(
		index="filebeat-*", query=query, size=0, aggs={"histogram": aggregation}
	)
	return to_histogram(response["aggregations"]["histogram"]["buckets"])


def time_range(start: datetime, end: datetime) -> dict:
	return {"range": {"@timestamp": {"gte": start.isoformat(), "lte": end.isoformat()}}}


def histogram_aggregation(start: datetime, end: datetime, timezone: str, status_field: str) -> dict:
	"""Request counts in about 60 buckets, split by status class, labelled in the viewer's timezone."""
	_, interval = auto_timespan_timegrain(start, end)
	return {
		"date_histogram": {
			"field": "@timestamp",
			"fixed_interval": f"{max(interval, 1)}s",
			"time_zone": timezone,
			"format": "yyyy-MM-dd HH:mm:ss",
			"min_doc_count": 0,
			# Epoch millis: Elasticsearch parses string bounds with `format` above, and ISO fails
			"extended_bounds": {"min": int(start.timestamp() * 1000), "max": int(end.timestamp() * 1000)},
		},
		"aggs": {"status": {"range": {"field": status_field, "ranges": STATUS_CLASSES}}},
	}


def to_histogram(buckets: list[dict]) -> dict:
	"""Shape the buckets for the dashboard BarChart: one stacked dataset per status class."""
	return {
		"labels": [bucket["key_as_string"] for bucket in buckets],
		"datasets": [
			{
				"path": status_class["key"],
				"stack": "status",
				"values": [bucket["status"]["buckets"][index]["doc_count"] for bucket in buckets],
			}
			for index, status_class in enumerate(STATUS_CLASSES)
		],
	}


def log_server_client() -> Elasticsearch:
	log_server = frappe.db.get_single_value("Press Settings", "log_server")
	password = get_decrypted_password("Log Server", log_server, "kibana_password")
	return Elasticsearch(
		f"https://{log_server}/elasticsearch", basic_auth=("frappe", password), request_timeout=30
	)
