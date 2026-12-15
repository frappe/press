# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and Contributors
# For license information, please see license.txt

from __future__ import annotations

import math
from contextlib import suppress
from datetime import datetime, timedelta
from enum import Enum
from typing import TYPE_CHECKING, Any, ClassVar, Final, TypedDict, cast

import frappe
import frappe.utils
import requests
from elasticsearch import Elasticsearch
from elasticsearch_dsl import A, Search
from frappe import auth
from frappe.query_builder import CustomFunction
from frappe.query_builder.functions import Count, DateFormat
from frappe.utils import (
	convert_utc_to_timezone,
	flt,
	get_datetime,
	get_system_timezone,
)
from frappe.utils.caching import redis_cache
from frappe.utils.password import get_decrypted_password
from pytz import timezone as pytz_timezone

from press.access.actions import SiteActions
from press.access.decorators import check_action
from press.agent import Agent
from press.api.site import protected
from press.guards import site
from press.mcp.whitelist import mcp_whitelist
from press.press.doctype.site_plan.site_plan import get_plan_config
from press.press.report.binary_log_browser.binary_log_browser import (
	get_data as get_binary_log_data,
)
from press.press.report.mariadb_slow_queries.mariadb_slow_queries import (
	execute,
	normalize_query,
)
from press.utils.sql import format_sql

if TYPE_CHECKING:
	from collections.abc import Callable

	from elasticsearch_dsl.response import AggResponse
	from elasticsearch_dsl.response.aggs import FieldBucket, FieldBucketData

	from press.press.doctype.press_settings.press_settings import PressSettings
	from press.press.doctype.site.site import Site

	class Dataset(TypedDict):
		"""Single element of list of Datasets returned for stacked histogram chart"""

		path: str
		values: list[float | int | None]  # List of values for each timestamp [43.0, 0, 0...]
		stack: str

	class HistBucket(FieldBucket):
		key_as_string: str
		avg_of_duration: AggResponse
		sum_of_duration: AggResponse
		doc_count: int
		key: int

	class HistogramOfMethod(FieldBucketData):
		buckets: list[HistBucket]

	class PathBucket(FieldBucket):
		key: str
		histogram_of_method: HistogramOfMethod

	class MetricType(TypedDict):
		date: str
		value: float


class PrometheusMetric(TypedDict):
	name: str


class PrometheusResult(TypedDict):
	metric: PrometheusMetric
	values: list[tuple[float, str]]


class PrometheusData(TypedDict):
	result: list[PrometheusResult]


class PrometheusResponse(TypedDict):
	data: PrometheusData


class UsagePoint(TypedDict):
	date: datetime
	count: float
	duration: float
	max: float


class RequestLogData(TypedDict, total=False):
	timestamp: str | datetime | None
	request: dict[str, Any]
	state: str
	query: str


class ResourceType(Enum):
	SITE = "site"
	SERVER = "server"


class AggType(Enum):
	COUNT = "count"
	DURATION = "duration"
	AVERAGE_DURATION = "average_duration"


TIMESPAN_TIMEGRAIN_MAP: Final[dict[str, tuple[int, int]]] = {
	"1h": (60 * 60, 2 * 60),
	"6h": (6 * 60 * 60, 5 * 60),
	"24h": (24 * 60 * 60, 30 * 60),
	"3d": (3 * 24 * 60 * 60, 60 * 60),
	"7d": (7 * 24 * 60 * 60, 2 * 60 * 60),
	"15d": (15 * 24 * 60 * 60, 3 * 60 * 60),
}

MAX_NO_OF_PATHS: Final[int] = 10
MAX_QUERIES: Final[int] = 25
MAX_MAX_NO_OF_PATHS: Final[int] = 50

# Elasticsearch groups slow queries by their raw text, and literals split one query
# into many. Oversample, so that the top-N after normalization is not a set of duplicates.
NORMALIZED_OVERSAMPLE: Final[int] = 10

Week = CustomFunction("WEEK", ["date"])

NICE_STEPS = [
	1,
	2,
	5,
	10,
	15,
	30,  # seconds
	60,
	90,
	120,
	300,
	600,
	900,
	1800,  # minutes: 1m,1.5m,2m,5m,10m,15m,30m
	3600,
	7200,
	14400,
	28800,
	43200,  # hours: 1h,2h,4h,8h,12h
	86400,
	604800,  # days, week
]


def auto_timespan_timegrain(start: datetime, end: datetime, target_points: int = 60):
	if end < start:
		raise ValueError("end must be >= start")

	total_seconds = int((end - start).total_seconds())

	if total_seconds <= 0:
		return (total_seconds, 0)

	no_of_intervals = max(1, target_points - 1)

	raw_interval = math.ceil(total_seconds / no_of_intervals)

	interval = next((step for step in NICE_STEPS if step >= raw_interval), raw_interval)

	return (total_seconds, interval)


# All metrics relevant to the server charts (node_exporter, mariadb_exporter, ...)
# are scraped every 60s, see press/playbooks/roles/prometheus/templates/prometheus.yml
PROMETHEUS_SCRAPE_INTERVAL: Final[int] = 60


def prometheus_timegrain(start: datetime, end: datetime, max_points: int = 500) -> int:
	"""Step for a Prometheus range query, computed the way Grafana does.

	Grafana sizes the step by the panel width in pixels (one point per pixel)
	and never goes below the scrape interval. With only 60 points a 15 day
	range gets an 8 hour step, and the rate() window that follows the step
	averages every spike away. 500 points is about the width of a chart card.
	"""
	_, timegrain = auto_timespan_timegrain(start, end, max_points)
	return max(timegrain, PROMETHEUS_SCRAPE_INTERVAL)


def get_rate_interval(timegrain: int, scrape_interval: int = PROMETHEUS_SCRAPE_INTERVAL) -> int:
	"""Lookback window to use inside rate()/increase() for range queries.

	Prometheus' rate()/increase() need at least two samples within their window
	to return a value. When the window is smaller than ~2x the scrape interval it
	intermittently sees a single sample (depending on how the step grid aligns
	with the scrape grid), so Prometheus returns no value for those steps. The
	charts render the resulting gaps as spikes down to zero.

	The step (timegrain) controls the chart resolution; this controls the rate()
	window. Keeping them separate and ensuring the window always spans several
	scrapes removes the gaps. This mirrors Grafana's ``$__rate_interval``.
	"""
	if timegrain <= 0:
		return scrape_interval * 4
	return max(timegrain + scrape_interval, scrape_interval * 4)


SLOW_QUERY_LINES = 1000
DEADLOCK_LOGS = 500


def parse_iso_datetime(value: str | datetime) -> datetime:
	if isinstance(value, datetime):
		return value
	return datetime.fromisoformat(value.replace("Z", "+00:00"))


