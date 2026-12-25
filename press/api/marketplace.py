# Copyright (c) 2021, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

import json
from typing import TYPE_CHECKING

import frappe
from frappe import _
from frappe.core.utils import find

from press.api.bench import options
from press.api.client import is_owned_by_team, raise_not_permitted
from press.api.site import (
	is_marketplace_app_source,
	is_prepaid_marketplace_app,
	protected,
)
from press.press.doctype.app.app import new_app as new_app_doc
from press.press.doctype.github_installation.github_installation import validate_team_can_use_repository
from press.press.doctype.marketplace_app.marketplace_app import (
	MarketplaceApp,
	get_plans_for_app,
	get_total_installs_by_app,
)
from press.utils import docs, get_app_tag, get_current_team, get_last_doc, is_user_part_of_team, unique
from press.utils.billing import get_frappe_io_connection

if TYPE_CHECKING:
	from press.marketplace.doctype.marketplace_app_plan.marketplace_app_plan import MarketplaceAppPlan
	from press.press.doctype.app_release.app_release import AppRelease
	from press.press.doctype.app_source.app_source import AppSource


@frappe.whitelist()
def get(app: str) -> dict:
	record = frappe.get_doc("Marketplace App", app)
	return {
		"name": record.name,
		"title": record.title,
		"description": record.description,
		"image": record.image,
		"show_for_new_site": record.show_for_site_creation,
	}


@frappe.whitelist()
def get_install_app_options(marketplace_app: str) -> dict:
	"""Get options for installing a marketplace app"""

	from press.press.doctype.site_plan.site_plan import get_cheapest_private_bench_plan
	from press.utils import get_nearest_cluster

	restricted_site_plan_release_group = frappe.get_all(
		"Site Plan Release Group",
		fields=["parent", "release_group"],
		ignore_permissions=True,
	)
	restricted_site_plans = [x.parent for x in restricted_site_plan_release_group]
	private_site_plan = get_cheapest_private_bench_plan()
	public_site_plan = frappe.db.get_value(
		"Site Plan",
		{
			"enabled": 1,
			"private_benches": 0,
			"document_type": "Site",
			"price_inr": ["!=", 0],
			"name": ["not in", restricted_site_plans],
		},
		order_by="price_inr asc",
	)

	clusters = frappe.db.get_all(
		"Cluster",
		filters={"public": 1},
		fields=["name", "title", "image", "beta"],
	)

	ReleasGroup = frappe.qb.DocType("Release Group")
	ReleasGroupApp = frappe.qb.DocType("Release Group App")
	private_groups = (
		frappe.qb.from_(ReleasGroup)
		.left_join(ReleasGroupApp)
		.on(ReleasGroup.name == ReleasGroupApp.parent)
		.select(ReleasGroup.name, ReleasGroup.title)
		.where(ReleasGroup.enabled == 1)
		.where(ReleasGroup.team == get_current_team())
		.where(ReleasGroup.public == 0)
		.where(ReleasGroupApp.app == marketplace_app)
		.run(as_dict=True)
	)

	for group in private_groups:
		benches = frappe.db.get_all(
			"Bench",
			filters={
				"team": get_current_team(),
				"status": "Active",
				"group": group.name,
			},
			fields=["name", "cluster"],
			order_by="creation desc",
			limit=1,
		)

		group.clusters = frappe.db.get_all(
			"Cluster",
			filters={"public": 1, "name": ("in", [bench.cluster for bench in benches])},
			fields=["name", "title", "image", "beta"],
		)

	app_plans = get_plans_for_app(marketplace_app)

	if not [plan for plan in app_plans if plan["price_inr"] > 0 or plan["price_usd"] > 0]:
		app_plans = []

	return {
		"plans": app_plans,
		"private_site_plan": private_site_plan,
		"public_site_plan": public_site_plan,
		"private_groups": private_groups,
		"clusters": clusters,
		"closest_cluster": get_nearest_cluster(),
		"domain": frappe.db.get_single_value("Press Settings", "domain"),
	}


def site_should_be_created_on_public_bench(apps: list[dict]) -> bool:
	"""Check if site should be created on public bench"""

	public_apps = frappe.db.get_all("Marketplace App", {"frappe_approved": 1}, pluck="name")
	return all(app["app"] in public_apps or app["app"] == "frappe" for app in apps)


def create_site_on_public_bench(
	subdomain: str,
	apps: list[dict],
	cluster: str,
	site_plan: str,
	latest_stable_version: str,
	group: str | None = None,
	trial: bool = False,
) -> dict:
	"""Create site on public bench"""

	app_plans = {app["app"]: app["plan"] for app in apps if hasattr(app, "plan") and app["plan"]}

	if not group:
		restricted_release_groups = frappe.get_all(
			"Site Plan Release Group",
			fields=["release_group"],
			pluck="release_group",
			ignore_permissions=True,
		)

		ReleaseGroup = frappe.qb.DocType("Release Group")
		ReleaseGroupApp = frappe.qb.DocType("Release Group App")
		if group := (
			frappe.qb.from_(ReleaseGroup)
			.join(ReleaseGroupApp)
			.on(ReleaseGroup.name == ReleaseGroupApp.parent)
			.select(ReleaseGroup.name)
			.distinct()
			.where(ReleaseGroupApp.app.isin([app["app"] for app in apps if app["app"] != "frappe"]))
			.where(ReleaseGroup.version == latest_stable_version)
			.where(ReleaseGroup.public == 1)
			.where(ReleaseGroup.enabled == 1)
			.where(ReleaseGroup.name.notin(restricted_release_groups or [""]))
			.orderby(ReleaseGroup.creation, order=frappe.qb.asc)
			.run(as_dict=True)
		):
			group = group[0].name
		else:
			frappe.throw(
				"We couldn't find a compatible bench group for the selected apps. Please make sure the apps share a common Frappe version, or pick a different combination of apps."
			)

	site = frappe.get_doc(
		{
			"doctype": "Site",
			"subdomain": subdomain,
			"subscription_plan": site_plan,
			"apps": [{"app": app["app"]} for app in apps],
			"cluster": cluster,
			"group": group,
			"domain": frappe.db.get_single_value("Press Settings", "domain"),
			"team": get_current_team(),
			"app_plans": app_plans,
		}
	)
	if trial and eligible_for_trial():
		site.trial_end_date = frappe.utils.add_days(None, 14)

	site.insert()

	return site


