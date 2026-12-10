import datetime
import re
from enum import Enum

import frappe

from press.api.site import protected
from press.mcp.whitelist import mcp_whitelist

# Console logs keep what was typed, secrets included; monitor.json is every request with its IP
HIDDEN_LOGS = ("ipython", "monitor.json")
LOG_LINES = 300
MAX_LOG_LINES = 2000
MAX_LOG_CHARS = 60_000
MAX_SEARCH_CHARS = 200


class LOG_TYPE(Enum):
	SITE = "site"
	BENCH = "bench"


def bench_log_formatter(log_entries: list) -> list:
	"""
	Formats bench logs by extracting timestamp, level, and description.

	Args:
		log_entries (list): A list of log entries, where each entry is a string.

	Returns:
		list: A list of dictionaries, where each dictionary represents a formatted log entry.
	"""

	if not log_entries:
		return []  # Return empty list if no log entries

	formatted_logs = []
	for entry in log_entries:
		date, time, level, *description_parts = entry.split(" ")
		description = " ".join(description_parts)

		formatted_time = datetime.datetime.strptime(f"{date} {time}", "%Y-%m-%d %H:%M:%S,%f").strftime(
			"%Y-%m-%d %H:%M:%S"
		)

		formatted_logs.append({"level": level, "time": formatted_time, "description": description})

	return formatted_logs


def worker_log_formatter(log_entries: list) -> list:
	"""
	Formats worker logs by extracting timestamp, level, and description.

	Args:
		log_entries (list): A list of log entries, where each entry is a string.

	Returns:
		list: A list of dictionaries, where each dictionary represents a formatted log entry.
	"""

	if not log_entries:
		return []  # Return empty list if no log entries

	formatted_logs = []
	for entry in log_entries:
		date, time, *description_parts = entry.split(" ")
		description = " ".join(description_parts)

		try:
			formatted_time = datetime.datetime.strptime(f"{date} {time}", "%Y-%m-%d %H:%M:%S,%f").strftime(
				"%Y-%m-%d %H:%M:%S"
			)
		except ValueError:
			formatted_time = ""

		formatted_logs.append({"time": formatted_time, "description": description})

	return formatted_logs


def frappe_log_formatter(log_entries: list) -> list:
	"""
	Formats frappe logs by extracting timestamp, level, and description.

	Args:
		log_entries (list): A list of log entries, where each entry is a string.

	Returns:
		list: A list of dictionaries, where each dictionary represents a formatted log entry.
	"""

	if not log_entries:
		return []  # Return empty list if no log entries

	formatted_logs = []
	for entry in log_entries:
		date, time, level, *description_parts = entry.split(" ")
		description = " ".join(description_parts)

		formatted_time = datetime.datetime.strptime(f"{date} {time}", "%Y-%m-%d %H:%M:%S,%f").strftime(
			"%Y-%m-%d %H:%M:%S"
		)

		formatted_logs.append({"level": level, "time": formatted_time, "description": description})

	return formatted_logs


def database_log_formatter(log_entries: list) -> list:
	"""
	Formats database logs by extracting timestamp, level, and description.

	Args:
		log_entries (list): A list of log entries, where each entry is a string.

	Returns:
		list: A list of dictionaries, where each dictionary represents a formatted log entry.
	"""

	if not log_entries:
		return []  # Return empty list if no log entries

	formatted_logs = []
	for entry in log_entries:
		date, time, level, *description_parts = entry.split(" ")
		description = " ".join(description_parts)

		formatted_time = datetime.datetime.strptime(f"{date} {time}", "%Y-%m-%d %H:%M:%S,%f").strftime(
			"%Y-%m-%d %H:%M:%S"
		)

		formatted_logs.append({"level": level, "time": formatted_time, "description": description})

	return formatted_logs


def scheduler_log_formatter(log_entries: list) -> list:
	"""
	Formats scheduler logs by extracting timestamp, level, and description.

	Args:
		log_entries (list): A list of log entries, where each entry is a string.

	Returns:
		list: A list of dictionaries, where each dictionary represents a formatted log entry.
	"""

	if not log_entries:
		return []  # Return empty list if no log entries

	formatted_logs = []
	for entry in log_entries:
		date, time, level, *description_parts = entry.split(" ")
		description = " ".join(description_parts)

		# TODO: formatted time goes invalid
		formatted_time = datetime.datetime.strptime(f"{date} {time}", "%Y-%m-%d %H:%M:%S,%f").strftime(
			"%Y-%m-%d %H:%M:%S"
		)

		formatted_logs.append({"level": level, "time": formatted_time, "description": description})

	return formatted_logs


