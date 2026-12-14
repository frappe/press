# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Durations on the deletion request, to see which part of a deletion is slow in production."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING

import frappe

if TYPE_CHECKING:
	from collections.abc import Iterator

# Most columns take milliseconds. Record only the columns that a person would look into.
SLOW_COLUMN_SECONDS = 5

STEP_TIMING = "Team Deletion Step Timing"


@dataclass
class Timing:
	rows: int = 0


@contextmanager
def record_duration(request: str, step: str, min_seconds: float = 0) -> Iterator[Timing]:
	"""Add a row to the step timings of the request when the block ends.

	A failed or timed out block records nothing, because the failure has its own comment. The row
	commits with the next commit of the caller, together with the progress it describes. A raw
	insert, because the worker writes the request with db_set and never saves it.
	"""
	start = monotonic()
	timing = Timing()
	yield timing
	seconds = monotonic() - start
	if seconds < min_seconds:
		return
	parent = {"parenttype": "Team Deletion Request", "parent": request, "parentfield": "step_timings"}
	row = {"doctype": STEP_TIMING, "step": step, "duration": round(seconds, 1), "rows": timing.rows}
	row["idx"] = frappe.db.count(STEP_TIMING, parent) + 1
	frappe.get_doc(row | parent).db_insert()