class StackedGroupByChart:
	search: Search
	to_s_divisor: float = 1e6
	normalize_slow_logs: bool = False
	group_by_field: str

	def __init__(
		self,
		name: str,
		agg_type: AggType,
		timezone: str,
		start: datetime,
		end: datetime,
		timespan: int,
		timegrain: int,
		resource_type: ResourceType,
		max_no_of_paths: int = MAX_NO_OF_PATHS,
	):
		self.log_server = frappe.db.get_single_value("Press Settings", "log_server")
		if not self.log_server:
			return

		self.url = f"https://{self.log_server}/elasticsearch"
		self.password = str(get_decrypted_password("Log Server", self.log_server, "kibana_password"))

		self.name = name
		self.agg_type = agg_type
		self.resource_type = resource_type
		self.timezone = timezone
		self.timespan = timespan
		self.start = start
		self.end = end
		self.timegrain = timegrain
		self.max_no_of_paths = min(max_no_of_paths, MAX_MAX_NO_OF_PATHS)

		self.setup_search_filters()
		self.setup_search_aggs()

	def setup_search_filters(self):
		es = Elasticsearch(self.url, basic_auth=("frappe", self.password), request_timeout=120)
		self.start = get_rounded_boundary(self.start, self.timegrain)
		self.end = get_rounded_boundary(self.end, self.timegrain)

		self.search = (
			Search(using=es, index="filebeat-*")
			.filter(
				"range",
				**{
					"@timestamp": {
						"gte": int(self.start.timestamp() * 1000),
						"lte": int(self.end.timestamp() * 1000),
					}
				},
			)
			.extra(size=0)
		)

	def setup_search_aggs(self):
		if not self.group_by_field:
			frappe.throw(
				"No group-by field was set for this aggregation. Please choose a field to group by before running the query."
			)
		if AggType(self.agg_type) is AggType.COUNT:
			self.search.aggs.bucket(
				"method_path",
				"terms",
				field=self.group_by_field,
				size=self.terms_size,
				order={"path_count": "desc"},
			).bucket("histogram_of_method", self.histogram_of_method())
			self.search.aggs["method_path"].bucket("path_count", self.count_of_values())

		elif AggType(self.agg_type) is AggType.DURATION:
			self.search.aggs.bucket(
				"method_path",
				"terms",
				field=self.group_by_field,
				size=self.terms_size,
				order={"outside_sum": "desc"},
			).bucket("histogram_of_method", self.histogram_of_method()).bucket(
				"sum_of_duration", self.sum_of_duration()
			)
			self.search.aggs["method_path"].bucket("outside_sum", self.sum_of_duration())  # for sorting

		elif AggType(self.agg_type) is AggType.AVERAGE_DURATION:
			self.search.aggs.bucket(
				"method_path",
				"terms",
				field=self.group_by_field,
				size=self.terms_size,
				order={"outside_avg": "desc"},
			).bucket("histogram_of_method", self.histogram_of_method()).bucket(
				"avg_of_duration", self.avg_of_duration()
			)
			self.search.aggs["method_path"].bucket("outside_avg", self.avg_of_duration())

	@property
	def terms_size(self) -> int:
		return self.max_no_of_paths

	def histogram_of_method(self):
		return A(
			"date_histogram",
			field="@timestamp",
			fixed_interval=f"{self.timegrain}s",
			time_zone="UTC",
			min_doc_count=0,
		)

	def count_of_values(self):
		return A("value_count", field=self.group_by_field)

	def sum_of_duration(self):
		raise NotImplementedError

	def avg_of_duration(self):
		raise NotImplementedError

	def exclude_top_k_data(self, datasets: list[Dataset]):
		raise NotImplementedError

	def get_other_bucket(self, datasets: list[Dataset], labels):
		# filters present in search already, clear out aggs and response
		self.search.aggs._params = {}
		del self.search._response

		self.exclude_top_k_data(datasets)
		self.search.aggs.bucket("histogram_of_method", self.histogram_of_method())

		if AggType(self.agg_type) is AggType.COUNT:
			self.search.aggs["histogram_of_method"].bucket("path_count", self.count_of_values())
		elif AggType(self.agg_type) is AggType.DURATION:
			self.search.aggs["histogram_of_method"].bucket("sum_of_duration", self.sum_of_duration())
		elif AggType(self.agg_type) is AggType.AVERAGE_DURATION:
			self.search.aggs["histogram_of_method"].bucket("avg_of_duration", self.avg_of_duration())

		aggs = self.search.execute().aggregations

		aggs.key = "Other"  # Set custom key Other bucket
		return self.get_histogram_chart(aggs, labels)

	def get_histogram_chart(
		self,
		path_bucket: PathBucket,
		labels: list[datetime],
	):
		path_data: Dataset = {
			"path": path_bucket.key,
			"values": [None] * len(labels),
			"stack": "path",
		}
		hist_bucket: HistBucket
		for hist_bucket in path_bucket.histogram_of_method.buckets:
			label = get_datetime(hist_bucket.key_as_string)
			if label not in labels:
				continue
			path_data["values"][labels.index(label)] = (
				(flt(hist_bucket.avg_of_duration.value) / self.to_s_divisor)
				if AggType(self.agg_type) is AggType.AVERAGE_DURATION
				else (
					flt(hist_bucket.sum_of_duration.value) / self.to_s_divisor
					if AggType(self.agg_type) is AggType.DURATION
					else (hist_bucket.doc_count if AggType(self.agg_type) is AggType.COUNT else 0)
				)
			)
		return path_data

	def get_stacked_histogram_chart(self):
		aggs: AggResponse = self.search.execute().aggregations

		timegrain_delta = timedelta(seconds=self.timegrain)
		labels = [
			self.start + i * timegrain_delta for i in range((self.end - self.start) // timegrain_delta + 1)
		]
		# method_path has buckets of timestamps with method(eg: avg) of that duration
		datasets = []

		path_bucket: PathBucket
		for path_bucket in aggs.method_path.buckets:
			datasets.append(self.get_histogram_chart(path_bucket, labels))

		if self.normalize_slow_logs:
			datasets = self.get_normalized_datasets(datasets, aggs, labels)
		elif len(datasets) >= self.terms_size:
			datasets.append(self.get_other_bucket(datasets, labels))

		labels = [convert_utc_to_timezone(label, self.timezone).replace(tzinfo=None) for label in labels]
		return {
			"datasets": datasets,
			"labels": labels,
			"allow_drill_down": self.allow_drill_down,
		}

	@property
	def allow_drill_down(self):
		if self.max_no_of_paths >= MAX_MAX_NO_OF_PATHS:
			return False
		return True

	def run(self):
		log_server = frappe.db.get_single_value("Press Settings", "log_server")
		if not log_server:
			return {"datasets": [], "labels": []}
		return self.get_stacked_histogram_chart()


class RequestGroupByChart(StackedGroupByChart):
	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)

	def sum_of_duration(self):
		return A("sum", field="json.duration")

	def avg_of_duration(self):
		return A("avg", field="json.duration")

	def exclude_top_k_data(self, datasets):
		if ResourceType(self.resource_type) is ResourceType.SITE:
			for path in list(map(lambda x: x["path"], datasets)):
				self.search = self.search.exclude("match_phrase", json__request__path=path)
		elif ResourceType(self.resource_type) is ResourceType.SERVER:
			for path in list(map(lambda x: x["path"], datasets)):
				self.search = self.search.exclude("match_phrase", json__site=path)

	def setup_search_filters(self):
		super().setup_search_filters()
		self.search = self.search.filter("match_phrase", json__transaction_type="request").exclude(
			"match_phrase", json__request__path="/api/method/ping"
		)
		if ResourceType(self.resource_type) is ResourceType.SITE:
			self.search = self.search.filter("match_phrase", json__site=self.name)
			self.group_by_field = "json.request.path"
		elif ResourceType(self.resource_type) is ResourceType.SERVER:
			self.search = self.search.filter("match_phrase", agent__name=self.name)
			self.group_by_field = "json.site"


class BackgroundJobGroupByChart(StackedGroupByChart):
	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)

	def sum_of_duration(self):
		return A("sum", field="json.duration")

	def avg_of_duration(self):
		return A("avg", field="json.duration")

	def exclude_top_k_data(self, datasets):
		if ResourceType(self.resource_type) is ResourceType.SITE:
			for path in list(map(lambda x: x["path"], datasets)):
				self.search = self.search.exclude("match_phrase", json__job__method=path)
		elif ResourceType(self.resource_type) is ResourceType.SERVER:
			for path in list(map(lambda x: x["path"], datasets)):
				self.search = self.search.exclude("match_phrase", json__site=path)

	def setup_search_filters(self):
		super().setup_search_filters()
		self.search = self.search.filter("match_phrase", json__transaction_type="job")
		if ResourceType(self.resource_type) is ResourceType.SITE:
			self.search = self.search.filter("match_phrase", json__site=self.name)
			self.group_by_field = "json.job.method"
		elif ResourceType(self.resource_type) is ResourceType.SERVER:
			self.search = self.search.filter("match_phrase", agent__name=self.name)
			self.group_by_field = "json.site"


