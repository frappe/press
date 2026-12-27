# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

from collections import Counter

import frappe
from frappe import _
from frappe.query_builder.functions import Coalesce

from press.guards import role_guard

from .activity import get_key_changes
from .step import Step, count, get_target


class Sites:
	def __init__(self, team: str):
		self.team = team
		self.data = self.get_sites()

	def get_sites(self) -> list[frappe._dict]:
		from press.press.doctype.site_update.site_update import benches_with_available_update

		sites = self.get_query().run(as_dict=True)
		outdated_benches = set(benches_with_available_update())
		database_users = self.get_database_users()
		key_changes = self.get_key_changes()
		for site in sites:
			site.update_available = site.pop("bench") in outdated_benches
			site.is_unsupported = site.pop("version_status") == "End of Life"
			site.database_users = database_users[site.name]
			site.encryption_key_changed_on = key_changes.get(site.name)
		return sorted(
			sites, key=lambda site: (not site.is_unsupported, not site.update_available, site.label)
		)

	def get_query(self):
		from press.press.doctype.cluster.cluster import archived_clusters

		Site = frappe.qb.DocType("Site")
		Group = frappe.qb.DocType("Release Group")
		Version = frappe.qb.DocType("Frappe Version")
		query = (
			frappe.qb.from_(Site)
			.left_join(Group)
			.on(Group.name == Site.group)
			.left_join(Version)
			.on(Version.name == Group.version)
			.select(Site.name, Site.bench, Group.version, Version.status.as_("version_status"))
			.select(Coalesce(Site.host_name, Site.name).as_("label"))
			.where((Site.team == self.team) & (Site.status != "Archived"))
			.where(Site.cluster.notin(archived_clusters()))
		)
		return role_guard.filter_permitted(query, "Site", Site.name)

	def get_database_users(self) -> Counter:
		"""The number of active database users of each site."""
		filters = {"team": self.team, "status": "Active"}
		return Counter(frappe.get_all("Site Database User", filters, pluck="site"))

	def get_key_changes(self) -> dict:
		return {change.site: change.creation for change in reversed(get_key_changes(self.team))}

	def steps(self) -> list[Step]:
		unsupported = [site for site in self.data if site.is_unsupported]
		outdated = [site for site in self.data if site.update_available and not site.is_unsupported]
		steps: list[Step] = []
		if unsupported:
			steps.append(
				Step(
					priority="High",
					title=count(unsupported, "site runs", "sites run") + " an unsupported Frappe version",
					text=_("These versions get no security fixes. Upgrade to a supported version."),
					target=get_target("sites", unsupported),
				)
			)
		if outdated:
			steps.append(
				Step(
					priority="Medium",
					title=count(outdated, "site has", "sites have") + " an update waiting",
					text=_("Updates can contain security fixes, so install them soon."),
					target=get_target("sites", outdated),
				)
			)
		return steps
