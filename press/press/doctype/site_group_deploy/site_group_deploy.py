# Copyright (c) 2024, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

import frappe
from frappe.model.document import Document

<<<<<<< HEAD
=======
from press.guards import role_guard
from press.press.doctype.site_plan.site_plan import (
	get_cheapest_private_bench_plan,
	validate_site_plan_is_enabled,
)

>>>>>>> 1ef3c6f (feat(press-role): Let a role create sites and benches on its servers)

class SiteGroupDeploy(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from press.press.doctype.site_group_deploy_app.site_group_deploy_app import SiteGroupDeployApp

		apps: DF.Table[SiteGroupDeployApp]
		auto_provision_bench: DF.Check
		bench: DF.Link | None
		cluster: DF.Link
		provider: DF.Link | None
		release_group: DF.Link | None
		server: DF.Link | None
		site: DF.Link | None
		site_plan: DF.Link | None
		status: DF.Literal[
			"Pending",
			"Deploying Bench",
			"Bench Deployed",
			"Bench Deploy Failed",
			"Creating Site",
			"Site Created",
			"Site Creation Failed",
		]
		subdomain: DF.Data
		team: DF.Link
		version: DF.Link | None
	# end: auto-generated types

	dashboard_fields = ("status", "site", "release_group")

	def before_insert(self):
		self.check_if_team_can_create_site()
		self.set_latest_version()
		self.check_if_rg_or_site_exists()

	def after_insert(self):
		if self.release_group:
			return

		group = self.create_release_group()

		self.status = "Deploying Bench"
		self.save()

		group.initial_deploy()

	def set_latest_version(self):
		if self.version:
			return

		self.version = frappe.db.get_value("Frappe Version", {"status": "stable"}, order_by="number desc")

	def check_if_team_can_create_site(self):
		team = frappe.get_doc("Team", self.team)
		[allow_creation, why] = team.can_create_site()
		if not allow_creation:
			frappe.throw(why)

	def check_if_rg_or_site_exists(self):
		from press.press.doctype.site.site import Site

		if frappe.db.exists("Release Group", {"title": self.subdomain}):
			frappe.throw(f"Release Group with title {self.subdomain} already exists")

		domain = frappe.db.get_single_value("Press Settings", "domain")
		if Site.exists(self.subdomain, domain):
			frappe.throw(f"Site with subdomain {self.subdomain} already exists")

	def get_optimal_server_for_private_bench(self):
		Server = frappe.qb.DocType("Server")
		server = (
			frappe.qb.from_(Server)
			.select(Server.name)
			.where(
				(Server.status == "Active")
				& (Server.cluster == self.cluster)
				& (Server.provider == self.provider)
				& (Server.public == 1)
				& (Server.exclude_for_scheduling == 0)
			)
			.orderby(Server.use_for_new_benches, order=frappe.qb.desc)
		).run(pluck=True)

		return server[0] if server else None

	def create_release_group(self):
		from press.press.doctype.release_group.release_group import (
			new_release_group,
		)

		apps = [{"app": app.app, "source": app.source} for app in self.apps]

		if not self.server and self.auto_provision_bench and self.provider:
			self.server = self.get_optimal_server_for_private_bench()

		group = new_release_group(
			title=self.subdomain,
			version=self.version,
			apps=apps,
			team=self.team,
			cluster=self.cluster,
			server=self.server or None,
			check_dependent_apps=True,
		)

		self.release_group = group.name
		self.save()

		return group

	def create_site(self):
		site_plan = self.site_plan
		if not (site_plan and self.auto_provision_bench):
			cheapest_private_bench_plan = frappe.db.get_value(
				"Site Plan",
				{
					"private_benches": 1,
					"document_type": "Site",
					"price_inr": ["!=", 0],
					"price_usd": ["!=", 0],
				},
				order_by="price_inr asc",
			)
			site_plan = cheapest_private_bench_plan

		apps = [{"app": app.app} for app in self.apps]
		app_plan_map = {app.app: {"name": app.plan} for app in self.apps if app.plan}

		try:
			site = frappe.get_doc(
				{
					"doctype": "Site",
					"team": self.team,
					"subdomain": self.subdomain,
					"apps": apps,
					"cluster": self.cluster,
					"release_group": self.release_group,
					"bench": self.bench,
					"domain": frappe.db.get_single_value("Press Settings", "domain"),
					"subscription_plan": site_plan,
					"app_plans": app_plan_map,
				}
			).insert()

			self.site = site.name
			self.status = "Creating Site"
			# A job creates the site, so grant it to the member who asked for it.
			role_guard.creation.grant(site, self.owner, self.team)

		except frappe.exceptions.ValidationError:
			self.status = "Site Creation Failed"

		self.save()

	def update_site_group_deploy_on_deploy_failure(self, deploy):
		if deploy and deploy.status == "Failure":
			self.status = "Bench Deploy Failed"
			self.save()

	def update_site_group_deploy_on_process_job(self, job):
		if job.job_type == "New Bench":
			if job.status == "Success":
				self.bench = job.bench
				self.status = "Bench Deployed"
				self.save()
				self.create_site()

			elif job.status == "Failure":
				self.status = "Bench Deploy Failed"
				self.save()

		elif job.job_type == "New Site":
			if job.status == "Success":
				self.status = "Site Created"
				self.save()
			elif job.status == "Failure":
				self.status = "Site Creation Failed"
				self.save()