class NginxRequestGroupByChart(StackedGroupByChart):
	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)

	def sum_of_duration(self):
		return A("sum", field="http.request.duration")

	def avg_of_duration(self):
		return A("avg", field="http.request.duration")

	def exclude_top_k_data(self, datasets):
		if ResourceType(self.resource_type) is ResourceType.SITE:
			for path in list(map(lambda x: x["path"], datasets)):
				self.search = self.search.exclude("match_phrase", source__ip=path)
		elif ResourceType(self.resource_type) is ResourceType.SERVER:
			for path in list(map(lambda x: x["path"], datasets)):
				self.search = self.search.exclude("match_phrase", http__request__site=path)

	def setup_search_filters(self):
		super().setup_search_filters()
		press_settings: PressSettings = frappe.get_cached_doc("Press Settings")
		if not (
			press_settings.monitor_server
			and (
				monitor_ip := frappe.db.get_value(
					"Monitor Server", press_settings.monitor_server, "ip", cache=True
				)
			)
		):
			frappe.throw(
				"The monitor server isn't configured in Press Settings. Please set it under Press Settings before viewing analytics, or contact your administrator."
			)
		self.search = self.search.exclude("match_phrase", source__ip=monitor_ip)
		if ResourceType(self.resource_type) is ResourceType.SITE:
			server = frappe.db.get_value("Site", self.name, "server")
			proxy = frappe.db.get_value("Server", server, "proxy_server")
			self.search = self.search.filter("match_phrase", agent__name=proxy)
			domains = frappe.get_all(
				"Site Domain",
				{"site": self.name},
				pluck="domain",
			)
			self.search = self.search.query(
				"bool",
				should=[{"match_phrase": {"http.request.site": domain}} for domain in domains],
			)
			self.group_by_field = "source.ip"
		elif ResourceType(self.resource_type) is ResourceType.SERVER:
			self.search = self.search.filter("match_phrase", agent__name=self.name)
			self.group_by_field = "http.request.site"


class SlowLogGroupByChart(StackedGroupByChart):
	to_s_divisor = 1e9
	database_name = None

	def __init__(
		self,
		normalize_slow_logs=False,
		*args,
		group_by_query=False,
		**kwargs,
	):
		self.normalize_slow_logs = normalize_slow_logs
		# A server chart groups by database (site) unless asked for the queries
		self.group_by_query = group_by_query
		super().__init__(*args, **kwargs)

	@property
	def terms_size(self) -> int:
		if self.normalize_slow_logs:
			return self.max_no_of_paths * NORMALIZED_OVERSAMPLE
		return self.max_no_of_paths

	def setup_search_aggs(self):
		"""Aggregate all queries next to the top ones. The result gives the Other bucket."""
		super().setup_search_aggs()
		if not self.normalize_slow_logs:
			return
		histogram = self.search.aggs.bucket("histogram_of_method", self.histogram_of_method())
		histogram.bucket("sum_of_duration", self.sum_of_duration())
		# ponytail: averages do not subtract, so an average chart clamps Other to zero
		histogram.bucket("avg_of_duration", self.avg_of_duration())

	def get_normalized_datasets(self, datasets: list[Dataset], aggs, labels) -> list[Dataset]:
		"""Merge the oversampled queries by normalized form, then keep the largest ones.

		Other is all queries minus the ones the chart shows. The base class instead
		runs a second search that excludes each query it shows. This search needs one
		clause for each query, and normalization asks for ten times as many queries.
		"""
		merged = sorted(normalize_datasets(datasets), key=dataset_total, reverse=True)
		top = merged[: self.max_no_of_paths]

		aggs.key = "Other"
		other = self.get_histogram_chart(aggs, labels)
		for dataset in top:
			other["values"] = subtract_values(other["values"], dataset["values"])
		return [*top, other] if dataset_total(other) else top

	def sum_of_duration(self):
		return A("sum", field="event.duration")

	def avg_of_duration(self):
		return A("avg", field="event.duration")

	@property
	def groups_by_site(self) -> bool:
		return ResourceType(self.resource_type) is ResourceType.SERVER and not self.group_by_query

	def exclude_top_k_data(self, datasets):
		field = self.group_by_field.replace(".", "__")
		for path in list(map(lambda x: x["path"], datasets)):
			self.search = self.search.exclude("match_phrase", **{field: path})

	def setup_search_filters(self):
		super().setup_search_filters()
		self.search = self.search.exclude(
			"wildcard",
			mysql__slowlog__query=r"SELECT /\*!40001 SQL_NO_CACHE \*/*",
		)
		if ResourceType(self.resource_type) is ResourceType.SITE:
			self.database_name = frappe.db.get_value("Site", self.name, "database_name")
			if self.database_name:
				self.search = self.search.filter("match", mysql__slowlog__current_user=self.database_name)
		elif ResourceType(self.resource_type) is ResourceType.SERVER:
			self.search = self.search.filter("match", agent__name=self.name)
		self.group_by_field = "mysql.slowlog.current_user" if self.groups_by_site else "mysql.slowlog.query"

	def run(self):
		# Without a log server __init__ returns early and sets no filters
		if not self.log_server:
			return {"datasets": [], "labels": []}
		if not self.database_name and ResourceType(self.resource_type) is ResourceType.SITE:
			return {"datasets": [], "labels": []}
		res = super().run()
		if not self.groups_by_site:
			return res
		for path_data in res["datasets"]:
			site_name = frappe.db.get_value(
				"Site",
				{
					"database_name": path_data["path"],
				},
				"name",
			)
			path_data["path"] = site_name or path_data["path"]

		return res


def _query_prometheus(
	query: dict[str, str | float],
) -> PrometheusResponse:
	monitor_server = frappe.db.get_single_value("Press Settings", "monitor_server")
	url = f"https://{monitor_server}/prometheus/api/v1/query_range"
	password = get_decrypted_password("Monitor Server", monitor_server, "grafana_password")
	return cast("PrometheusResponse", requests.get(url, params=query, auth=("frappe", password)).json())


def _parse_datetime_in_metrics(timestamp: float, timezone: str) -> str:
	return str(datetime.fromtimestamp(timestamp, tz=pytz_timezone(timezone)))


def _get_cadvisor_data(promql_query: str, timezone: str, timespan: int, timegrain: int):
	end = datetime.now(pytz_timezone(timezone))
	start = frappe.utils.add_to_date(end, seconds=-timespan)
	datasets = []
	labels = []

	query: dict[str, str | float] = {
		"query": promql_query,
		"start": start.timestamp(),
		"end": end.timestamp(),
		"step": f"{timegrain}s",
	}

	result = _query_prometheus(query)["data"]["result"]

	if not result:
		return None

	for res in result:
		datasets.append(
			{
				"name": res["metric"]["name"],
				"values": [float(value[1]) for value in res["values"]],
			}
		)

	for metric in result[0]["values"]:
		labels.append(_parse_datetime_in_metrics(metric[0], timezone))

	return datasets, labels


def get_metrics(
	promql_query: str,
	timezone: str,
	response_key: str,
	name: str | None = None,
	duration: str = "24h",
):
	if not name:
		frappe.throw(
			"We couldn't find a bench group to load metrics for. Please open this page from a valid bench group."
		)

	benches = frappe.get_all("Bench", {"status": "Active", "group": name}, pluck="name")

	if not benches:
		frappe.throw(
			"This bench group has no active benches, so there are no metrics to show yet. Metrics appear once a bench is deployed and running."
		)

	benches = "|".join(benches)
	timespan, timegrain = TIMESPAN_TIMEGRAIN_MAP[duration]

	try:
		promql_query = promql_query.format(benches=benches)
		datasets, labels = _get_cadvisor_data(promql_query, timezone, timespan, timegrain)
		return {response_key: {"datasets": datasets, "labels": labels}}
	except (ValueError, TypeError):
		frappe.throw(
			"We couldn't fetch metrics right now. Please refresh the page in a few moments, and contact support if the problem persists."
		)


@frappe.whitelist()
@protected("Release Group")
def get_fs_read_bytes(name: str, timezone: str, duration: str = "24h"):
	promql_query = (
		'sum by (name) (rate(container_fs_reads_bytes_total{{job="cadvisor", name=~"{benches}"}}[5m]))'
	)
	return get_metrics(
		promql_query=promql_query,
		timezone=timezone,
		response_key="read_bytes_fs",
		name=name,
		duration=duration,
	)


@frappe.whitelist()
@protected("Release Group")
def get_fs_write_bytes(name: str, timezone: str, duration: str = "24h"):
	promql_query = (
		'sum by (name) (rate(container_fs_writes_bytes_total{{job="cadvisor", name=~"{benches}"}}[5m]))'
	)
	return get_metrics(
		promql_query=promql_query,
		timezone=timezone,
		response_key="write_bytes_fs",
		name=name,
		duration=duration,
	)


@frappe.whitelist()
@protected("Release Group")
def get_outgoing_network_traffic(name: str, timezone: str, duration: str = "24h"):
	promql_query = 'sum by (name) (rate(container_network_transmit_bytes_total{{job="cadvisor", name=~"{benches}"}}[5m]))'
	return get_metrics(
		promql_query=promql_query,
		timezone=timezone,
		response_key="network_traffic_outward",
		name=name,
		duration=duration,
	)