def eligible_for_trial():
	team = get_current_team()
	return not bool(frappe.db.count("Site", {"team": team}) > 0)


def create_site_on_private_bench(
	subdomain: str,
	apps: list[dict],
	cluster: str,
) -> dict:
	"""Create site on private bench using Site Group Deploy dt"""

	app_names = [app["app"] for app in apps]
	app_names.remove("frappe")

	all_latest_stable_version_supported = frappe.db.get_all(
		"Marketplace App Version",
		{"parent": ("in", app_names)},
		pluck="version",
		order_by="version desc",
	)

	if not all_latest_stable_version_supported:
		frappe.throw(
			"None of the selected apps have a stable release yet. Please choose apps with a published stable version, or contact the app publisher."
		)

	latest_stable_version_supported = sorted(all_latest_stable_version_supported, reverse=True)[0]

	AppSource = frappe.qb.DocType("App Source")
	AppSourceVersion = frappe.qb.DocType("App Source Version")
	frappe_app_source = (
		frappe.qb.from_(AppSource)
		.left_join(AppSourceVersion)
		.on(AppSource.name == AppSourceVersion.parent)
		.select(AppSource.name.as_("source"), AppSource.app, AppSourceVersion.version)
		.where(AppSource.app == "frappe")
		.where(AppSource.public == 1)
		.where(AppSourceVersion.version == latest_stable_version_supported)
		.run(as_dict=True)
	)

	MarketplaceApp = frappe.qb.DocType("Marketplace App")
	MarketplaceAppVersion = frappe.qb.DocType("Marketplace App Version")
	app_sources = (
		frappe.qb.from_(MarketplaceApp)
		.left_join(MarketplaceAppVersion)
		.on(MarketplaceApp.name == MarketplaceAppVersion.parent)
		.select(
			MarketplaceApp.name.as_("app"),
			MarketplaceAppVersion.version,
			MarketplaceAppVersion.source,
		)
		.where(MarketplaceApp.name.isin(app_names))
		.orderby(MarketplaceAppVersion.version, order=frappe.qb.desc)
		.run(as_dict=True)
	)

	apps_with_sources = []
	for app in apps:
		app_source = find(frappe_app_source + app_sources, lambda x: x.app == app["app"])
		if not app_source:
			frappe.throw(f"Source not found for app {app['app']}")

		apps_with_sources.append(
			{
				"app": app["app"],
				"source": app_source.source,
				"plan": app["plan"] if hasattr(app, "plan") and app["plan"] else None,
			}
		)

	site_group_deploy = frappe.get_doc(
		{
			"doctype": "Site Group Deploy",
			"subdomain": subdomain,
			"apps": apps_with_sources,
			"cluster": cluster,
			"version": latest_stable_version_supported,
			"team": get_current_team(),
		}
	).insert()

	return site_group_deploy  # noqa: RET504


@frappe.whitelist()
def create_site_for_app(
	subdomain: str,
	apps: list[dict],
	cluster: str,
	site_plan: str,
	group: str | None = None,
	trial: bool = False,
):
	"""Create a site for a marketplace app"""

	latest_stable_version = frappe.db.get_value(
		"Frappe Version", {"status": "Stable"}, "name", order_by="number desc"
	)

	if site_should_be_created_on_public_bench(apps):
		return create_site_on_public_bench(
			subdomain, apps, cluster, site_plan, latest_stable_version, group, trial
		)

	return create_site_on_private_bench(subdomain, apps, cluster)


@frappe.whitelist()
def options_for_quick_install(marketplace_app: str):
	app_name, title, frappe_approved = frappe.db.get_value(
		"Marketplace App", marketplace_app, ["app", "title", "frappe_approved"]
	)
	candidate_groups = get_candidate_release_groups(marketplace_app, app_name)
	candidate_sites = get_candidate_sites(app_name)
	plans = get_plans_for_app(marketplace_app)

	return {
		"release_groups": candidate_groups,
		"sites": candidate_sites,
		"app_name": app_name,
		"title": title,
		"approved": bool(frappe_approved),
		"has_plans_available": len(plans) > 0,
	}


def get_candidate_release_groups(marketplace_app: str, app_name: str) -> list[dict]:
	"""
	List of release groups where the given marketplace app is NOT installed but CAN BE installed.

	returns list of dicts of the form:
	{
	'name': 'bench-1096',
	'title': 'My Private Bench',
	'version': 'Version 13',
	'source': 'SRC-posawesome-001'
	}
	"""
	team = get_current_team()
	group = frappe.qb.DocType("Release Group")
	group_app = frappe.qb.DocType("Release Group App")
	marketplace_app_version = frappe.qb.DocType("Marketplace App Version")

	query = (
		frappe.qb.from_(group)
		.left_join(marketplace_app_version)
		.on(marketplace_app_version.version == group.version)
		.left_join(group_app)
		.on((group.name == group_app.parent) & (group_app.app == app_name))
		.select(group.name, group.title, group.version, marketplace_app_version.source)
		.where(
			(group.enabled == 1)
			& (group.team == team)
			& (marketplace_app_version.parent == marketplace_app)
			& group_app.app.isnull()  # not present in group
		)
	)

	return query.run(as_dict=True)


