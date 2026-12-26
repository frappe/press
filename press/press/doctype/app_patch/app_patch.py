# Copyright (c) 2024, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import json
import re
import typing
from typing import Any, TypedDict

import frappe
from frappe.model.document import Document

from press.agent import Agent
from press.api.client import dashboard_whitelist
from press.utils.external_url import fetch_public_url

# What every unified diff has and a JSON metadata document, an HTML error page
# or a redirect body does not: a hunk header, under a header naming the file it
# applies to. `git diff --binary` carries neither, so it is matched on its own.
HUNK_HEADER = re.compile(r"^@@ -\d+(,\d+)? \+\d+(,\d+)? @@", re.MULTILINE)
FILE_HEADER = re.compile(r"^(diff --git |--- |\+\+\+ )", re.MULTILINE)
BINARY_PATCH = re.compile(r"^GIT binary patch$", re.MULTILINE)


class PatchConfig(TypedDict):
	patch: str | None
	filename: str
	patch_url: str
	build_assets: bool
	patch_bench: str
	patch_all_benches: bool
	patch_latest_deploy: bool


class AgentPatchConfig(TypedDict):
	patch: str
	filename: str
	build_assets: bool
	revert: bool


if typing.TYPE_CHECKING:
	from press.press.doctype.agent_job.agent_job import AgentJob


class AppPatch(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		app: DF.Link
		app_release: DF.Link
		bench: DF.Link
		build_assets: DF.Check
		filename: DF.Data
		group: DF.Link
		name: DF.Int | None
		patch: DF.Code
		status: DF.Literal["Not Applied", "In Process", "Failed", "Applied", "Archived"]
		team: DF.Link
		url: DF.Data | None
	# end: auto-generated types

	dashboard_fields = [  # noqa: RUF012
		"name",
		"app",
		"app_release",
		"patch",
		"filename",
		"bench",
		"group",
		"build_assets",
		"url",
		"status",
	]

	def validate(self):
		self.validate_bench()

	def validate_bench(self):
		if frappe.get_value("Bench", self.bench, "status") == "Active":
			return
		frappe.throw(f"Bench {self.bench} is not Active, patch cannot be applied")

	def before_insert(self):
		patches = frappe.get_all(
			"App Patch",
			fields=["name", "filename", "status"],
			filters={"bench": self.bench, "app": self.app, "patch": self.patch},
			limit=1,
		)
		if not patches:
			return

		existing = patches[0]
		frappe.throw(
			f"Patch already exists for {self.bench} and app {self.app}: "
			f"App Patch {existing.name} ({existing.filename}), status {existing.status}"
		)

	def after_insert(self):
		self.apply_patch()

	@dashboard_whitelist()
	def delete(self):
		super().delete()

	@dashboard_whitelist()
	def apply_patch(self):
		self.patch_app(revert=False)

	@dashboard_whitelist()
	def revert_patch(self):
		self.patch_app(revert=True)

	@frappe.whitelist()
	def delete_patch(self):
		if self.status not in ("Not Applied", "Failed"):
			frappe.throw(
				f"Cannot delete patch if status is not 'Not Applied' or 'Failed'. Current status is '{self.status}'"
			)

		self.delete()

	def patch_app(self, revert: bool):
		server = frappe.db.get_value("Bench", self.bench, "server")
		data = dict(
			patch=self.patch,
			filename=self.filename,
			build_assets=self.build_assets,
			revert=revert,
		)
		Agent(server).patch_app(self, data)
		self.status = "In Process"
		self.save()

	@staticmethod
	def process_patch_app(agent_job: "AgentJob"):
		if not agent_job.reference_name:
			return
		request_data = json.loads(agent_job.request_data)
		app_patch = AppPatch("App Patch", agent_job.reference_name, for_update=True)

		revert = request_data.get("revert")
		# A job that never reached the agent changed nothing on the bench
		failed = agent_job.status in ("Failure", "Delivery Failure")
		if failed and revert:
			app_patch.status = "Applied"
		elif failed and not revert:
			app_patch.status = "Failed"
		elif agent_job.status == "Success" and revert:
			app_patch.status = "Not Applied"
		elif agent_job.status == "Success" and not revert:
			app_patch.status = "Applied"
		else:
			app_patch.status = "In Process"

		app_patch.save()

	@frappe.whitelist()
	def revert_all_patches(self):
		# TODO: Agent job: git reset RELEASE_COMMIT --hard
		pass


def create_app_patch(
	release_group: str,
	app: str,
	team: str,
	patch_config: PatchConfig,
) -> list[Any | None]:
	patch = get_patch(patch_config)
	benches = get_benches(release_group, patch_config)
	patches = []

	for bench in benches:
		doc_dict = dict(
			doctype="App Patch",
			patch=patch,
			bench=bench,
			group=release_group,
			app=app,
			team=team,
			app_release=get_app_release(bench, app),
			url=patch_config.get("patch_url"),
			filename=patch_config.get("filename"),
			build_assets=patch_config.get("build_assets"),
		)

		app_patch: AppPatch = frappe.get_doc(doc_dict)
		app_patch.insert()
		patches.append(app_patch.name)

	return patches


def get_patch(patch_config: PatchConfig) -> str:
	patch = patch_config.get("patch") or fetch_public_url(patch_config["patch_url"])
	validate_patch(patch)
	return patch


def validate_patch(patch: str):
	"""Refuse anything that is not a unified diff.

	This is not what makes fetching a URL safe — `fetch_public_url` is. It
	matters because that check resolves the host and then connects, and a name
	that answers differently in between still lands wherever it likes. Whatever
	comes back is stored in `patch`, which the dashboard reads back, so it is
	worth making the body parse as a diff before it gets that far.

	Read the text and nothing else. Handing it to `git apply --check` or
	`patch --dry-run` to find out would be running untrusted input to validate
	untrusted input.
	"""
	if BINARY_PATCH.search(patch):
		return

	if not (FILE_HEADER.search(patch) and HUNK_HEADER.search(patch)):
		frappe.throw(
			"This does not look like a patch. Expected a unified diff, "
			"with a file header and at least one @@ hunk.",
			frappe.ValidationError,
		)


def get_benches(release_group: str, patch_config: PatchConfig) -> list[str]:
	patch_all_benches = patch_config.get("patch_all_benches")
	patch_latest_deploy = patch_config.get("patch_latest_deploy")

	if not patch_all_benches and not patch_latest_deploy:
		return [patch_config["patch_bench"]]

	if patch_latest_deploy:
		latest_deploy_candidate = frappe.db.get_value(
			"Deploy Candidate",
			filters={"group": release_group},
			order_by="creation desc",
			pluck="name",
		)
		return frappe.get_all(
			"Bench",
			filters={"status": "Active", "group": release_group, "candidate": latest_deploy_candidate},
			pluck="name",
		)

	return frappe.get_all(
		"Bench",
		filters={"status": "Active", "group": release_group},
		pluck="name",
	)


def get_app_release(bench: str, app: str) -> str:
	return frappe.get_all(
		"Bench App",
		fields=["release"],
		filters={"parent": bench, "app": app},
		pluck="release",
	)[0]