@frappe.whitelist()
@protected("Release Group")
def get_incoming_network_traffic(name: str, timezone: str, duration: str = "24h"):
	promql_query = (
		'sum by (name) (rate(container_network_receive_bytes_total{{job="cadvisor", name=~"{benches}"}}[5m]))'
	)
	return get_metrics(
		promql_query=promql_query,
		timezone=timezone,
		response_key="network_traffic_inward",
		name=name,
		duration=duration,
	)


@mcp_whitelist()
@frappe.whitelist()
@protected("Release Group")
def get_memory_usage(name: str, timezone: str, duration: str = "24h"):
	"""Bench group: memory usage of each of its bench containers.

	Args:
		name: The bench group's name, from list_documents on "Release Group".
		timezone: An IANA time zone for the returned dates, such as "Asia/Kolkata".
		duration: How far back to look: "1h", "6h", "24h", "3d", "7d" or "15d".
	"""
	promql_query = 'sum by (name) (avg_over_time(container_memory_usage_bytes{{job="cadvisor", name=~"{benches}"}}[5m]) / 1024 / 1024 / 1024)'
	return get_metrics(
		promql_query=promql_query,
		timezone=timezone,
		response_key="memory",
		name=name,
		duration=duration,
	)


@mcp_whitelist()
@frappe.whitelist()
@protected("Release Group")
def get_cpu_usage(name: str, timezone: str, duration: str = "24h"):
	"""Bench group: CPU usage of each of its bench containers.

	Args:
		name: The bench group's name, from list_documents on "Release Group".
		timezone: An IANA time zone for the returned dates, such as "Asia/Kolkata".
		duration: How far back to look: "1h", "6h", "24h", "3d", "7d" or "15d".
	"""
	promql_query = (
		'sum by (name) ( rate(container_cpu_usage_seconds_total{{job="cadvisor", name=~"{benches}"}}[5m]))'
	)
	return get_metrics(
		promql_query=promql_query,
		timezone=timezone,
		response_key="cpu",
		name=name,
		duration=duration,
	)


@mcp_whitelist()
@frappe.whitelist()
@protected("Site")
@redis_cache(ttl=15 * 60)
def get(name: str, timezone: str, start: str, end: str):
	"""Site: requests, request CPU time, the rate limit counter against the plan's limit, and uptime.

	Args:
		name: The site's name, such as "example.frappe.cloud".
		timezone: An IANA time zone for the returned dates, such as "Asia/Kolkata".
		start: Start of the window, ISO 8601, such as "2026-12-07T05:00:00Z".
		end: End of the window, ISO 8601.
	"""
	start_dt = parse_iso_datetime(start)
	end_dt = parse_iso_datetime(end)
	_, timegrain = auto_timespan_timegrain(start_dt, end_dt)

	request_data = get_usage(name, "request", timezone, start_dt, end_dt, timegrain)
	uptime_data = get_uptime(name, timezone, start_dt, end_dt, timegrain)

	plan = frappe.get_cached_doc("Site", name).plan
	plan_limit = get_plan_config(plan).get("rate_limit", {}).get("limit") if plan else 0

	return {
		"usage_counter": [{"value": r.max, "date": r.date} for r in request_data],
		"request_count": [{"value": r.count, "date": r.date} for r in request_data],
		"request_cpu_time": [{"value": r.duration, "date": r.date} for r in request_data],
		"uptime": uptime_data,
		"plan_limit": plan_limit,
		"timegrain": timegrain,
	}


def add_commonly_slow_path_to_reports(
	reports: dict[str, Any],
	path: str,
	name: str,
	timezone: str,
	start: datetime,
	end: datetime,
	timespan: int,
	timegrain: int,
	max_no_of_paths: int,
):
	for slow_path in COMMONLY_SLOW_PATHS + COMMONLY_SLOW_JOBS:
		if slow_path["path"] == path:
			reports[slow_path["id"]] = slow_path["function"](
				name,
				"duration",
				timezone,
				start,
				end,
				timespan,
				timegrain,
				ResourceType.SITE,
				max_no_of_paths,
			)


def get_additional_duration_reports(
	request_duration_by_path: dict[str, Any],
	name: str,
	timezone: str,
	start: datetime,
	end: datetime,
	timespan: int,
	timegrain: int,
	max_no_of_paths: int,
):
	"""Get additional reports for the request duration by path"""
	reports: dict[str, Any] = {}
	for path_data in request_duration_by_path["datasets"][:4]:  # top 4 paths
		add_commonly_slow_path_to_reports(
			reports,
			path_data["path"],
			name,
			timezone,
			start,
			end,
			timespan,
			timegrain,
			max_no_of_paths,
		)

	return reports


@frappe.whitelist()
@protected("Site")
def get_request_count_by_path(
	name: str, timezone: str, start: str, end: str, max_no_of_paths: int = MAX_NO_OF_PATHS
):
	start_dt = parse_iso_datetime(start)
	end_dt = parse_iso_datetime(end)
	timespan, timegrain = auto_timespan_timegrain(start_dt, end_dt)
	return {
		"request_count_by_path": get_request_by_(
			name, "count", timezone, start_dt, end_dt, timespan, timegrain, ResourceType.SITE, max_no_of_paths
		)
	}


@frappe.whitelist()
@protected("Site")
def get_request_duration_by_path(
	name: str, timezone: str, start: str, end: str, max_no_of_paths: int = MAX_NO_OF_PATHS
):
	start_dt = parse_iso_datetime(start)
	end_dt = parse_iso_datetime(end)
	timespan, timegrain = auto_timespan_timegrain(start_dt, end_dt)
	request_duration_by_path = get_request_by_(
		name, "duration", timezone, start_dt, end_dt, timespan, timegrain, ResourceType.SITE, max_no_of_paths
	)
	# The slow-path breakdowns depend on the top paths of this chart, so they are
	# computed here (in this worker) rather than as a dependent second request.
	return {"request_duration_by_path": request_duration_by_path} | get_additional_duration_reports(
		request_duration_by_path, name, timezone, start_dt, end_dt, timespan, timegrain, max_no_of_paths
	)


@mcp_whitelist()
@frappe.whitelist()
@protected("Site")
def get_average_request_duration_by_path(
	name: str, timezone: str, start: str, end: str, max_no_of_paths: int = MAX_NO_OF_PATHS
):
	"""Site: the request paths with the highest average duration.

	Args:
		name: The site's name, such as "example.frappe.cloud".
		timezone: An IANA time zone for the returned dates, such as "Asia/Kolkata".
		start: Start of the window, ISO 8601, such as "2026-12-07T05:00:00Z".
		end: End of the window, ISO 8601.
		max_no_of_paths: How many paths to return.
	"""
	start_dt = parse_iso_datetime(start)
	end_dt = parse_iso_datetime(end)
	timespan, timegrain = auto_timespan_timegrain(start_dt, end_dt)
	return {
		"average_request_duration_by_path": get_request_by_(
			name,
			"average_duration",
			timezone,
			start_dt,
			end_dt,
			timespan,
			timegrain,
			ResourceType.SITE,
			max_no_of_paths,
		)
	}


@mcp_whitelist()
@frappe.whitelist()
@protected("Site")
def get_request_count_by_ip(
	name: str, timezone: str, start: str, end: str, max_no_of_paths: int = MAX_NO_OF_PATHS
):
	"""Site: the client IPs that sent the most requests, over time. Use it to find a bot or scraper behind a load spike.

	Args:
		name: The site's name, such as "example.frappe.cloud".
		timezone: An IANA time zone for the returned dates, such as "Asia/Kolkata".
		start: Start of the window, ISO 8601, such as "2026-12-07T05:00:00Z".
		end: End of the window, ISO 8601.
		max_no_of_paths: How many IPs to return.
	"""
	start_dt = parse_iso_datetime(start)
	end_dt = parse_iso_datetime(end)
	timespan, timegrain = auto_timespan_timegrain(start_dt, end_dt)
	return {
		"request_count_by_ip": get_nginx_request_by_(
			name, "count", timezone, start_dt, end_dt, timespan, timegrain, max_no_of_paths
		)
	}