def get_candidate_sites(app_name: str) -> list[str]:
	"""
	List of Active sites on which the given app is NOT installed but CAN BE installed.
	"""
	team = get_current_team()
	site = frappe.qb.DocType("Site")
	site_app = frappe.qb.DocType("Site App")
	bench = frappe.qb.DocType("Bench")
	bench_app = frappe.qb.DocType("Bench App")

	sites = (
		frappe.qb.from_(site)
		.left_join(site_app)
		.on((site_app.parent == site.name) & (site_app.app == app_name))
		.left_join(bench)
		.on(bench.name == site.bench)
		.right_join(bench_app)  # must be installed on bench (corresponding bench app exists)
		.on((bench.name == bench_app.parent) & (bench_app.app == app_name))
		.select(site.name)
		.where(
			(site.status == "Active") & (site.team == team) & site_app.app.isnull()
		)  # not installed on site
	)

	return sites.run(pluck="name")


@frappe.whitelist()
def become_publisher():
	"""Turn on marketplace developer mode for current team"""
	current_team = get_current_team(get_doc=True)
	current_team.is_developer = True
	current_team.save()


@frappe.whitelist()
def frappe_versions():
	"""Return a list of Frappe Version names"""
	return frappe.get_all("Frappe Version", pluck="name", order_by="name desc")


@frappe.whitelist()
def get_apps() -> list[dict]:
	"""Return list of apps developed by the current team"""
	team = get_current_team()
	apps = frappe.get_all(
		"Marketplace App",
		fields=["name", "title", "image", "app", "status", "description"],
		filters={"team": team},
		order_by="title",
	)

	return apps  # noqa: RET504


@frappe.whitelist()
@protected("Marketplace App")
def get_app(name: str) -> dict:
	"""Return the `Marketplace App` document with name"""
	app = frappe.get_doc("Marketplace App", name).as_dict()

	# Attach sources information to marketplace sources
	for source in app.sources:
		source.source_information = frappe.get_doc("App Source", source.source).as_dict()

	return app


@frappe.whitelist()
@protected("Marketplace App")
def deploy_information(name: str):
	"""Return the deploy information for marketplace app `app`"""
	marketplace_app: MarketplaceApp = frappe.get_doc("Marketplace App", name)
	return marketplace_app.get_deploy_information()


@frappe.whitelist()
def profile_image_url(app: str) -> str:
	return frappe.db.get_value("Marketplace App", app, "image")


@frappe.whitelist()
def update_app_image() -> str:
	"""Handles App Image Upload"""
	current_team = get_current_team()
	app_name = frappe.form_dict.docname
	app_team = frappe.db.get_value("Marketplace App", app_name, "team")
	# not permitted to update the app image if user is not a member of the current team
	if app_team != current_team and not is_user_part_of_team(frappe.session.user, app_team):
		frappe.throw(_("You are not permitted to update the app image"), frappe.PermissionError)

	file_content = frappe.local.uploaded_file
	file_name = frappe.local.uploaded_filename

	validate_uploaded_image(file_content, file_name)
	validate_app_image_dimensions(file_content)

	if file_name.rsplit(".", 1)[-1].lower() in ("png", "jpg", "jpeg"):
		file_content = convert_to_webp(file_content)
		file_name = f"{file_name.rsplit('.', 1)[0]}.webp"

	_file = frappe.get_doc(
		{
			"doctype": "File",
			"attached_to_doctype": "Marketplace App",
			"attached_to_name": app_name,
			"attached_to_field": "image",
			"folder": "Home/Attachments",
			"file_name": file_name,
			"is_private": 0,
			"content": file_content,
		}
	)
	_file.save()
	file_url = _file.file_url
	frappe.db.set_value("Marketplace App", app_name, "image", file_url)

	return file_url


def convert_to_webp(file_content: bytes) -> bytes:
	from io import BytesIO

	from PIL import Image

	image = Image.open(BytesIO(file_content))
	# RGB conversion drops alpha and keeps leftover RGB in transparent pixels.
	# Composite onto white first so logos with straight alpha stay intact.
	if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
		rgba = image.convert("RGBA")
		background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
		image = Image.alpha_composite(background, rgba)

	image_bytes = BytesIO()
	image.convert("RGB").save(image_bytes, "webp")
	return image_bytes.getvalue()


@frappe.whitelist()
def add_app_screenshot() -> str:
	"""Handles App Screenshot Upload"""
	current_team = get_current_team()
	app_name = frappe.form_dict.docname
	app_team = frappe.db.get_value("Marketplace App", app_name, "team")
	if app_team != current_team and not is_user_part_of_team(frappe.session.user, app_team):
		frappe.throw(_("You are not permitted to add app screenshots for this app"), frappe.PermissionError)
	file_content = frappe.local.uploaded_file
	file_name = frappe.local.uploaded_filename

	validate_uploaded_image(file_content, file_name)

	app_doc = frappe.get_doc("Marketplace App", app_name)

	if file_name.rsplit(".", 1)[-1].lower() in ("png", "jpg", "jpeg"):
		file_content = convert_to_webp(file_content)
		file_name = f"{file_name.rsplit('.', 1)[0]}.webp"

	_file = frappe.get_doc(
		{
			"doctype": "File",
			"attached_to_field": "image",
			"folder": "Home/Attachments",
			"file_name": file_name,
			"is_private": 0,
			"content": file_content,
		}
	)
	_file.save()
	file_url = _file.file_url

	app_doc.append(
		"screenshots",
		{
			"image": file_url,
		},
	)
	app_doc.save(ignore_permissions=True)

	return file_url


