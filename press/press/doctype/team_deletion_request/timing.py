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


@dataclass
class Timing:
	rows: int | None = None


@contextmanager
def record_duration(request: str, label: str, min_seconds: float = 0) -> Iterator[Timing]:
	"""Comment the duration on the request when the block ends.

	A failed or timed out block records nothing, because the failure has its own comment. The
	comment commits with the next commit of the caller, together with the progress it describes.
	"""
	start = monotonic()
	timing = Timing()
	yield timing
	seconds = monotonic() - start
	if seconds < min_seconds:
		return
	text = f"{label} took {seconds:.1f} s"
	if timing.rows is not None:
		text += f" for {timing.rows} row" + ("" if timing.rows == 1 else "s")
	comment = {"doctype": "Comment", "comment_type": "Info", "content": text}
	comment |= {"reference_doctype": "Team Deletion Request", "reference_name": request}
	frappe.get_doc(comment).insert(ignore_permissions=True)