def redis_log_formatter(log_entries: list) -> list:
	"""
	Formats redis logs by extracting timestamp, level, and description.

	Args:
		log_entries (list): A list of log entries, where each entry is a string.

	Returns:
		list: A list of dictionaries, where each dictionary represents a formatted log entry.
	"""

	if not log_entries:
		return []  # Return empty list if no log entries

	formatted_logs = []
	for entry in log_entries:
		_, day, month, year, time, *description_parts = entry.split(" ")
		description = " ".join(description_parts)

		formatted_time = datetime.datetime.strptime(
			f"{year}-{month}-{day} {time}", "%Y-%b-%d %H:%M:%S.%f"
		).strftime("%Y-%m-%d %H:%M:%S")

		formatted_logs.append({"time": formatted_time, "description": description})

	return formatted_logs


def web_error_log_formatter(log_entries: list) -> list:
	"""
	Formats web error logs by extracting timestamp, level, and description.

	Args:
		log_entries (list): A list of log entries, where each entry is a string.

	Returns:
		list: A list of dictionaries, where each dictionary represents a formatted log entry.
	"""

	if not log_entries:
		return []  # Return empty list if no log entries

	# Regular expression pattern to match log entries specific to web.error logs
	regex = r"\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} [+-]\d{4})\] \[(\d+)\] \[(\w+)\] (.*)"

	formatted_logs = []
	for entry in log_entries:
		match = re.match(regex, entry)
		if not match:
			formatted_logs.append({"description": entry})  # Unparsable entry
			continue

		# Extract groups from the match
		date, _, level, description_parts = match.groups()
		description = "".join(description_parts)

		# Format date using strftime for cnsistency (no external libraries needed)
		formatted_time = datetime.datetime.strptime(date, "%Y-%m-%d %H:%M:%S %z").strftime(
			"%Y-%m-%d %H:%M:%S"
		)

		formatted_logs.append({"level": level, "time": formatted_time, "description": description})

	return formatted_logs


def monitor_json_log_formatter(log_entries: list) -> list:
	"""
	Formats monitor.json logs by extracting timestamp, level, and description.

	Args:
		log_entries (list): A list of log entries, where each entry is a string.

	Returns:
		list: A list of dictionaries, where each dictionary represents a formatted log entry.
	"""

	if not log_entries:
		return []  # Return empty list if no log entries

	formatted_logs = []
	for entry in log_entries:
		try:
			timestamp_key = '"timestamp":"'
			timestamp_start = entry.index(timestamp_key) + len(timestamp_key)
			timestamp_end = entry.index('"', timestamp_start)
			time = entry[timestamp_start:timestamp_end]
			formatted_time = datetime.datetime.strptime(time, "%Y-%m-%d %H:%M:%S.%f").strftime(
				"%Y-%m-%d %H:%M:%S"
			)

			formatted_logs.append({"time": formatted_time, "description": entry})
		except ValueError:
			formatted_logs.append({"description": entry})

	return formatted_logs


def ipython_log_formatter(log_entries: list) -> list:
	"""
	Formats ipython logs by extracting timestamp, level, and description.

	Args:
		log_entries (list): A list of log entries, where each entry is a string.

	Returns:
		list: A list of dictionaries, where each dictionary represents a formatted log entry.
	"""

	if not log_entries:
		return []  # Return empty list if no log entries

	formatted_logs = []
	for entry in log_entries:
		date, time, level, *description_parts = entry.split(" ")
		description = " ".join(description_parts)

		formatted_time = datetime.datetime.strptime(f"{date} {time}", "%Y-%m-%d %H:%M:%S,%f").strftime(
			"%Y-%m-%d %H:%M:%S"
		)

		formatted_logs.append({"level": level, "time": formatted_time, "description": description})

	return formatted_logs


def fallback_log_formatter(log_entries: list) -> list:
	"""
	Fallback formatter for logs that don't have a specific formatter.

	Args:
		log_entries (list): A list of log entries, where each entry is string.

	Returns:
		list: A list of dictionaries, where each dictionary represents a formatted log entry.
	"""

	formatted_logs = []
	for entry in log_entries:
		formatted_logs.append({"description": entry})

	return formatted_logs


FORMATTER_MAP = {
	"bench": bench_log_formatter,
	"worker": worker_log_formatter,
	"frappe": frappe_log_formatter,
	"ipython": ipython_log_formatter,
	"database": database_log_formatter,
	"redis-cache": redis_log_formatter,
	"redis-queue": redis_log_formatter,
	"scheduler": scheduler_log_formatter,
	"web.error": web_error_log_formatter,
	"worker.error": worker_log_formatter,
	"monitor.json": monitor_json_log_formatter,
}