@protected("Marketplace App")
@frappe.whitelist()
def remove_app_screenshot(name: str, file: str):
	app_doc = frappe.get_doc("Marketplace App", name)

	for i, sc in enumerate(app_doc.screenshots):
		if sc.image == file:
			frappe.delete_doc("File", file)
			app_doc.screenshots.pop(i)
	app_doc.save()


ALLOWED_IMAGE_EXTENSIONS = frozenset({"png", "jpg", "jpeg", "webp"})


def validate_uploaded_image(file_content: bytes, file_name: str) -> None:
	"""Validate that the upload is a safe image.
	1. Rejecting file extensions that browsers execute (svg, html, xml, etc.)
	2. PIL-decoding the bytes to confirm it's a genuine image
	"""
	ext = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
	if ext not in ALLOWED_IMAGE_EXTENSIONS:
		frappe.throw(f"Only {', '.join(sorted(ALLOWED_IMAGE_EXTENSIONS))} images are allowed")

	from io import BytesIO

	from PIL import Image, UnidentifiedImageError

	try:
		Image.open(BytesIO(file_content)).verify()
	except (UnidentifiedImageError, Exception):
		frappe.throw(
			"Uploaded file is not a valid image. Please upload image in PNG, JPG, JPEG or WebP format."
		)


def validate_app_image_dimensions(file_content):
	"""Throws if image is not a square image, atleast 300x300px in size"""
	from io import BytesIO

	from PIL import Image

	im = Image.open(BytesIO(file_content))
	im_width, im_height = im.size
	if im_width != im_height or im_height < 300:
		frappe.throw(
			"The logo must be a square image at least 300x300px in size. Please upload a larger square image."
		)


@frappe.whitelist()
def releases(
	filters: dict | None = None,
	order_by: str | None = None,
	limit_start: int | None = None,
	limit_page_length: int | None = None,
) -> list[dict]:
	"""Return list of App Releases for this `app` and `source` in order of creation time"""
	check_app_source_access((filters or {}).get("source"))

	app_releases = frappe.get_all(
		"App Release",
		filters=filters,
		fields="*",
		order_by=order_by or "creation desc",
		start=limit_start,
		limit=limit_page_length,
	)

	for release in app_releases:
		# Attach rejection feedback (if any)
		try:
			feedback = reason_for_rejection(release.name)
		except frappe.ValidationError:
			feedback = ""
		release.reason_for_rejection = feedback

		# Attach release tag
		app_source = frappe.get_doc("App Source", release.source)
		release.tag = get_app_tag(app_source.repository, app_source.repository_owner, release.hash)

	return app_releases


def check_app_source_access(source: str | None):
	if is_desk_user(frappe.session.user):
		return

	if not isinstance(source, str) or not is_owned_by_team("App Source", source):
		raise_not_permitted()


@frappe.whitelist()
@protected("App Source")
def get_app_source(name: str) -> AppSource:
	"""Return `App Source` document having `name`"""
	return frappe.get_doc("App Source", name)


@frappe.whitelist()
def latest_approved_release(source: str | None) -> AppRelease | None:
	"""Return the latest app release with `approved` status"""
	check_app_source_access(source)
	return get_last_doc("App Release", {"source": source, "status": "Approved"})


@frappe.whitelist()
@protected("Marketplace App")
def create_approval_request(name: str, app_release: str):
	"""Create a new Approval Request for given `app_release`"""
	frappe.get_doc("Marketplace App", name).create_approval_request(app_release)


@frappe.whitelist()
@protected("App Release")
def cancel_approval_request(app_release: str):
	"""Cancel Approval Request for given `app_release`"""
	get_latest_approval_request(app_release).cancel()


@frappe.whitelist()
@protected("App Release")
def reason_for_rejection(app_release: str) -> str:
	"""Return feedback given on a `Rejected` approval request"""
	approval_request = get_latest_approval_request(app_release)
	release_doc = frappe.get_doc("App Release", app_release)

	if release_doc.status != "Rejected":
		frappe.throw(
			"This app release wasn't rejected, so there is no rejection reason to show. Rejection details are only available for releases that were reviewed and rejected."
		)

	return approval_request.reason_for_rejection


def get_latest_approval_request(app_release: str):
	"""Return Approval request for the given `app_release`, throws if not found"""
	approval_requests = frappe.get_all(
		"App Release Approval Request",
		filters={"app_release": app_release},
		pluck="name",
		order_by="creation desc",
	)

	if len(approval_requests) == 0:
		frappe.throw(
			f"No review request exists for this app release yet. Please submit the release for review before checking its status. {docs.doc_link(docs.PUBLISH_APP)}."
		)

	approval_request = frappe.get_doc("App Release Approval Request", approval_requests[0])

	return approval_request  # noqa: RET504


@frappe.whitelist()
def options_for_marketplace_app() -> list[dict]:  # noqa: C901
	# Get versions (along with apps and associated sources)
	# which belong to the current team
	versions = options(only_by_current_team=True)["versions"]

	filtered_apps = []

	for version in versions:
		# Remove Frappe Framework
		version["apps"] = [app for app in version["apps"] if app["name"] != "frappe"]

		for app in version["apps"]:
			if not is_on_marketplace(app["name"]):
				for source in app["sources"]:
					source["version"] = version["name"]
				filtered_apps.append(app)

			else:
				marketplace_app = frappe.get_doc("Marketplace App", app["name"])
				marketplace_versions = [v.version for v in marketplace_app.sources]

				if version["name"] not in marketplace_versions:
					for source in app["sources"]:
						source["version"] = version["name"]
					filtered_apps.append(app)

	aggregated_sources: dict[str, list] = {}

	for app in filtered_apps:
		aggregated_sources.setdefault(app["name"], []).extend(app["sources"])
		# Remove duplicate sources
		aggregated_sources[app["name"]] = unique(aggregated_sources[app["name"]], lambda x: x["name"])

	marketplace_options = []
	for app_name, sources in aggregated_sources.items():
		app = find(filtered_apps, lambda x: x["name"] == app_name)
		marketplace_options.append(
			{
				"name": app_name,
				"sources": sources,
				"source": app["source"],
				"title": app["title"],
			}
		)

	return marketplace_options


