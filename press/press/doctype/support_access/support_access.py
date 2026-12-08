# Copyright (c) 2025, Frappe and contributors
# For license information, please see license.txt

import hmac
from collections import Counter

import frappe
import frappe.utils
from frappe import _
from frappe.model.document import Document
from frappe.query_builder import Criterion, JoinType
from frappe.query_builder.functions import Count
from frappe.utils.verified_command import get_signed_params

from press.access.support_access import is_ai_assistant
from press.access.utils import is_outside_employee
from press.utils import get_current_team

PENDING_REQUEST_EXPIRY_DAYS = 7
# What a request can ask for beyond reading the resources
PERMISSION_FIELDS = (
	"login_as_administrator",
	"site_domains",
	"site_release_group",
	"bench_ssh",
	"server_ssh",
)


class SupportAccess(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from press.press.doctype.support_access_resource.support_access_resource import SupportAccessResource

		access_allowed_till: DF.Datetime | None
		ai_assistant: DF.Check
		allowed_for: DF.Literal["3", "6", "12", "24", "72", "168"]
		bench_ssh: DF.Check
		login_as_administrator: DF.Check
		reason: DF.SmallText | None
		requested_by: DF.Link | None
		requested_team: DF.Link | None
		resources: DF.Table[SupportAccessResource]
		server_ssh: DF.Check
		site_domains: DF.Check
		site_release_group: DF.Check
		status: DF.Literal["Pending", "Accepted", "Rejected", "Forfeited", "Revoked", "Expired"]
		target_team: DF.Link | None
	# end: auto-generated types

	dashboard_fields = (
		"access_allowed_till",
		"ai_assistant",
		"allowed_for",
		"login_as_administrator",
		"reason",
		"requested_by",
		"requested_team",
		"resources",
		"site_domains",
		"site_release_group",
		"status",
		"target_team",
		"bench_ssh",
		"server_ssh",
	)

	dashboard_insert_fields = (
		"reason",
		"resources",
		"login_as_administrator",
		"site_domains",
		"site_release_group",
		"bench_ssh",
		"server_ssh",
	)

	# What the target team answers a request with. `validate_status_change` and
	# `validate_validity_change` decide whether this caller may.
	dashboard_editable_fields = ("allowed_for", "status")

	def get_list_query(query, filters: dict | None, **args):
		filters = filters or {}
		team = get_current_team()
		Access = frappe.qb.DocType("Support Access")
		AccessResource = frappe.qb.DocType("Support Access Resource")
		query = (
			query.join(AccessResource, JoinType.left)
			.on(AccessResource.parent == Access.name)
			.select(Count(AccessResource.name).as_("resource_count"))
			.groupby(Access.name)
			.select(AccessResource.document_name.as_("resource_name"))
			.where(Criterion.any([Access.requested_team == team, Access.target_team == team]))
		)
		conditions = []
		match filters.get("source"):
			case "Received":
				conditions.append(Access.target_team == team)
			case "Sent":
				conditions.append(Access.requested_by == frappe.session.user)
				conditions.append(Access.requested_team == team)
		return query.where(Criterion.any(conditions)).run(as_dict=True)

	@property
	def access_expired(self):
		return bool(
			self.access_allowed_till
			and frappe.utils.get_datetime(self.access_allowed_till) < frappe.utils.now_datetime()
		)

	def before_validate(self):
		self.requested_by = self.requested_by or frappe.session.user
		self.requested_team = self.requested_team or get_current_team()
		self.set_ai_assistant()
		self.set_expiry()
		self.resolve_sites()
		self.add_release_group()

	def add_release_group(self):
		"""
		Add release group and bench as resources if `site_release_group` is checked.
		"""

		if not self.site_release_group:
			return

		# Only add release group and bench for new requests. Meaning, do not
		# add them on updates.
		if not self.is_new():
			return

		site = None
		for resource in self.resources:
			if resource.document_type == "Site":
				site = resource.document_name
				break
		if not site:
			return

		site = frappe.get_doc("Site", site)
		release_group = frappe.get_doc("Release Group", site.group)

		# Ensure release group and site belong to the same team.
		if site.team != release_group.team:
			return

		# Add release group as a resource.
		self.append(
			"resources",
			{
				"document_type": "Release Group",
				"document_name": release_group.name,
			},
		)

		# Add bench as a resource.
		self.append(
			"resources",
			{
				"document_type": "Bench",
				"document_name": site.bench,
			},
		)

	def set_ai_assistant(self):
		if self.is_new():
			self.ai_assistant = is_ai_assistant(self.requested_by)

	def set_expiry(self):
		doc_before = self.get_doc_before_save()
		hours = frappe.utils.cint(self.allowed_for)
		if hours and doc_before and doc_before.status != self.status and self.status == "Accepted":
			self.access_allowed_till = frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=hours)

	def resolve_sites(self):
		for resource in self.resources:
			if resource.document_type == "Site":
				resource.document_name = self.resolve_site_name(resource.document_name)

	def resolve_site_name(self, site) -> str:
		try:
			domain = frappe.get_doc("Site Domain", site)
			return domain.site
		except frappe.DoesNotExistError:
			return site

	def validate(self):
		# First, so that only the team that owns the resources now can answer
		self.validate_target_team()
		self.validate_new_status()
		self.validate_status_change()
		self.validate_expiry()
		self.validate_ai_assistant()

	def validate_ai_assistant(self):
		"""The assistant asks only to read sites. `press.api.ai_assistant` says what that lets it do."""
		if not self.ai_assistant:
			return
		if any(self.get(field) for field in PERMISSION_FIELDS):
			frappe.throw(_("The AI assistant cannot ask for extra permissions"))
		if any(resource.document_type != "Site" for resource in self.resources):
			frappe.throw(_("The AI assistant can ask for access to sites only"))

	@property
	def target_statuses(self) -> list[str]:
		"""
		Returns the possible target statuses for the current user.
		"""
		# A guest answering from the email has no team
		if self.flags.ignore_permissions:
			return ["Pending", "Accepted", "Rejected", "Forfeited", "Revoked", "Expired"]
		if self.acts_for_target_team:
			return ["Accepted", "Rejected", "Revoked"]
		if self.requested_team == get_current_team():
			return ["Pending", "Forfeited"]
		return []

	@property
	def acts_for_target_team(self) -> bool:
		"""A member, or a System Manager switched into the target team, answers for it. Other employees cannot."""
		return self.target_team == get_current_team() and not is_outside_employee(self.target_team)

	def is_valid_status_transition(self, status_from: str, status_to: str) -> bool:
		"""
		Checks if status can be changed from `status_from` to `status_to`.
		"""
		return status_to in {
			"Pending": ["Accepted", "Rejected", "Expired"],
			"Accepted": ["Revoked", "Forfeited"],
			"Rejected": [],
			"Forfeited": [],
			"Revoked": [],
			"Expired": [],
		}.get(status_from, [])

	def validate_new_status(self):
		"""Only the target team accepts a request, so it starts pending. Code that skips permissions may set any status."""
		if self.is_new() and self.status != "Pending" and not self.flags.ignore_permissions:
			frappe.throw(_("A new support access request must be pending"))

	def validate_status_change(self):
		status_changed = self.has_value_changed("status")
		if not status_changed:
			return
		doc_before = self.get_doc_before_save()
		if not doc_before:
			return
		status_before = doc_before.status
		status_after = self.status
		if not self.is_valid_status_transition(status_before, status_after):
			frappe.throw(f"Cannot change status from {status_before} to {status_after}")
		if status_after not in self.target_statuses:
			frappe.throw(
				"You don't have permission to set this status on the support access request. Please ask a team admin to do this."
			)

	def validate_expiry(self):
		if self.access_expired:
			frappe.throw("The access expiry must be in the future. Please pick a later date and time.")
		if self.status == "Pending" and self.access_allowed_till:
			frappe.throw(
				"A pending request can't have an access expiry yet. Please approve the request first, then set when access should end."
			)

	def validate_target_team(self):
		before = None if self.is_new() else self.get_doc_before_save()
		if before and before.status != "Pending":
			self.keep_answered_scope(before)
			return
		teams = set()
		for resource in self.resources:
			team = frappe.get_value(resource.document_type, resource.document_name, "team")
			teams.add(team)
		if len(teams) != 1:
			frappe.throw(
				"All resources in a support access request must belong to the same team. Please create separate requests for each team's resources."
			)
		self.target_team = teams.pop()

	def keep_answered_scope(self, before: "SupportAccess"):
		"""An answered request keeps its team and resources, so a moved or added resource needs a new request."""
		if resource_keys(self) != resource_keys(before):
			frappe.throw(_("The resources of an answered request cannot change. Make a new request."))
		self.target_team = before.target_team

	def validate_validity_change(self):
		if self.has_value_changed("allowed_for") and not self.acts_for_target_team:
			message = _("You are not allowed to change the validity period.")
			frappe.throw(message, frappe.ValidationError)
		if self.status != "Pending":
			message = _("Cannot change validity period of a processed request.")
			frappe.throw(message, frappe.ValidationError)

	def create_answer_url(self) -> str:
		"""Return the link in the email, signed with the site secret for this request and its team."""
		params = get_signed_params({"request": self.name, "team": self.target_team})
		# A forged Host header must not send the link to another server
		return frappe.utils.get_url(f"/access-request?{params}", allow_header_override=False)

	@classmethod
	def from_signed_params(cls, request, team, signature) -> "SupportAccess | None":
		"""Return the request of a link from `create_answer_url`, if the link is unchanged."""
		if not all(isinstance(value, str) for value in (request, team, signature)):
			return None
		expected = get_signed_params({"request": request, "team": team}).rpartition("&_signature=")[2]
		if not hmac.compare_digest(signature, expected):
			return None
		if frappe.db.get_value("Support Access", request, "target_team") != team:
			return None
		return cls("Support Access", request)

	def answer_from_email(self, status: str | None, allowed_for: str | None):
		"""Answer for the target team. The signed link, sent only to the team owner, proves the caller may."""
		self.validate_email_answer(status)
		self.update({"status": status, "allowed_for": allowed_for or self.allowed_for})
		self.save(ignore_permissions=True)

	def validate_email_answer(self, status: str | None):
		if self.status != "Pending":
			frappe.throw(
				_("This request is already {0}. It cannot be answered again.").format(self.status.lower())
			)
		if status not in ("Accepted", "Rejected"):
			frappe.throw(_("Choose Accept or Reject to answer this access request."))
		mailed_team = self.target_team
		self.validate_target_team()
		if self.target_team != mailed_team:
			frappe.throw(
				_("The resources in this request now belong to another team, so this link no longer works.")
			)

	def after_insert(self):
		self.notify_on_request()

	def on_update(self):
		self.notify_on_status_change()

	def expire(self):
		self.db_set("status", "Expired")
		self.notify_on_status_change()

	def notify_on_status_change(self):
		if not self.has_value_changed("status"):
			return

		title = f"Access Request {self.status}"
		message = f"Your request for support access has been {self.status.lower()}."
		recipient = self.requested_by

		if self.status == "Forfeited":
			message = "Support access has been forfieted."
			recipient = self.target_team

		if self.status == "Expired":
			message = "Your request for support access has expired without a response."

		frappe.sendmail(
			subject=title,
			message=message,
			recipients=recipient,
			template="access_request_update",
			args={
				"message": message,
				"resources": self.resources,
			},
		)

		frappe.get_doc(
			{
				"doctype": "Press Notification",
				"team": self.requested_team,
				"type": "Support Access",
				"document_type": "Support Access",
				"document_name": self.name,
				"title": title,
				"message": message,
			}
		).insert(ignore_permissions=True)  # A guest answers from the email

		frappe.publish_realtime(
			"press_notification",
			doctype="Press Notification",
			message={
				"team": self.requested_team,
			},
		)

	def notify_on_request(self):
		title = "New Access Request"
		requester = "Frappe's AI support assistant" if self.ai_assistant else self.requested_by
		message = f"{requester} has requested support access for one of your resources."
		team_email = frappe.get_value("Team", self.target_team, "user")

		frappe.sendmail(
			subject=title,
			message=message,
			recipients=team_email,
			template="access_request",
			args={
				"reason": self.reason,
				"resources": self.resources,
				"answer_url": self.create_answer_url(),
				"ai_assistant": self.ai_assistant,
			},
		)

		frappe.get_doc(
			{
				"doctype": "Press Notification",
				"team": self.target_team,
				"type": "Support Access",
				"document_type": "Support Access",
				"document_name": self.name,
				"title": title,
				"message": message,
			}
		).insert(ignore_permissions=True)  # The AI assistant's role cannot create notifications

		frappe.publish_realtime(
			"press_notification",
			doctype="Press Notification",
			message={
				"team": self.target_team,
			},
		)


def resource_keys(access: SupportAccess) -> Counter:
	return Counter((resource.document_type, resource.document_name) for resource in access.resources)


def expire_pending_requests():
	"""Expire requests left pending for more than `PENDING_REQUEST_EXPIRY_DAYS` and notify the requester."""
	cutoff = frappe.utils.add_to_date(frappe.utils.now_datetime(), days=-PENDING_REQUEST_EXPIRY_DAYS)
	names = frappe.get_all("Support Access", {"status": "Pending", "creation": ("<", cutoff)}, pluck="name")
	for name in names:
		SupportAccess("Support Access", name).expire()


def has_permission(doc, user=None, permission_type=None) -> bool:
	if doc.is_new():
		return True
	if get_current_team() in (doc.requested_team, doc.target_team):
		return True
	return False