@mcp_whitelist()
@frappe.whitelist()
@protected("Site")
def get_background_job_count_by_method(
	name: str, timezone: str, start: str, end: str, max_no_of_paths: int = MAX_NO_OF_PATHS
):
	"""Site: the background job methods that ran most often, over time.

	Args:
		name: The site's name, such as "example.frappe.cloud".
		timezone: An IANA time zone for the returned dates, such as "Asia/Kolkata".
		start: Start of the window, ISO 8601, such as "2026-12-07T05:00:00Z".
		end: End of the window, ISO 8601.
		max_no_of_paths: How many methods to return.
	"""
	start_dt = parse_iso_datetime(start)
	end_dt = parse_iso_datetime(end)
	timespan, timegrain = auto_timespan_timegrain(start_dt, end_dt)
	return {
		"background_job_count_by_method": get_background_job_by_(
			name, "count", timezone, start_dt, end_dt, timespan, timegrain, ResourceType.SITE, max_no_of_paths
		)
	}


@mcp_whitelist()
@frappe.whitelist()
@protected("Site")
def get_background_job_duration_by_method(
	name: str, timezone: str, start: str, end: str, max_no_of_paths: int = MAX_NO_OF_PATHS
):
	"""Site: the background job methods that took the most time, with breakdowns of the slowest.

	Args:
		name: The site's name, such as "example.frappe.cloud".
		timezone: An IANA time zone for the returned dates, such as "Asia/Kolkata".
		start: Start of the window, ISO 8601, such as "2026-12-07T05:00:00Z".
		end: End of the window, ISO 8601.
		max_no_of_paths: How many methods to return.
	"""
	start_dt = parse_iso_datetime(start)
	end_dt = parse_iso_datetime(end)
	timespan, timegrain = auto_timespan_timegrain(start_dt, end_dt)
	background_job_duration_by_method = get_background_job_by_(
		name, "duration", timezone, start_dt, end_dt, timespan, timegrain, ResourceType.SITE, max_no_of_paths
	)
	# The slow-job breakdowns depend on the top methods of this chart, so they are
	# computed here (in this worker) rather than as a dependent second request.
	return {
		"background_job_duration_by_method": background_job_duration_by_method
	} | get_additional_duration_reports(
		background_job_duration_by_method,
		name,
		timezone,
		start_dt,
		end_dt,
		timespan,
		timegrain,
		max_no_of_paths,
	)


@frappe.whitelist()
@protected("Site")
def get_average_background_job_duration_by_method(
	name: str, timezone: str, start: str, end: str, max_no_of_paths: int = MAX_NO_OF_PATHS
):
	start_dt = parse_iso_datetime(start)
	end_dt = parse_iso_datetime(end)
	timespan, timegrain = auto_timespan_timegrain(start_dt, end_dt)
	return {
		"average_background_job_duration_by_method": get_background_job_by_(
			name,
			"average_duration",
			timezone,
			start_dt,
			end_dt,
			timespan,
			timegrain,
			ResourceType.SITE,
			max_no_of_paths,
		)
	}


@mcp_whitelist()
@frappe.whitelist()
@protected("Site")
def get_background_job_usage(name: str, timezone: str, start: str, end: str):
	"""Site: how many background jobs ran, and the CPU time they used, over time.

	Args:
		name: The site's name, such as "example.frappe.cloud".
		timezone: An IANA time zone for the returned dates, such as "Asia/Kolkata".
		start: Start of the window, ISO 8601, such as "2026-12-07T05:00:00Z".
		end: End of the window, ISO 8601.
	"""
	start_dt = parse_iso_datetime(start)
	end_dt = parse_iso_datetime(end)
	_, timegrain = auto_timespan_timegrain(start_dt, end_dt)
	job_data = get_usage(name, "job", timezone, start_dt, end_dt, timegrain)
	return {
		"job_count": [{"value": r.count, "date": r.date} for r in job_data],
		"job_cpu_time": [{"value": r.duration, "date": r.date} for r in job_data],
	}


@mcp_whitelist()
@frappe.whitelist()
@protected("Site")
@redis_cache(ttl=15 * 60)
def daily_usage(name: str, timezone: str):
	"""Site: the CPU time its requests used each day for the last 7 days, and the daily limit of its plan.

	Use it when requests fail with 429, or the site is slow because it reached its plan's limit.

	Args:
		name: The site's name, such as "example.frappe.cloud".
		timezone: An IANA time zone for the returned dates, such as "Asia/Kolkata".
	"""
	timespan = 7 * 24 * 60 * 60
	timegrain = 24 * 60 * 60

	end = datetime.now(pytz_timezone(timezone))
	start = frappe.utils.add_to_date(end, seconds=-timespan)

	request_data = get_usage(
		name,
		"request",
		timezone,
		start,
		end,
		timegrain,
	)

	plan = frappe.get_cached_doc("Site", name).plan

	return {
		"data": [{"value": r.max, "date": r.date} for r in request_data],
		"plan_limit": get_plan_config(plan)["rate_limit"]["limit"] if plan else 0,
	}


def rounded_time(dt: datetime | None = None, round_to: int = 60):
	"""Round a datetime object to any time lapse in seconds
	dt : datetime.datetime object, default now.
	round_to : Closest number of seconds to round to, default 1 minute.
	ref: https://stackoverflow.com/questions/3463930/how-to-round-the-minute-of-a-datetime-object/10854034#10854034
	"""
	if dt is None:
		dt = datetime.now()
	seconds = (dt.replace(tzinfo=None) - dt.min).seconds
	rounding = (seconds + round_to / 2) // round_to * round_to
	return dt + timedelta(0, rounding - seconds, -dt.microsecond)


@redis_cache(ttl=15 * 60)
def get_rounded_boundaries(timespan: int, timegrain: int, timezone: str = "UTC"):
	"""
	Round the start and end time to the nearest interval, because Elasticsearch does this
	"""
	end = datetime.now(pytz_timezone(timezone))
	start = frappe.utils.add_to_date(end, seconds=-timespan)

	return rounded_time(start, timegrain), rounded_time(end, timegrain)


def get_rounded_boundary(dt: datetime, timegrain: int = 60):
	"""
	Floor a datetime to the previous interval boundary.

	Args:
		dt: datetime instance
		timegrain: timegrain in seconds

	Returns:
		datetime floored to the timegrain interval boundary
	"""
	if timegrain <= 0:
		raise ValueError("timegrain must be positive")

	ts = dt.timestamp()
	floored_ts = ts - (ts % timegrain)

	return datetime.fromtimestamp(floored_ts, tz=dt.tzinfo)