@frappe.whitelist()
def get_marketplace_apps_for_onboarding() -> list[dict]:
	apps = frappe.get_all(
		"Marketplace App",
		fields=["name", "title", "image", "description"],
		filters={"show_for_site_creation": True, "status": "Published"},
	)
	total_installs_by_app = get_total_installs_by_app()
	for app in apps:
		app["total_installs"] = total_installs_by_app.get(app["name"], 0)
	# sort by total installs
	return sorted(apps, key=lambda x: x["total_installs"], reverse=True)


def is_on_marketplace(app: str) -> bool:
	"""Returns `True` if this `app` is on marketplace else `False`"""
	return frappe.db.exists("Marketplace App", app)


@frappe.whitelist()
def new_app(app: dict):
	name = app["name"]
	team = get_current_team()
	validate_team_can_use_repository(team, app["github_installation_id"], app["repository_url"])

	if frappe.db.exists("App", name):
		app_doc = frappe.get_doc("App", name)
	else:
		app_doc = new_app_doc(name, app["title"])

	source = app_doc.add_source(
		frappe_version=app["version"],
		repository_url=app["repository_url"],
		branch=app["branch"],
		team=team,
		github_installation_id=app["github_installation_id"],
	)

	return add_app(source.name, app_doc.name)


@frappe.whitelist()
def add_app(source: str, app: str):
	if not is_on_marketplace(app):
		supported_versions = frappe.get_all("App Source Version", filters={"parent": source}, pluck="version")
		marketplace_app = frappe.get_doc(
			doctype="Marketplace App",
			app=app,
			team=get_current_team(),
			description="Please add a short description about your app here...",
			sources=[{"version": v, "source": source} for v in supported_versions],
		).insert()

	else:
		marketplace_app = frappe.get_doc("Marketplace App", app)

		if marketplace_app.team != get_current_team():
			frappe.throw(f"The app {marketplace_app.name} already exists and is owned by some other team.")

		# Versions on marketplace
		versions = [v.version for v in marketplace_app.sources]

		app_source = frappe.get_doc("App Source", source)
		# Versions on this app `source`
		app_source_versions = [v.version for v in app_source.versions]

		version_difference = set(app_source_versions) - set(versions)
		if version_difference:
			# App source contains version not yet in marketplace
			for version in version_difference:
				marketplace_app.append("sources", {"source": source, "version": version})
				marketplace_app.save(ignore_permissions=True)
		else:
			frappe.throw(
				f"A marketplace app already exists for the selected versions. Please choose different versions, or edit the existing app instead. {docs.doc_link(docs.PUBLISH_APP)}."
			)

	return marketplace_app.name


@frappe.whitelist()
@protected("Marketplace App")
def analytics(name: str):
	marketplace_app_doc: MarketplaceApp = frappe.get_doc("Marketplace App", name)
	return marketplace_app_doc.get_analytics()


@frappe.whitelist()
def get_promotional_banners() -> list:
	promotionalBanner = frappe.qb.DocType("Marketplace Promotional Banner")
	marketplaceApp = frappe.qb.DocType("Marketplace App")

	promotions = (
		frappe.qb.from_(promotionalBanner)
		.left_join(marketplaceApp)
		.on(promotionalBanner.marketplace_app == marketplaceApp.name)
		.select(
			promotionalBanner.alert_message,
			promotionalBanner.alert_title,
			promotionalBanner.marketplace_app.as_("app"),
			promotionalBanner.name,
			marketplaceApp.image,
			marketplaceApp.title,
			marketplaceApp.description,
		)
		.where(promotionalBanner.is_active == True)  # noqa
		.run(as_dict=True)
	)

	return promotions  # noqa: RET504


# PAID APPS APIs
# (might refactor later to a separate file
#  like 'api/marketplace/billing.py')


@frappe.whitelist()
@protected("Site")
def get_marketplace_subscriptions_for_site(site: str):
	subscriptions = frappe.db.get_all(
		"Subscription",
		filters={"site": site, "enabled": 1, "document_type": "Marketplace App"},
		fields=["name", "document_name as app", "enabled", "plan"],
	)

	for subscription in subscriptions:
		marketplace_app_info = frappe.db.get_value(
			"Marketplace App", subscription.app, ["title", "image"], as_dict=True
		)

		subscription.app_title = marketplace_app_info.title
		subscription.app_image = marketplace_app_info.image
		subscription.plan_info = frappe.db.get_value(
			"Marketplace App Plan",
			subscription.plan,
			["price_usd", "price_inr"],
			as_dict=True,
		)
		subscription.is_free = frappe.db.get_value(
			"Marketplace App Plan", subscription.marketplace_app_plan, "is_free"
		)
		subscription.billing_type = is_prepaid_marketplace_app(subscription.app)

	return subscriptions


@frappe.whitelist()
def get_app_plans(app: str, include_disabled: bool = True):
	return get_plans_for_app(app, include_disabled=include_disabled)


@frappe.whitelist()
def get_app_info(app: str):
	return frappe.db.get_value("Marketplace App", app, ["name", "title", "image", "team"], as_dict=True)