@frappe.whitelist()
@protected(["Site", "Bench"])
def get_log(log_type: LOG_TYPE, doc_name: str, log_name: str) -> list:
	MULTILINE_LOGS = ("database.log", "scheduler.log", "worker", "ipython", "frappe.log")

	log = get_raw_log(log_type, doc_name, log_name)

	log_entries = []
	for k, v in log.items():  # type: ignore
		if k == log_name:
			if v == "":
				return []
			if log_name.startswith(MULTILINE_LOGS):
				# split line if nextline starts with timestamp
				log_entries = re.split(r"\n(?=\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", v)
				break

			log_entries = v.strip().splitlines()
			break

	return format_log(log_name, log_entries)


def get_raw_log(log_type: LOG_TYPE, doc_name: str, log_name: str) -> list:
	if log_type == LOG_TYPE.BENCH:
		return frappe.get_doc("Bench", doc_name).get_server_log(log_name)
	if log_type == LOG_TYPE.SITE:
		return frappe.get_doc("Site", doc_name).get_server_log(log_name)
	return frappe.throw("Invalid log type")  # nosemgrep


def format_log(log_name: str, log_entries: list) -> list:
	log_key = get_log_key(log_name)
	if log_key in FORMATTER_MAP:
		return FORMATTER_MAP[log_key](log_entries)
	return fallback_log_formatter(log_entries)


def get_log_key(log_name: str) -> str:
	# if the log file has a number at the end, it's a rotated log
	# and we don't need to consider the number for formatter mapping
	if log_name[-1].isdigit():
		log_name = log_name.rsplit(".", 1)[0]

	return log_name.rsplit(".", 1)[0]


@mcp_whitelist()
@frappe.whitelist()
@protected(["Site", "Bench"])
def list_logs(log_type: str, doc_name: str) -> list[dict]:
	"""Site or bench: its log files, newest first, with their size in KB and when they last changed. Read one with log_browser_read_log.

	A site has its own logs, such as frappe.log and database.log. A bench has the logs that its sites share, such as web.error.log, worker.error.log and scheduler.log.

	Args:
		log_type: "site" or "bench".
		doc_name: The site's name, such as "example.frappe.cloud", or the bench's name, such as "bench-1234-000002-f1".
	"""
	logs = log_document(log_type, doc_name).server_logs or []
	return [log for log in logs if not is_hidden(log.get("name", ""))]


@mcp_whitelist()
@frappe.whitelist()
@protected(["Site", "Bench"])
def read_log(log_type: str, doc_name: str, log_name: str, search: str = "", lines: int = LOG_LINES) -> dict:
	"""Site or bench: the last lines of a log file, or its last lines that hold a text. Use it for tracebacks and errors that the metrics don't explain.

	Args:
		log_type: "site" or "bench".
		doc_name: The site's or the bench's name.
		log_name: A log's name from log_browser_list_logs, such as "worker.error.log".
		search: Keep only lines that hold this text, case ignored, such as "Traceback" or a doctype's name.
		lines: How many lines to keep, from the end. 300 by default, 2000 at most.
	"""
	if is_hidden(log_name):
		frappe.throw(f"{log_name} isn't readable here. Pick another log from log_browser_list_logs.")
	lines = min(max(int(lines or LOG_LINES), 1), MAX_LOG_LINES)
	search = (search or "")[:MAX_SEARCH_CHARS]
	log = log_document(log_type, doc_name).get_server_log(log_name, lines, search or None) or {}
	text = log.get(log_name) or ""
	return {"log": log_name, **window(text, lines, search)}


def log_document(log_type: str, doc_name: str):
	if log_type not in (LOG_TYPE.SITE.value, LOG_TYPE.BENCH.value):
		frappe.throw('Pass log_type as "site" or "bench".')
	return frappe.get_doc("Site" if log_type == LOG_TYPE.SITE.value else "Bench", doc_name)


def is_hidden(log_name: str) -> bool:
	return log_name.startswith(HIDDEN_LOGS)


def window(text: str, lines: int, search: str) -> dict:
	"""The last lines that hold `search`, within a character limit. An older agent sends the whole log."""
	kept = text.splitlines()
	if search:
		kept = [line for line in kept if search.lower() in line.lower()]
	kept = kept[-lines:]
	cut = False
	while kept and sum(len(line) + 1 for line in kept) > MAX_LOG_CHARS:
		kept = kept[len(kept) // 4 or 1 :]
		cut = True
	return {"lines": len(kept), "cut_to_fit": cut, "text": "\n".join(kept)}
