"""The data the live-load build scheduler passes between its steps.

Prometheus signals -> FreeCapacity -> Room (less ramping builds) -> score with SpeedWeights -> Assignments
"""

from __future__ import annotations

import typing

if typing.TYPE_CHECKING:
	from datetime import datetime

# Server name -> share of its capacity left before a threshold: 1 is idle, 0 is full
FreeCapacity = dict[str, float]
# Server name -> free capacity less the ramp cost of each ramping build. Can drop below 0.
Room = dict[str, float]
# Server name -> how fast its recent builds ran against the slowest server's: 1 for the slowest
SpeedWeights = dict[str, float]
# Build name -> the server it goes to
Assignments = dict[str, str]


class Thresholds(typing.TypedDict):
	"""Load at which a server counts as full, per signal, from 0 to 1"""

	io: float
	cpu: float
	memory: float


class Signals(typing.TypedDict):
	"""A server's load from Prometheus over the last 5 minutes, from 0 to 1"""

	io_busy: float
	cpu: float
	memory: float


class SchedulerSettings(typing.TypedDict):
	thresholds: Thresholds
	ramp_window: int  # minutes
	speed_window: int  # hours
	ramp_cost: float
	affinity_window: int  # hours


class WaitingBuild(typing.TypedDict):
	"""A Deploy Candidate Build waiting for a server"""

	name: str
	platform: str
	group: str | None
	no_cache: int


class ActiveBuild(typing.TypedDict):
	"""A Deploy Candidate Build a server has taken and not finished"""

	status: typing.Literal["Pending", "Preparing", "Running"]
	build_start: datetime | None