@frappe.whitelist()
def get_apps_with_plans(apps: list[str], release_group: str):
	if isinstance(apps, str):
		apps = json.loads(apps)

	apps_with_plans = []

	# Make sure it is a marketplace app
	m_apps = frappe.db.get_all(
		"Marketplace App",
		filters={"app": ("in", apps)},
		fields=["name", "title", "image"],
	)

	frappe_version = frappe.db.get_value("Release Group", release_group, "version")
	for app in m_apps:
		app_source = frappe.db.get_value(
			"Release Group App", {"parent": release_group, "app": app.name}, "source"
		)
		if is_marketplace_app_source(app_source):
			plans = get_plans_for_app(app.name, frappe_version)
		else:
			plans = []

		if len(plans) > 0:
			apps_with_plans.append(app)

	return apps_with_plans


@frappe.whitelist()
def change_app_plan(subscription: str, new_plan: str):
	team = get_current_team(get_doc=True)
	subscription_doc = frappe.get_doc("Subscription", subscription)
	if subscription_doc.team != team.name and frappe.session.data.user_type != "System User":
		frappe.throw("Not Permitted", frappe.PermissionError)

	plan = frappe.db.get_value("Marketplace App Plan", new_plan, ["app", "price_usd"], as_dict=True)
	if (
		not plan
		or subscription_doc.document_type != "Marketplace App"
		or plan.app != subscription_doc.document_name
	):
		frappe.throw("Invalid plan for this subscription")

	if plan.price_usd > 0 and not team.can_install_paid_apps():
		frappe.throw(
			"You cannot upgrade to paid plan on Free Credits. Please buy credits before trying to upgrade plan."
		)

	subscription_doc.enabled = 1
	subscription_doc.plan = new_plan
	subscription_doc.save(ignore_permissions=True)


@frappe.whitelist()
def get_publisher_profile_info():
	publisher_profile_info = {}

	team = get_current_team()

	publisher_profile_name = frappe.db.exists("Marketplace Publisher Profile", {"team": team})

	if publisher_profile_name:
		publisher_profile_info["profile_created"] = True
		publisher_profile_info["profile_info"] = frappe.get_doc(
			"Marketplace Publisher Profile", publisher_profile_name
		)

	return publisher_profile_info


@frappe.whitelist()
def update_publisher_profile(profile_data: dict | None = None):
	"""Update if exists, otherwise create"""
	team = get_current_team()

	publisher_profile_name = frappe.db.exists("Marketplace Publisher Profile", {"team": team})

	if publisher_profile_name:
		profile_doc = frappe.get_doc("Marketplace Publisher Profile", publisher_profile_name, for_update=True)
		profile_doc.update(profile_data or {})
		profile_doc.save(ignore_permissions=True)
	else:
		profile_doc = frappe.get_doc({"doctype": "Marketplace Publisher Profile"})
		profile_doc.team = team
		profile_doc.update(profile_data or {})
		profile_doc.insert(ignore_permissions=True)


@frappe.whitelist()
def submit_user_review(title: str, rating: float, app: str, review: str):
	return frappe.get_doc(
		{
			"doctype": "App User Review",
			"title": title,
			"rating": int(rating) / 5,
			"app": app,
			"review": review,
			"reviewer": frappe.session.user,
		}
	).insert(ignore_permissions=True)


@frappe.whitelist()
def submit_developer_reply(review: str, reply: str):
	return frappe.get_doc(
		{
			"doctype": "Developer Review Reply",
			"review": review,
			"description": reply,
			"developer": frappe.session.user,
		}
	).insert(ignore_permissions=True)


@frappe.whitelist()
@protected("Marketplace App")
def get_subscriptions_list(marketplace_app: str) -> list:
	app_sub = frappe.qb.DocType("Subscription")
	app_plan = frappe.qb.DocType("Marketplace App Plan")
	site = frappe.qb.DocType("Site")
	usage_record = frappe.qb.DocType("Usage Record")
	team = frappe.qb.DocType("Team")

	conditions = app_plan.price_usd > 0
	conditions = conditions & (app_sub.document_name == marketplace_app)

	query = (
		frappe.qb.from_(app_sub)
		.left_join(team)
		.on(app_sub.team == team.name)
		.join(app_plan)
		.on(app_sub.plan == app_plan.name)
		.join(site)
		.on(site.name == app_sub.site)
		.join(usage_record)
		.on(usage_record.subscription == app_sub.name)
		.where(conditions)
		.groupby(usage_record.subscription)
		.select(
			frappe.query_builder.functions.Count("*").as_("active_days"),
			app_sub.site,
			team.user.as_("user_contact"),
			app_sub.plan.as_("app_plan"),
			app_plan.price_usd.as_("price_usd"),
			app_plan.price_inr.as_("price_inr"),
			app_sub.enabled,
		)
		.orderby(app_sub.enabled)
		.orderby(app_sub.creation, order=frappe.qb.desc)
	)

	result = query.run(as_dict=True)

	return result  # noqa: RET504


@frappe.whitelist()
@protected("Marketplace App")
def create_app_plan(marketplace_app: str, plan_data: dict):
	app_plan_doc = frappe.get_doc(
		{
			"doctype": "Marketplace App Plan",
			"app": marketplace_app,
			"title": plan_data.get("title"),
			"price_inr": plan_data.get("price_inr"),
			"price_usd": plan_data.get("price_usd"),
		}
	)

	feature_list: list[str] = plan_data.get("features") or []
	reset_features_for_plan(app_plan_doc, feature_list)
	return app_plan_doc.insert(ignore_permissions=True)