def align_to_quarter_hour(start: datetime, end: datetime, timezone: str) -> tuple[datetime, datetime]:
	"""Widen the range to the quarter-hour marks around it."""
	local_start = start.astimezone(pytz_timezone(timezone))
	local_end = end.astimezone(pytz_timezone(timezone))
	return (
		local_start.replace(minute=local_start.minute // 15 * 15, second=0, microsecond=0),
		local_end.replace(minute=0, second=0, microsecond=0)
		+ timedelta(minutes=(local_end.minute // 15 + 1) * 15),
	)


def get_uptime(site: str, timezone: str, start: datetime, end: datetime, timegrain: int):
	monitor_server = frappe.db.get_single_value("Press Settings", "monitor_server")
	if not monitor_server:
		return []

	url = f"https://{monitor_server}/prometheus/api/v1/query_range"
	password = get_decrypted_password("Monitor Server", monitor_server, "grafana_password")

	# if the difference is more than 30 day, set timegrain to 1 day
	if (end - start).days >= 30:
		timegrain = 86400
		# align to beginning of day of start date
		start = start.astimezone(pytz_timezone(timezone)).replace(hour=0, minute=0, second=0, microsecond=0)
		# align to end of day of end date
		end = end.astimezone(pytz_timezone(timezone)).replace(
			hour=0, minute=0, second=0, microsecond=0
		) + timedelta(days=1)

	# if the difference is less than an hour, set timegrain to 1 min
	elif int((end - start).total_seconds()) < 60 * 60:
		timegrain = 60
		start, end = align_to_quarter_hour(start, end, timezone)

	query: dict[str, str | float] = {
		"query": (
			f'avg_over_time(probe_success{{job="site", instance="{site}"}}[{timegrain}s]) or on() vector(0)'
		),
		"start": start.timestamp(),
		"end": end.timestamp(),
		"step": f"{timegrain}s",
	}

	response = requests.get(url, params=query, auth=("frappe", password)).json()

	buckets = []
	if not response["data"]["result"]:
		return []
	for timestamp, value in sorted(
		{ts: val for r in response["data"]["result"] for ts, val in r["values"]}.items()
	):
		buckets.append(
			frappe._dict(
				{
					"date": convert_utc_to_timezone(datetime.fromtimestamp(timestamp), timezone),
					"value": float(value),
				}
			)
		)
	return buckets


def subtract_values(values: list, other: list) -> list:
	return [max(flt(x) - flt(y), 0) for x, y in zip(values, other, strict=True)]


def dataset_total(dataset: Dataset) -> float:
	return sum(value for value in dataset["values"] if value)


def normalize_datasets(datasets: list[Dataset]) -> list[Dataset]:
	"""Merge similar queries and sum their durations/counts"""
	n_datasets: dict[str, Dataset] = {}
	for data_dict in datasets:
		n_query = normalize_query(data_dict["path"])
		if n_datasets.get(n_query):
			n_datasets[n_query]["values"] = [
				x + y if x and y else x or y
				for x, y in zip(n_datasets[n_query]["values"], data_dict["values"], strict=True)
			]
		else:
			data_dict["path"] = n_query
			n_datasets[n_query] = data_dict
	return list(n_datasets.values())


@redis_cache(ttl=15 * 60)
def get_request_by_(
	name: str,
	agg_type: AggType,
	timezone: str,
	start: datetime,
	end: datetime,
	timespan: int,
	timegrain: int,
	resource_type: ResourceType = ResourceType.SITE,
	max_no_of_paths: int = MAX_NO_OF_PATHS,
):
	"""
	:param name: site/server name depending on resource_type
	:param agg_type: count, duration, average_duration
	:param timezone: timezone of timespan
	:param timespan: duration in seconds
	:param timegrain: interval in seconds
	:param resource_type: filter by site or server
	"""
	return RequestGroupByChart(
		name, agg_type, timezone, start, end, timespan, timegrain, resource_type, max_no_of_paths
	).run()


@redis_cache(ttl=15 * 60)
def get_nginx_request_by_(
	name: str,
	agg_type: AggType,
	timezone: str,
	start: datetime,
	end: datetime,
	timespan: int,
	timegrain: int,
	max_no_of_paths,
):
	return NginxRequestGroupByChart(
		name,
		agg_type,
		timezone,
		start,
		end,
		timespan,
		timegrain,
		ResourceType.SITE,
		max_no_of_paths,
	).run()


@redis_cache(ttl=15 * 60)
def get_background_job_by_(
	site: str,
	agg_type: AggType,
	timezone: str,
	start: datetime,
	end: datetime,
	timespan: int,
	timegrain: int,
	resource_type: ResourceType = ResourceType.SITE,
	max_no_of_paths: int = MAX_NO_OF_PATHS,
):
	return BackgroundJobGroupByChart(
		site, agg_type, timezone, start, end, timespan, timegrain, resource_type, max_no_of_paths
	).run()


@mcp_whitelist()
@frappe.whitelist()
@protected("Site")
def get_slow_logs_by_query(
	name: str,
	agg_type: str,
	timezone: str,
	start: str | datetime,
	end: str | datetime,
	normalize: bool = False,
	max_no_of_paths: int = MAX_QUERIES,
):
	"""Site: the slowest database queries, from the MariaDB slow query log.

	Args:
		name: The site's name, such as "example.frappe.cloud".
		agg_type: "count" ranks by how often, "duration" by total time, "average_duration" by time per run.
		timezone: An IANA time zone for the returned dates, such as "Asia/Kolkata".
		start: Start of the window, ISO 8601, such as "2026-12-07T05:00:00Z".
		end: End of the window, ISO 8601.
		normalize: Group queries that differ only in their values.
		max_no_of_paths: How many queries to return.
	"""
	check_action("Site", name, SiteActions.DevTools)
	start_dt = parse_iso_datetime(start)
	end_dt = parse_iso_datetime(end)
	timespan, timegrain = auto_timespan_timegrain(start_dt, end_dt)

	return get_slow_logs(
		name,
		agg_type,
		timezone,
		start_dt,
		end_dt,
		timespan,
		timegrain,
		ResourceType.SITE,
		normalize,
		max_no_of_paths,
	)


@redis_cache(ttl=15 * 60)
def get_slow_logs(
	name: str,
	agg_type: AggType,
	timezone: str,
	start: datetime,
	end: datetime,
	timespan: int,
	timegrain: int,
	resource_type: ResourceType = ResourceType.SITE,
	normalize: bool = False,
	max_no_of_paths: int = MAX_NO_OF_PATHS,
	group_by_query: bool = False,
):
	return SlowLogGroupByChart(
		normalize,
		name,
		agg_type,
		timezone,
		start,
		end,
		timespan,
		timegrain,
		resource_type,
		max_no_of_paths,
		group_by_query=group_by_query,
	).run()


class RunDocMethodMethodNames(RequestGroupByChart):
	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)

	def setup_search_filters(self):
		super().setup_search_filters()
		self.group_by_field = "json.methodname"
		self.search = self.search.filter("match_phrase", json__request__path="/api/method/run_doc_method")

	def exclude_top_k_data(self, datasets: list[Dataset]):
		if ResourceType(self.resource_type) is ResourceType.SITE:
			for path in list(map(lambda x: x["path"], datasets)):
				self.search = self.search.exclude("match_phrase", json__methodname=path)
		elif ResourceType(self.resource_type) is ResourceType.SERVER:  # not used atp
			for path in list(map(lambda x: x["path"], datasets)):
				self.search = self.search.exclude("match_phrase", json__site=path)


def get_run_doc_method_methodnames(*args, **kwargs):
	return RunDocMethodMethodNames(*args, **kwargs).run()


class QueryReportRunReports(RequestGroupByChart):
	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)

	def setup_search_filters(self):
		super().setup_search_filters()
		self.group_by_field = "json.report"
		self.search = self.search.filter(
			"match_phrase",
			json__request__path="/api/method/frappe.desk.query_report.run",
		)

	def exclude_top_k_data(self, datasets: list[Dataset]):
		if ResourceType(self.resource_type) is ResourceType.SITE:
			for path in list(map(lambda x: x["path"], datasets)):
				self.search = self.search.exclude("match_phrase", json__report=path)
		elif ResourceType(self.resource_type) is ResourceType.SERVER:  # not used atp
			for path in list(map(lambda x: x["path"], datasets)):
				self.search = self.search.exclude("match_phrase", json__site=path)


def get_query_report_run_reports(*args, **kwargs):
	return QueryReportRunReports(*args, **kwargs).run()


class SaveDocsDoctypes(RequestGroupByChart):
	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)

	def setup_search_filters(self):
		super().setup_search_filters()
		self.group_by_field = "json.doctype"
		self.search = self.search.filter(
			"match_phrase", json__request__path="/api/method/frappe.desk.form.save.savedocs"
		)

	def exclude_top_k_data(self, datasets: list[Dataset]):
		if ResourceType(self.resource_type) is ResourceType.SITE:
			for path in list(map(lambda x: x["path"], datasets)):
				self.search = self.search.exclude("match_phrase", json__doctype=path)
		elif ResourceType(self.resource_type) is ResourceType.SERVER:  # not used atp
			for path in list(map(lambda x: x["path"], datasets)):
				self.search = self.search.exclude("match_phrase", json__site=path)


def get_save_docs_doctypes(*args, **kwargs):
	return SaveDocsDoctypes(*args, **kwargs).run()


class SaveDocsActions(RequestGroupByChart):
	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)

	def setup_search_filters(self):
		super().setup_search_filters()
		self.group_by_field = "json.action"
		self.search = self.search.filter(
			"match_phrase", json__request__path="/api/method/frappe.desk.form.save.savedocs"
		)

	def exclude_top_k_data(self, datasets: list[Dataset]):
		if ResourceType(self.resource_type) is ResourceType.SITE:
			for path in list(map(lambda x: x["path"], datasets)):
				self.search = self.search.exclude("match_phrase", json__action=path)
		elif ResourceType(self.resource_type) is ResourceType.SERVER:  # not used atp
			for path in list(map(lambda x: x["path"], datasets)):
				self.search = self.search.exclude("match_phrase", json__site=path)


def get_save_docs_actions(*args, **kwargs):
	return SaveDocsActions(*args, **kwargs).run()


def get_generate_report_reports(*args, **kwargs):
	return GenerateReportReports(*args, **kwargs).run()


class CommonSlowPath(TypedDict):
	path: str
	id: str
	function: Callable


