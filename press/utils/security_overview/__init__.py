# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""The data of the dashboard's Security page.

Each section reads what Press already knows, and lists the steps that its rows still need.
"""

from __future__ import annotations

from press.utils import is_admin_user, is_team_owner
from press.utils.user import is_system_manager

from .access import Access
from .activity import get_activity
from .people import People, get_own_steps
from .servers import Servers
from .sites import Sites
from .step import PRIORITIES


class SecurityOverview:
	def __init__(self, team: str):
		self.team = team
		self.sees_team = is_team_owner(team) or is_admin_user(team) or is_system_manager()

	def as_dict(self) -> dict:
		sections: dict[str, Sites | Servers | People | Access] = {
			"sites": Sites(self.team),
			"servers": Servers(self.team),
		}
		if self.sees_team:
			sections |= {"people": People(self.team), "access": Access(self.team)}
		steps = [
			*get_own_steps(self.team),
			*(step for section in sections.values() for step in section.steps()),
		]
		return {
			**{name: section.data for name, section in sections.items()},
			"steps": sorted(steps, key=lambda step: PRIORITIES.index(step["priority"])),
			"activity": get_activity(self.team, with_support_access=self.sees_team),
		}