@frappe.whitelist()
def update_app_plan(app_plan_name: str, updated_plan_data: dict):
	if not updated_plan_data.get("title"):
		frappe.throw("Please enter a title for the plan.")

	app_plan_doc = frappe.get_doc("Marketplace App Plan", app_plan_name)
	if frappe.session.data.user_type != "System User":
		app_team = frappe.db.get_value("Marketplace App", app_plan_doc.app, "team")
		if app_team != get_current_team():
			frappe.throw("Not Permitted", frappe.PermissionError)

	no_of_active_subscriptions = frappe.db.count(
		"Subscription",
		{
			"document_type": "Marketplace App",
			"document_name": app_plan_doc.app,
			"plan": app_plan_doc.name,
			"enabled": True,
		},
	)

	if (
		updated_plan_data["price_inr"] != app_plan_doc.price_inr
		or updated_plan_data["price_usd"] != app_plan_doc.price_usd
	) and no_of_active_subscriptions > 0:
		# Someone is on this plan, don't change price for the plan,
		# instead create and link a new plan
		# TODO: Later we have to figure out a way for plan changes
		frappe.throw("Plan is already in use, cannot update the plan. Please contact support to proceed.")

	app_plan_doc.update(
		{
			"price_inr": updated_plan_data.get("price_inr"),
			"price_usd": updated_plan_data.get("price_usd"),
			"title": updated_plan_data.get("title", app_plan_doc.title),
		}
	)
	app_plan_doc.save(ignore_permissions=True)

	feature_list = updated_plan_data.get("features", [])
	reset_features_for_plan(app_plan_doc, feature_list, save=False)
	app_plan_doc.enabled = updated_plan_data.get("enabled", True)
	app_plan_doc.save(ignore_permissions=True)


def reset_features_for_plan(app_plan_doc: MarketplaceAppPlan, feature_list: list[str], save=False):
	# Clear the already existing features
	app_plan_doc.features = []
	for feature in feature_list:
		if not feature:
			frappe.throw(
				"Plan features can't be blank. Please enter a description for each feature, or remove the empty rows."
			)
		app_plan_doc.append("features", {"description": feature})

	if save:
		app_plan_doc.save(ignore_permissions=True)


def get_discount_percent(plan, discount=0.0):
	team = get_current_team(True)
	partner_discount_percent = {
		"Gold": 50.0,
		"Silver": 40.0,
		"Bronze": 30.0,
	}

	if team.erpnext_partner and frappe.get_value("Marketplace App Plan", plan, "partner_discount"):
		client = get_frappe_io_connection()
		response = client.session.post(
			f"{client.url}/api/method/partner_relationship_management.api.get_partner_type",
			data={"email": team.partner_email},
			headers=client.headers,
		)
		if response.ok:
			res = response.json()
			partner_type = res.get("message")
			if partner_type is not None:
				discount = partner_discount_percent.get(partner_type) or discount

	return discount


@frappe.whitelist(allow_guest=True)
def login_via_token(token: str, team: str, site: str):
	if not token or not isinstance(token, str):
		frappe.throw("This login token is invalid. Please return to your site and start the login again.")

	team = team.replace(" ", "+")
	token_exists = frappe.db.exists(
		"Saas Remote Login",
		{
			"team": team,
			"token": token,
			"status": "Attempted",
			"expires_on": (">", frappe.utils.now()),
		},
	)

	if token_exists:
		doc = frappe.get_doc("Saas Remote Login", token_exists)
		doc.status = "Used"
		doc.save(ignore_permissions=True)
		frappe.local.login_manager.login_as(team)
		frappe.local.response["type"] = "redirect"
		frappe.local.response["location"] = f"/dashboard/sites/{site}/overview"
	else:
		frappe.local.response["type"] = "redirect"
		frappe.local.response["location"] = "/dashboard/login?showRemoteLoginError=true"


@frappe.whitelist()
def subscriptions():
	team = get_current_team(True)
	free_plans = frappe.get_all("Marketplace App Plan", {"price_usd": ("<=", 0)}, pluck="name")
	subscriptions = frappe.get_all(
		"Subscription",
		{
			"team": team.name,
			"enabled": 1,
			"plan": ("not in", free_plans),
		},
		["name", "document_name as app", "site", "plan"],
	)

	for sub in subscriptions:
		sub["available_plans"] = get_plans_for_app(sub["app"])
		for ele in sub["available_plans"]:
			ele["amount"] = ele[f"price_{team.currency.lower()}"]
			if ele["name"] == sub["plan"]:
				sub["selected_plan"] = ele

	return subscriptions


@protected("App Source")
@frappe.whitelist()
def branches(name: str):
	from press.api.github import get_branches as git_branches

	app_source = frappe.db.get_value(
		"App Source",
		name,
		["github_installation_id", "repository_owner", "repository"],
		as_dict=True,
	)
	installation_id = app_source.github_installation_id
	repo_owner = app_source.repository_owner
	repo_name = app_source.repository
	branches = git_branches(repo_owner, repo_name, installation_id)
	return [f"{repo_owner}/{repo_name}/{branch['name']}" for branch in branches]


@protected("Marketplace App")
@frappe.whitelist()
def change_branch(name: str, source: str, version: str, to_branch: str):
	app = frappe.get_doc("Marketplace App", name)
	app.change_branch(source, version, to_branch)


@protected("Marketplace App")
@frappe.whitelist()
def options_for_version(name: str):
	frappe_version = frappe.get_all("Frappe Version", {"public": True}, pluck="name")
	added_versions = frappe.get_all("Marketplace App Version", {"parent": name}, pluck="version")
	app = frappe.db.get_value("Marketplace App", name, "app")
	sources = frappe.get_all("App Source", {"app": app, "team": get_current_team()}, pluck="name")

	branches_list = []
	for source in sources:
		branches_list += branches(source)
	branches_list = list(set(branches_list))

	versions = list(set(frappe_version).difference(set(added_versions)))

	return [{"version": version, "branch": branches_list} for version in versions]