COMMONLY_SLOW_PATHS: list[CommonSlowPath] = [
	{
		"path": "/api/method/run_doc_method",
		"id": "run_doc_method_methodnames",
		"function": get_run_doc_method_methodnames,
	},
	{
		"path": "/api/method/frappe.desk.query_report.run",
		"id": "query_report_run_reports",
		"function": get_query_report_run_reports,
	},
	{
		"path": "/api/method/frappe.desk.form.save.savedocs",
		"id": "save_docs_doctypes",
		"function": get_save_docs_doctypes,
	},
	{
		"path": "/api/method/frappe.desk.form.save.savedocs",
		"id": "save_docs_actions",
		"function": get_save_docs_actions,
	},
]

COMMONLY_SLOW_JOBS: list[CommonSlowPath] = [
	{
		"path": "generate_report",
		"id": "generate_report_reports",
		"function": get_generate_report_reports,
	},
	{
		"path": "frappe.core.doctype.prepared_report.prepared_report.generate_report",
		"id": "generate_report_reports",
		"function": get_generate_report_reports,
	},
]


class GenerateReportReports(BackgroundJobGroupByChart):
	paths: ClassVar = [job["path"] for job in COMMONLY_SLOW_JOBS if job["id"] == "generate_report_reports"]

	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)

	def setup_search_filters(self):
		super().setup_search_filters()
		self.group_by_field = "json.report"
		self.search = self.search.query(
			"bool",
			should=[{"match_phrase": {"json.job.method": path}} for path in self.paths],
		)

	def exclude_top_k_data(self, datasets: list[Dataset]):
		if ResourceType(self.resource_type) is ResourceType.SITE:
			for path in list(map(lambda x: x["path"], datasets)):
				self.search = self.search.exclude("match_phrase", json__report=path)
		elif ResourceType(self.resource_type) is ResourceType.SERVER:  # not used atp
			for path in list(map(lambda x: x["path"], datasets)):
				self.search = self.search.exclude("match_phrase", json__site=path)


def get_usage(site: str, type: str, timezone: str, start: datetime, end: datetime, timegrain: int):
	log_server = frappe.db.get_single_value("Press Settings", "log_server")
	if not log_server:
		return {"datasets": [], "labels": []}

	url = f"https://{log_server}/elasticsearch/filebeat-*/_search"
	password = get_decrypted_password("Log Server", log_server, "kibana_password")

	query = {
		"aggs": {
			"date_histogram": {
				"date_histogram": {
					"field": "@timestamp",
					"fixed_interval": f"{timegrain}s",
				},
				"aggs": {
					"duration": {"sum": {"field": "json.duration"}},
					"count": {"value_count": {"field": "json.duration"}},
					"max": {"max": {"field": "json.request.counter"}},
				},
			}
		},
		"size": 0,
		"query": {
			"bool": {
				"filter": [
					{"match_phrase": {"json.transaction_type": type}},
					{"match_phrase": {"json.site": site}},
					{
						"range": {
							"@timestamp": {
								"gte": int(start.timestamp() * 1000),
								"lte": int(end.timestamp() * 1000),
							}
						}
					},
				]
			}
		},
	}

	response = requests.post(url, json=query, auth=("frappe", password)).json()

	buckets: list[UsagePoint] = []

	if not response.get("aggregations"):
		return {"datasets": [], "labels": []}

	for bucket in response["aggregations"]["date_histogram"]["buckets"]:
		buckets.append(
			frappe._dict(
				{
					"date": convert_utc_to_timezone(
						get_datetime(bucket["key_as_string"]).replace(tzinfo=None),
						timezone,
					),
					"count": bucket["count"]["value"],
					"duration": bucket["duration"]["value"],
					"max": bucket["max"]["value"],
				}
			)
		)
	return buckets


def get_current_cpu_usage(site: str):
	try:
		log_server = frappe.db.get_single_value("Press Settings", "log_server")
		if not log_server:
			return 0

		url = f"https://{log_server}/elasticsearch/filebeat-*/_search"
		password = get_decrypted_password("Log Server", log_server, "kibana_password")

		query = {
			"query": {
				"bool": {
					"filter": [
						{"match_phrase": {"json.transaction_type": "request"}},
						{"match_phrase": {"json.site": site}},
					]
				}
			},
			"sort": {"@timestamp": "desc"},
			"size": 1,
		}

		response = requests.post(url, json=query, auth=("frappe", password)).json()
		hits = response["hits"]["hits"]
		if hits:
			return hits[0]["_source"]["json"]["request"].get("counter", 0)
		return 0
	except Exception:
		return 0


def get_current_cpu_usage_for_sites_on_server(server: str):
	result: dict[str, float] = {}
	with suppress(Exception):
		log_server = frappe.db.get_single_value("Press Settings", "log_server")
		if not log_server:
			return result

		url = f"https://{log_server}/elasticsearch/filebeat-*/_search"
		password = get_decrypted_password("Log Server", log_server, "kibana_password")

		query = {
			"aggs": {
				"0": {
					"terms": {"field": "json.site", "size": 1000},
					"aggs": {
						"usage": {
							"filter": {"exists": {"field": "json.request.counter"}},
							"aggs": {
								"counter": {
									"top_metrics": {
										"metrics": {"field": "json.request.counter"},
										"size": 1,
										"sort": {"@timestamp": "desc"},
									}
								}
							},
						}
					},
				}
			},
			"size": 0,
			"query": {
				"bool": {
					"filter": [
						{
							"bool": {
								"filter": [
									{
										"bool": {
											"should": [
												{"term": {"json.transaction_type": {"value": "request"}}}
											],
											"minimum_should_match": 1,
										}
									},
									{
										"bool": {
											"should": [{"term": {"agent.name": {"value": server}}}],
											"minimum_should_match": 1,
										}
									},
								]
							}
						},
						{"range": {"@timestamp": {"gte": "now-1d"}}},
					]
				}
			},
		}

		response = requests.post(url, json=query, auth=("frappe", password)).json()
		for row in response["aggregations"]["0"]["buckets"]:
			site = row["key"]
			metric = row["usage"]["counter"]["top"]
			if metric:
				result[site] = metric[0]["metrics"]["json.request.counter"]
	return result


def request_log_window(date: str, start_time: str | None, end_time: str | None) -> dict:
	"""The zoomed window when the dashboard sends one, else the whole day."""
	if start_time and end_time:
		return {
			"gte": parse_iso_datetime(start_time).isoformat(),
			"lte": parse_iso_datetime(end_time).isoformat(),
		}
	return {"gt": f"{date}||-1d/d", "lte": f"{date}||/d"}


@frappe.whitelist()
@protected("Site")
@site.feature("monitor_access")
def request_logs(
	site: str,
	timezone: str,
	date: str,
	sort: str | None = None,
	start: int = 0,
	start_time: str | None = None,
	end_time: str | None = None,
):
	"""`start_time` and `end_time` (ISO) narrow the day to the window zoomed in on the histogram."""
	check_action("Site", site, SiteActions.DevTools)
	result: list[RequestLogData] = []
	log_server = frappe.db.get_single_value("Press Settings", "log_server")
	if not log_server:
		frappe.log_error("Log server not configured")
		return result

	url = f"https://{log_server}/elasticsearch/filebeat-*/_search"
	try:
		password = auth.get_decrypted_password("Log Server", log_server, "kibana_password")
	except Exception as e:
		frappe.log_error(f"Failed to get log server password: {e}")
		return []

	sort_options = {
		"Time (Ascending)": {"@timestamp": "asc"},
		"Time (Descending)": {"@timestamp": "desc"},
		"CPU Time (Descending)": {"json.duration": "desc"},
	}
	sort_key = sort if sort is not None else "CPU Time (Descending)"
	sort_value = sort_options.get(sort_key, sort_options["CPU Time (Descending)"])

	time_window = request_log_window(date, start_time, end_time)

	query = {
		"query": {
			"bool": {
				"filter": [
					{"match_phrase": {"json.transaction_type": "request"}},
					{"match_phrase": {"json.site": site}},
					{"range": {"@timestamp": time_window}},
				],
				"must_not": [{"match_phrase": {"json.request.path": "/api/method/ping"}}],
			}
		},
		"sort": sort_value,
		"from": start,
		"size": 10,
	}

	try:
		response = requests.post(url, json=query, auth=("frappe", password), timeout=10)
		response.raise_for_status()
		data_json = response.json()
	except requests.RequestException as e:
		frappe.log_error(f"Log server request failed: {e}")
		return result
	except ValueError as e:
		frappe.log_error(f"Invalid JSON response: {e}")
		return result

	for hit in data_json.get("hits", {}).get("hits", []):
		data = cast("RequestLogData", hit.get("_source", {}).get("json", {}))
		if not data:
			continue
		try:
			data["timestamp"] = convert_utc_to_timezone(
				frappe.utils.get_datetime(data["timestamp"]).replace(tzinfo=None),
				timezone,
			)
		except Exception as e:
			frappe.log_error(f"Timestamp conversion failed: {e}")
			data["timestamp"] = None
		result.append(data)

	return result