@protected("Marketplace App")
@frappe.whitelist()
def add_version(name: str, repo_owner: str, repo_name: str, branch: str, version: str):
	app = frappe.get_doc("Marketplace App", name)
	app.add_version(version, repo_owner, repo_name, branch)


@protected("Marketplace App")
@frappe.whitelist()
def remove_version(name: str, version: str):
	app = frappe.get_doc("Marketplace App", name)
	app.remove_version(version)


@protected("Marketplace App")
@frappe.whitelist()
def review_steps(name: str):
	app = frappe.get_doc("Marketplace App", name)
	return [
		{"step": "Add a logo for your app", "completed": bool(app.image)},
		{
			"step": "Add links",
			"completed": (
				bool(
					app.website
					and app.support
					and app.documentation
					and app.terms_of_service
					and app.privacy_policy
				)
			),
		},
		{
			"step": "Update description and long description",
			"completed": (bool(app.description.strip() and app.long_description.strip() != "<p></p>")),
		},
		{
			"step": "Publish a release for version",
			"completed": (
				bool(
					frappe.db.exists("App Release Approval Request", {"marketplace_app": name})
					or frappe.db.exists("App Release", {"app": name, "status": "Approved"})
				)
			),
		},
	]


@protected("Marketplace App")
@frappe.whitelist()
def mark_app_ready_for_review(name: str):
	app = frappe.get_doc("Marketplace App", name)
	app.mark_app_ready_for_review()


@protected("Marketplace App")
@frappe.whitelist()
def communication(name: str):
	comm = frappe.qb.DocType("Communication")
	user = frappe.qb.DocType("User")
	query = (
		frappe.qb.from_(comm)
		.left_join(user)
		.on(comm.sender == user.email)
		.select(comm.sender, comm.content, comm.communication_date, user.user_image)
		.where((comm.reference_doctype == "Marketplace App") & (comm.reference_name == name))
		.orderby(comm.creation, order=frappe.qb.desc)
	)
	res = query.run(as_dict=True)
	return res  # noqa: RET504


@protected("Marketplace App")
@frappe.whitelist()
def add_reply(name: str, message: str):
	doctype = "Marketplace App"
	app = frappe.get_doc(doctype, name)
	recipients = ", ".join(list(app.get_assigned_users()) or [])
	doc = frappe.get_doc(
		{
			"doctype": "Communication",
			"communication_type": "Communication",
			"communication_medium": "Email",
			"reference_doctype": doctype,
			"reference_name": name,
			"subject": f"Marketplace App Review: {name}, New message!",
			"sender": frappe.session.user,
			"content": message,
			"is_notification": True,
			"recipients": recipients,
		}
	)
	doc.insert(ignore_permissions=True)
	doc.send_email()


@protected("Marketplace App")
@frappe.whitelist()
def fetch_readme(name: str):
	app: MarketplaceApp = frappe.get_doc("Marketplace App", name)
	app.long_description = app.fetch_readme()
	app.save()


@frappe.whitelist(allow_guest=True)
def get_marketplace_apps() -> list[dict]:
	apps = frappe.cache().get_value("marketplace_apps")
	if not apps:
		apps = frappe.get_all("Marketplace App", {"status": "Published"}, ["name", "title", "route"])
		frappe.cache().set_value("marketplace_apps", apps, expires_in_sec=60 * 60 * 24 * 7)
	return apps


def is_desk_user(user: str | None = None) -> bool:
	"""
	Checks if the given user is a system user.

	:param user: User to check. If None, uses the current session user.
	:return: True if the user is a system user, False otherwise.
	"""
	user = user or frappe.session.user
	user_doc = frappe.get_cached_doc("User", user)
	return user_doc.user_type == "System User"


def _validate_app_audit_access(app: str) -> None:
	current_team = get_current_team()
	app_team = frappe.db.get_value("Marketplace App", app, "team")
	# for impersonation, the session user needs to have system user role, in that case we allow seeing other audit reports.
	if not is_desk_user(frappe.session.user):  # noqa: SIM102 - nested if makes the logic more readable.
		# not permitted to get the audit report if user is not a member of the team of the marketplace app
		if app_team != current_team and not is_user_part_of_team(frappe.session.user, app_team):
			frappe.throw(
				_("You are not permitted to get the audit report for this app"), frappe.PermissionError
			)


@frappe.whitelist(methods=["GET"])
def get_app_audits(app: str) -> list[dict]:
	"""Fetches audit report summaries for the list view."""
	_validate_app_audit_access(app)

	audits = frappe.get_all(
		"Marketplace App Audit",
		filters={"marketplace_app": app},
		fields=[
			"name",
			"app_source",
			"app_release",
			"audit_type",
			"audit_result",
			"status",
			"started_at",
			"finished_at",
		],
		order_by="creation desc",
	)
	if not audits:
		return []

	return audits


@frappe.whitelist(methods=["GET"])
def get_app_audit(app: str, audit_name: str | None = None):
	"""Fetches a single audit report with all checks. Falls back to latest if no name given."""
	_validate_app_audit_access(app)

	if not audit_name:
		audit_name = frappe.db.get_value(
			"Marketplace App Audit",
			{"marketplace_app": app},
			order_by="creation desc",
		)

	if not audit_name:
		return None

	audit = frappe.get_doc("Marketplace App Audit", audit_name)
	if audit.marketplace_app != app:
		frappe.throw(_("Audit does not belong to this app"), frappe.PermissionError)

	result = audit.as_dict()
	result["source_version"] = (
		frappe.db.get_value(
			"Marketplace App Version",
			{"parent": app, "parenttype": "Marketplace App", "source": audit.app_source},
			"version",
		)
		if audit.app_source
		else None
	)
	return result