@frappe.whitelist()
@protected("Site")
@site.feature("monitor_access")
def binary_logs(
	site: str, start_time: datetime, end_time: datetime, pattern: str = ".*", max_lines: int = 4000
):
	check_action("Site", site, SiteActions.DevTools)
	filters = frappe._dict(
		site=site,
		database=frappe.db.get_value("Site", site, "database_name"),
		start_datetime=start_time,
		stop_datetime=end_time,
		pattern=pattern,
		max_lines=max_lines,
	)

	return get_binary_log_data(filters)


@mcp_whitelist()
@frappe.whitelist()
@protected("Site")
@site.feature("monitor_access")
def mariadb_processlist(site: str):
	"""Site: the queries running in the site's database right now. Needs monitor access on the plan.

	Args:
		site: The site's name, such as "example.frappe.cloud".
	"""
	check_action("Site", site, SiteActions.DevTools)
	site_doc: Site = frappe.get_doc("Site", site)  # type: ignore
	agent = Agent(site_doc.server)
	rows = agent.fetch_database_processes(site_doc)
	for row in rows:
		row["state"] = row["state"].capitalize()
		row["query"] = format_sql(row["query"] or "")
	return rows


@frappe.whitelist()
@protected("Site")
@site.feature("monitor_access")
def mariadb_slow_queries(
	site: str,
	start_datetime: str | datetime,
	stop_datetime: str | datetime,
	max_lines: int = 1000,
	search_pattern: str = ".*",
	normalize_queries: bool = True,
	analyze: bool = False,
):
	check_action("Site", site, SiteActions.DevTools)
	meta = frappe._dict(
		{
			"site": site,
			"start_datetime": start_datetime,
			"stop_datetime": stop_datetime,
			"max_lines": max_lines,
			"search_pattern": search_pattern,
			"normalize_queries": normalize_queries,
			"analyze": analyze,
		}
	)
	columns, data = execute(filters=meta)
	return {"columns": columns, "data": data}


@frappe.whitelist()
@protected("Site")
@site.feature("monitor_access")
def deadlock_report(site: str, start_datetime: datetime, stop_datetime: datetime, max_log_size: int = 500):
	check_action("Site", site, SiteActions.DevTools)
	from press.press.report.mariadb_deadlock_browser.mariadb_deadlock_browser import (
		execute,
	)

	meta = frappe._dict(
		{
			"site": site,
			"start_datetime": start_datetime,
			"stop_datetime": stop_datetime,
			"max_log_size": max_log_size,
		}
	)
	_, data = execute(filters=meta)
	return data


@mcp_whitelist()
@frappe.whitelist()
@protected("Site")
@site.feature("monitor_access", site_key="name")
def slow_queries(name: str, start: str, end: str, max_queries: int = 30) -> list[dict]:
	"""Site: its database's slow queries in a window, with rows examined and sent, the values replaced by ?. Needs monitor access on the plan.

	Use it to find a query that needs an index: many rows examined for few rows sent.

	Args:
		name: The site's name, such as "example.frappe.cloud".
		start: Start of the window, ISO 8601, such as "2026-12-07T05:00:00Z".
		end: End of the window, ISO 8601.
		max_queries: How many queries to return, slowest in total first. 100 at most.
	"""
	result = mariadb_slow_queries(
		site=name,
		start_datetime=system_time(start),
		stop_datetime=system_time(end),
		max_lines=SLOW_QUERY_LINES,
		normalize_queries=True,
	)
	rows = sorted(result["data"], key=lambda row: row["duration"], reverse=True)
	# The example is a raw query, and its values are the site's data
	return [
		{key: value for key, value in row.items() if key != "example"}
		for row in rows[: min(max(int(max_queries), 1), 100)]
	]


@mcp_whitelist()
@frappe.whitelist()
@protected("Site")
@site.feature("monitor_access", site_key="name")
def deadlocks(name: str, start: str, end: str) -> list[dict]:
	"""Site: its database's deadlocks in a window. Each has the query that waited, the query holding the lock, and their tables, with the values replaced by ?. Needs monitor access on the plan.

	Args:
		name: The site's name, such as "example.frappe.cloud".
		start: Start of the window, ISO 8601, such as "2026-12-07T05:00:00Z".
		end: End of the window, ISO 8601.
	"""
	rows = deadlock_report(
		site=name,
		start_datetime=parse_iso_datetime(start),
		stop_datetime=parse_iso_datetime(end),
		max_log_size=DEADLOCK_LOGS,
	)
	# The report gives each deadlock as the waiting row, the holding row and a blank row
	return [
		{"time": waiting["timestamp"], "waiting": deadlock_side(waiting), "holding": deadlock_side(holding)}
		for waiting, holding in zip(rows[0::3], rows[1::3], strict=False)
	]


def deadlock_side(row: dict) -> dict:
	return {"table": row["table"], "query": normalize_query(row["query"] or "")}


def system_time(value: str) -> datetime:
	"""An ISO 8601 time as the system time zone's wall clock, which the slow query report reads."""
	moment = parse_iso_datetime(value)
	if moment.tzinfo is None:
		return moment
	return moment.astimezone(pytz_timezone(get_system_timezone())).replace(tzinfo=None)


# MARKETPLACE - Plausible
@frappe.whitelist(allow_guest=True)
@protected("Marketplace App")
def plausible_analytics(name: str):
	response = {}
	settings = frappe.get_single("Press Settings")
	api_endpoints = {
		"aggregate": "/api/v1/stats/aggregate",
		"timeseries": "/api/v1/stats/timeseries",
	}
	params = {
		"site_id": settings.plausible_site_id,
		"period": "30d",
		"metrics": "visitors,pageviews",
		"filters": f"visit:page==/marketplace/apps/{name}",
	}
	headers = {"Authorization": f"Bearer {settings.get_password('plausible_api_key')}"}

	for api_type, endpoint in api_endpoints.items():
		res = requests.get(settings.plausible_url + endpoint, params=params, headers=headers)
		if res.status_code == 200 and res.json().get("results"):
			res = res.json().get("results")
			if api_type == "aggregate":
				response.update({"agg_pageviews": res["pageviews"], "agg_visitors": res["visitors"]})
			elif api_type == "timeseries":
				pageviews = [{"value": d["pageviews"], "date": d["date"]} for d in res]
				unique_visitors = [{"value": d["visitors"], "date": d["date"]} for d in res]
				response.update({"pageviews": pageviews, "visitors": unique_visitors})

	response["weekly_installs"] = get_weekly_installs(name)
	return response


def get_weekly_installs(app: str) -> list[dict]:
	activity = frappe.qb.DocType("Site Activity")
	return (
		frappe.qb.from_(activity)
		.select(DateFormat(activity.creation, "%Y-%m-%d").as_("date"), Count("*").as_("value"))
		.where(activity.action == "Install App")
		.where(activity.creation >= frappe.utils.add_to_date(frappe.utils.today(), weeks=-8))
		.where(activity.reason == app)
		.groupby(Week(activity.creation))
		.orderby("date")
		.run(as_dict=True)
	)


def get_doctype_name(table_name: str) -> str:
	return table_name.removeprefix("tab")


@frappe.whitelist()
@protected("Site")
def mariadb_add_suggested_index(name: str, table: str, column: str):
	check_action("Site", name, SiteActions.DevTools)
	record_exists = frappe.db.exists(
		"Agent Job",
		{
			"site": name,
			"status": ["in", ["Undelivered", "Running", "Pending"]],
			"job_type": "Add Database Index",
		},
	)
	if record_exists:
		frappe.throw("There is already a pending job for Add Database Index. Please wait until finished.")
	doctype = get_doctype_name(table)
	site = frappe.get_cached_doc("Site", name)
	agent = Agent(site.server)
	agent.add_database_index(site, doctype=doctype, columns=[column])
