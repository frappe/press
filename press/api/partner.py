import json
from typing import Any

import frappe
from frappe.core.utils import find
from frappe.desk.form.load import get_docinfo
from frappe.query_builder import Case
from frappe.query_builder.functions import Count, Sum
from frappe.utils import flt
from frappe.utils.data import add_days, add_months, get_first_day, get_last_day, today
from frappe.utils.user import is_system_user

from press.guards import role_guard
from press.press.doctype.enterprise_contract.partner_contribution import (
	add_contract_shares_to_mrr,
	contract_contribution,
	contract_contribution_rows,
)
from press.utils import get_current_team


def is_lead_team(lead: str) -> bool:
	team = get_current_team()
	if (frappe.db.get_value("Partner Lead", lead, "partner_team") == team) or is_system_user():
		return True
	return False


@frappe.whitelist()
@role_guard.api("partner")
def approve_partner_request(key: str) -> None:
	partner_request_doc = frappe.get_doc("Partner Approval Request", {"key": key})
	if partner_request_doc and partner_request_doc.status == "Pending":
		if partner_request_doc.approved_by_partner:
			partner_request_doc.approved_by_frappe = True
			partner_request_doc.status = "Approved"
			partner_request_doc.save(ignore_permissions=True)
			partner_request_doc.reload()

			partner_email = frappe.db.get_value("Team", partner_request_doc.partner, "partner_email")
			frappe.db.set_value(
				"Team",
				partner_request_doc.requested_by,
				{
					"partner_email": partner_email,
					"partnership_date": frappe.utils.getdate(partner_request_doc.creation),
				},
			)

		frappe.db.commit()

	frappe.response.type = "redirect"
	frappe.response.location = f"/app/partner-approval-request/{partner_request_doc.name}"


@frappe.whitelist()
@role_guard.api("partner")
def get_partner_request_status(team: str) -> str | None:
	return frappe.db.get_value("Partner Approval Request", {"requested_by": team}, "status")


@frappe.whitelist()
@role_guard.api("partner")
def update_website_info(website_info: dict[str, Any]) -> None:
	from press.utils.billing import get_frappe_io_connection, is_frappe_auth_disabled

	if is_frappe_auth_disabled():
		return

	client = get_frappe_io_connection()
	partner_email = get_current_team(get_doc=True).partner_email
	partner = client.get_value("Partner", "name", {"email": partner_email}) if partner_email else None
	if not partner or partner["name"] != website_info.get("name"):
		frappe.throw("You can only update the details of your own partner profile", frappe.PermissionError)

	try:
		website_info["doctype"] = "Partner"
		client.update(website_info)
	except Exception:
		frappe.log_error("Error updating website info")


@frappe.whitelist()
@role_guard.api("partner")
def get_partner_details(partner_email: str) -> dict | None:
	from press.utils.billing import get_frappe_io_connection, is_frappe_auth_disabled

	if is_frappe_auth_disabled():
		return None

	team = get_current_team(get_doc=True)
	if team.partner_email != partner_email:
		return None

	client = get_frappe_io_connection()
	data = client.get_doc(
		"Partner",
		filters={"email": partner_email},
		fields=[
			"name",
			"email",
			"partner_type",
			"company_name",
			"partner_name",
			"custom_number_of_certified_members",
			"end_date",
			"partner_website",
			"introduction",
			"customers",
			"custom_process_maturity_level",
			"phone_number",
			"address",
			"custom_foundation_date",
			"custom_team_size",
			"custom_successful_projects_count",
			"custom_journey_blog_link",
		],
	)
	if data:
		return data[0]
	frappe.throw(
		"We couldn't find partner details for your team. Please complete your partner onboarding, or contact the partnership team if you believe this is an error."
	)
	return None


@frappe.whitelist()
@role_guard.api("partner")
def update_company_logo() -> None:
	team = get_current_team()
	_file = frappe.get_doc(
		{
			"doctype": "File",
			"attached_to_doctype": "Team",
			"attached_to_name": team,
			"attached_to_field": "company_logo",
			"folder": "Home/Attachments",
			"file_name": frappe.local.uploaded_filename,
			"is_private": 0,
			"content": frappe.local.uploaded_file,
		}
	)
	_file.save(ignore_permissions=True)
	frappe.db.set_value("Team", team, "company_logo", _file.file_url)


@frappe.whitelist()
@role_guard.api("partner")
def send_link_certificate_request(user_email: str, certificate_type: str) -> None:
	from press.partner.doctype.certificate_link_request.certificate_link_request import (
		CertificateLinkRequest,
	)

	team = get_current_team(get_doc=True)
	CertificateLinkRequest.create_or_resend(team.name, user_email, certificate_type)


@frappe.whitelist()
@role_guard.api("partner")
def get_resource_url() -> str | None:
	return frappe.db.get_value("Press Settings", "Press Settings", "drive_resource_link")


@frappe.whitelist()
@role_guard.api("partner")
def get_partner_name(partner_email: str) -> str | None:
	team = get_current_team(get_doc=True)
	if team.partner_email != partner_email:
		return None
	return frappe.db.get_value(
		"Team",
		{"partner_email": partner_email, "enabled": 1, "erpnext_partner": 1},
		"billing_name",
	)


@frappe.whitelist()
@role_guard.api("partner")
def transfer_credits(amount: float, customer: str) -> float | None:
	# partner discount map
	DISCOUNT_MAP = {"Entry": 0.10, "Emerging": 0.10, "Bronze": 0.15, "Silver": 0.20, "Gold": 0.25}

	partner = get_current_team(get_doc=True)
	if not partner.erpnext_partner and partner.partner_status != "Active":
		frappe.throw(
			"Only an active partner team can transfer credits. Please ensure your team is enrolled in the partner program before trying again."
		)

	amt = frappe.utils.flt(amount)
	if amt <= 0:
		frappe.throw("Please enter an amount greater than zero")

	if customer not in [team.name for team in get_partner_customers()]:
		frappe.throw("You can only transfer credits to your own customers", frappe.PermissionError)

	partner_doc = frappe.get_doc("Team", partner)
	credits_available = partner_doc.get_balance()
	partner_level = partner_doc.get_partner_level()
	discount_percent = DISCOUNT_MAP.get(partner_level[0]) if partner_level else 0

	if credits_available < amt:
		frappe.throw(f"Insufficient Credits to transfer. Credits Available: {credits_available}")

	customer_doc = frappe.get_doc("Team", customer)
	credits_to_transfer = amt
	amt -= amt * discount_percent
	if customer_doc.currency != partner_doc.currency:
		if partner_doc.currency == "USD":
			credits_to_transfer = credits_to_transfer * 83
		else:
			credits_to_transfer = credits_to_transfer / 83

	try:
		customer_doc.allocate_credit_amount(
			credits_to_transfer,
			"Transferred Credits",
			f"Transferred Credits from {partner_doc.name}",
		)
		partner_doc.allocate_credit_amount(
			amt * -1, "Transferred Credits", f"Transferred Credits to {customer_doc.name}"
		)
		frappe.db.commit()
		return amt
	except Exception:
		frappe.throw(
			"Something went wrong while transferring credits, so no credits were transferred. Please try again, and contact support if the problem persists."
		)
		frappe.db.rollback()


@frappe.whitelist()
@role_guard.api("partner")
def get_partner_contribution_list(partner_email: str) -> list[dict] | None:
	team = get_current_team(get_doc=True)
	if team.partner_email != partner_email:
		return None

	partner_currency = frappe.db.get_value(
		"Team", {"erpnext_partner": 1, "partner_email": partner_email}, "currency"
	)
	month_start = frappe.utils.get_first_day(today())
	month_end = frappe.utils.get_last_day(today())
	invoices = frappe.get_all(
		"Invoice",
		{
			"partner_email": partner_email,
			"due_date": ("between", [month_start, month_end]),
			"type": "Subscription",
		},
		["due_date", "customer_name", "total_before_discount", "currency", "status"],
	)

	for d in invoices:
		if partner_currency != d.currency:
			if partner_currency == "USD":
				d.update({"partner_total": flt(d.total_before_discount / 83, 2)})
			else:
				d.update({"partner_total": flt(d.total_before_discount * 83)})
		else:
			d.update({"partner_total": d.total_before_discount})
	return invoices + contract_contribution_rows(partner_email, partner_currency)


@frappe.whitelist()
@role_guard.api("partner")
def get_partner_mrr(partner_email: str, prev_month: bool = False) -> list[dict] | None:
	team = get_current_team(get_doc=True)
	if team.partner_email != partner_email:
		return None

	partner_currency = frappe.db.get_value(
		"Team", {"erpnext_partner": 1, "partner_email": partner_email}, "currency"
	)

	Invoice = frappe.qb.DocType("Invoice")
	case_stmt = Case()

	if partner_currency == "INR":
		case_stmt.when(Invoice.currency == "USD", Invoice.total_before_discount * 83)
		case_stmt.when(Invoice.currency == "INR", Invoice.total_before_discount)
	elif partner_currency == "USD":
		case_stmt.when(Invoice.currency == "INR", Invoice.total_before_discount / 83)
		case_stmt.when(Invoice.currency == "USD", Invoice.total_before_discount)

	case_stmt.else_(Invoice.total_before_discount)

	condition = Invoice.status == "Paid"
	if prev_month:
		todays_date = frappe.utils.getdate()
		first_day = get_first_day(todays_date)
		fifteenth_day = add_days(first_day, 14)

		if todays_date >= first_day and todays_date <= fifteenth_day:
			condition = (Invoice.status).isin(["Unpaid", "Paid"])

	query = (
		frappe.qb.from_(Invoice)
		.select(Invoice.due_date, Sum(case_stmt).as_("total_amount"))
		.where((Invoice.partner_email == partner_email) & (Invoice.type == "Subscription") & (condition))
		.groupby(Invoice.due_date)
		.orderby(Invoice.due_date, order=frappe.qb.desc)
		.limit(12)
	)
	if prev_month:
		last_month_end = get_last_day(add_months(today(), -1))
		query = query.where(Invoice.due_date == last_month_end)

	result = query.run(as_dict=True)
	months = [add_months(today(), -number) for number in range(1, 2 if prev_month else 13)]
	return add_contract_shares_to_mrr(result, partner_email, partner_currency, months)


@frappe.whitelist()
@role_guard.api("partner")
def get_dashboard_stats() -> list[dict] | None:
	team = get_current_team(get_doc=True)
	Site = frappe.qb.DocType("Site")
	Team = frappe.qb.DocType("Team")
	query = (
		frappe.qb.from_(Site)
		.select((Site.plan).as_("plan"), Count(Site.name).as_("count"))
		.join(Team)
		.on(Site.team == Team.name)
		.where((Team.name == team.name) & (Site.status == "Active"))
		.groupby(Site.plan)
	)
	data = query.run(as_dict=True)
	return [d for d in data]


@frappe.whitelist()
@role_guard.api("partner")
def get_lead_stats() -> dict | None:
	team = get_current_team(get_doc=True)
	Lead = frappe.qb.DocType("Partner Lead")
	query = (
		frappe.qb.from_(Lead)
		.select(
			Count(Lead.name).as_("total"),
			Sum(Case().when(Lead.status.isin(["Open", "In Process"]), 1).else_(0)).as_("open"),
			Sum(Case().when(Lead.status == "Won", 1).else_(0)).as_("won"),
			Sum(Case().when(Lead.status == "Lost", 1).else_(0)).as_("lost"),
		)
		.where(Lead.partner_team == team.name)
	)
	data = query.run(as_dict=True)
	return data[0] if data else {}


def get_user_by_name(email: str) -> str:
	return frappe.get_cached_value("User", email, "full_name")


@frappe.whitelist()
@role_guard.api("partner")
def get_lead_activities(name: str) -> list[dict]:  # noqa: C901
	if not is_lead_team(name):
		return []

	doc = frappe.db.get_values("Partner Lead", name, ["creation", "owner"])[0]
	get_docinfo("", "Partner Lead", name)
	res = frappe.response["docinfo"]
	doc_meta = frappe.get_meta("Partner Lead")
	fields = {field.fieldname: {"label": field.label, "options": field.options} for field in doc_meta.fields}

	activities = []
	activities.append(
		{"activity_type": "creation", "creation": doc[0], "owner": doc[1], "data": "created this lead"}
	)

	res.versions.reverse()

	for version in res.versions:
		data = json.loads(version.data)
		if not data.get("changed"):
			continue

		if change := data.get("changed")[0]:
			field = fields.get(change[0])
			if not field or (not change[1] and not change[2]):
				continue

			field_label = field.get("label") or change[0]
			field_option = field.get("options") or None

			activity_type = "changed"
			data = {
				"field": change[0],
				"field_label": field_label,
				"old_value": change[1],
				"new_value": change[2],
			}

			if not change[1] and change[2]:
				activity_type = "added"
				data = {
					"field": change[0],
					"field_label": field_label,
					"value": change[2],
				}
			elif change[1] and not change[2]:
				activity_type = "removed"
				data = {
					"field": change[0],
					"field_label": field_label,
					"value": change[1],
				}

		activity = {
			"activity_type": activity_type,
			"creation": version.creation,
			"owner": get_user_by_name(version.owner),
			"data": data,
			"options": field_option,
		}
		activities.append(activity)

	for comment in res.comments:
		activity = {
			"name": comment.name,
			"activity_type": "comment",
			"creation": comment.creation,
			"owner": get_user_by_name(comment.owner),
			"content": comment.content,
			# "attachments": get_attachments("Comment", comment.name),
		}
		activities.append(activity)

	activities.sort(key=lambda x: x.get("creation") or frappe.utils.now(), reverse=False)
	activities = handle_multiple_versions(activities)

	return activities  # noqa: RET504


def handle_multiple_versions(versions: list[dict]) -> list[dict]:  # noqa: C901
	activities = []
	grouped_versions = []
	old_version = None
	for version in versions:
		is_version = version["activity_type"] in ["changed", "added", "removed"]
		if not is_version:
			activities.append(version)
		if not old_version:
			old_version = version
			if is_version:
				grouped_versions.append(version)
			continue
		if is_version and old_version.get("owner") and version["owner"] == old_version["owner"]:
			grouped_versions.append(version)
		else:
			if grouped_versions:
				activities.append(parse_grouped_versions(grouped_versions))
			grouped_versions = []
			if is_version:
				grouped_versions.append(version)
		old_version = version
		if version == versions[-1] and grouped_versions:
			activities.append(parse_grouped_versions(grouped_versions))

	return activities


def parse_grouped_versions(versions):
	version = versions[0]
	if len(versions) == 1:
		return version
	other_versions = versions[1:]
	version["other_versions"] = other_versions
	return version


@frappe.whitelist()
@role_guard.api("partner")
def get_certification_requests() -> list[dict] | None:
	from frappe.frappeclient import FrappeClient

	team = get_current_team()
	cert_requests = frappe.get_all(
		"Partner Certificate Request",
		{"partner_team": team},
		["partner_member_name", "partner_member_email", "course"],
	)

	for d in cert_requests:
		d["course"] = "erpnext" if d["course"] == "erpnext-distribution" else "framework"
		d["email"] = d["partner_member_email"]

	press_settings = frappe.get_cached_doc("Press Settings")
	school_url = press_settings.school_url
	api_key = press_settings.school_api_key
	api_secret = press_settings.get_password("school_api_secret")

	client = FrappeClient(school_url, api_key=api_key, api_secret=api_secret)
	res = client.get_api("get-certificate-request-status", {"data": json.dumps(cert_requests)})

	if res:
		for d in res:
			d["course"] = "ERPNext" if d["course"] == "erpnext" else "Framework"

	return res


@frappe.whitelist()
@role_guard.api("partner")
def get_partner_invoices(due_date: str | None = None, status: str | None = None) -> list[dict] | None:
	partner_email = get_current_team(get_doc=True).partner_email

	filters = {
		"partner_email": partner_email,
		"type": "Subscription",
	}
	if due_date:
		filters["due_date"] = due_date
	if status:
		filters["status"] = status

	invoices = frappe.get_all(
		"Invoice",
		filters,
		["name", "due_date", "customer_name", "total_before_discount", "currency", "status"],
		order_by="due_date desc",
	)

	return invoices  # noqa: RET504


@frappe.whitelist()
@role_guard.api("partner")
def get_invoice_items(invoice: str) -> list[dict] | None:
	team = get_current_team(get_doc=True)
	owner = frappe.db.get_value("Invoice", invoice, ["team", "partner_email"], as_dict=True)
	is_own_customer = owner and team.partner_email and team.partner_email == owner.partner_email
	if not owner or (team.name != owner.team and not is_own_customer):
		return None
	data = frappe.get_all(
		"Invoice Item",
		{"parent": invoice},
		["document_type", "document_name", "rate", "plan", "quantity", "amount"],
	)
	for d in data:
		team = frappe.db.get_value(d.document_type, d.document_name, "team")
		values = frappe.db.get_value("Team", team, ["user", "billing_name"], as_dict=True)
		d["user"] = values.user
		d["billing_name"] = values.billing_name

	return data


@frappe.whitelist()
@role_guard.api("partner")
def get_current_month_partner_contribution(partner_email: str) -> float | None:
	team = get_current_team(get_doc=True)
	if team.partner_email != partner_email:
		return None
	partner_currency = frappe.db.get_value(
		"Team", {"erpnext_partner": 1, "partner_email": partner_email}, "currency"
	)
	month_end = frappe.utils.get_last_day(today())

	invoice = frappe.qb.DocType("Invoice")
	query = (
		frappe.qb.from_(invoice)
		.select(invoice.currency, invoice.total_before_discount)
		.where(
			(invoice.partner_email == partner_email)
			& (invoice.due_date == month_end)
			& (invoice.type == "Subscription")
			& (invoice.docstatus < 2)
		)
	)
	invoices = query.run(as_dict=True)
	total = 0
	for d in invoices:
		if partner_currency != d.currency:
			if partner_currency == "USD":
				total += flt(d.total_before_discount / 83, 2)
			else:
				total += flt(d.total_before_discount * 83, 2)
		else:
			total += d.total_before_discount

	return total + contract_contribution(partner_email, partner_currency, today())


@frappe.whitelist()
@role_guard.api("partner")
def get_prev_month_partner_contribution(partner_email: str) -> float | None:
	team = get_current_team(get_doc=True)
	if team.partner_email != partner_email:
		return None
	partner_currency = frappe.db.get_value(
		"Team", {"erpnext_partner": 1, "partner_email": partner_email}, "currency"
	)
	first_day = get_first_day(today())
	two_weeks = add_days(first_day, 14)  # 15th day of the month
	last_month_end = get_last_day(add_months(today(), -1))

	invoice = frappe.qb.DocType("Invoice")
	query = (
		frappe.qb.from_(invoice)
		.select(invoice.currency, invoice.total_before_discount)
		.where(
			(invoice.partner_email == partner_email)
			& (invoice.due_date == last_month_end)
			& (invoice.type == "Subscription")
		)
	)

	if frappe.utils.getdate() >= first_day and frappe.utils.getdate() <= frappe.utils.getdate(two_weeks):
		# till 15th of the current month unpaid invoices can also be counted in contribution
		query = query.where((invoice.status).isin(["Unpaid", "Paid"]))
	else:
		query = query.where(invoice.status == "Paid")

	invoices = query.run(as_dict=True)

	total = 0
	for d in invoices:
		if partner_currency != d.currency:
			if partner_currency == "USD":
				total += flt(d.total_before_discount / 83, 2)
			else:
				total += flt(d.total_before_discount * 83, 2)
		else:
			total += d.total_before_discount
	return total + contract_contribution(partner_email, partner_currency, add_months(today(), -1))


@frappe.whitelist()
@role_guard.api("partner")
def calculate_partner_tier(contribution: float, currency: str) -> dict | None:
	partner_tier = frappe.qb.DocType("Partner Tier")
	query = frappe.qb.from_(partner_tier).select(partner_tier.name)
	if currency == "INR":
		query = query.where(partner_tier.target_in_inr <= contribution).orderby(
			partner_tier.target_in_inr, order=frappe.qb.desc
		)
	else:
		query = query.where(partner_tier.target_in_usd <= contribution).orderby(
			partner_tier.target_in_usd, order=frappe.qb.desc
		)

	tier = query.run(as_dict=True)
	return tier[0] if tier else None


@frappe.whitelist()
@role_guard.api("partner")
def add_partner(referral_code: str) -> str | None:
	team = get_current_team(get_doc=True)
	year_ago = frappe.utils.add_to_date(years=-1)
	is_old_team = bool(team.creation > year_ago)
	partner = frappe.get_doc("Team", {"partner_referral_code": referral_code}).name
	if frappe.db.exists(
		"Partner Approval Request",
		{"partner": partner, "requested_by": team.name, "status": "Pending"},
	):
		return "Request already sent"

	doc = frappe.get_doc(
		{
			"doctype": "Partner Approval Request",
			"partner": partner,
			"requested_by": team.name,
			"status": "Pending",
			"approved_by_frappe": 1 if is_old_team else 0,
			"send_mail": True,
		}
	)
	doc.insert(ignore_permissions=True)
	return None


@frappe.whitelist()
@role_guard.api("partner")
def validate_partner_code(code: str) -> tuple[bool, str | None]:
	partner = frappe.db.get_value(
		"Team",
		{"enabled": 1, "erpnext_partner": 1, "partner_referral_code": code},
		"billing_name",
	)
	if partner:
		return True, partner
	return False, None


@frappe.whitelist()
@role_guard.api("partner")
def get_partner_customers() -> list[dict] | None:
	team = get_current_team(get_doc=True)
	customers = frappe.get_all(
		"Team",
		{"enabled": 1, "erpnext_partner": 0, "partner_email": team.partner_email},
		["name", "user", "payment_mode", "billing_name", "currency"],
	)
	return customers  # noqa: RET504


@frappe.whitelist()
@role_guard.api("partner")
def get_partner_leads(
	lead_name: str | None = None,
	status: str | None = None,
	source: str | None = None,
	is_starter_pack: bool | None = None,
	lead_owner: str | None = None,
) -> list[dict] | None:
	team = get_current_team()
	filters: dict = {"partner_team": team}
	if lead_name and lead_name.strip():
		filters["lead_name"] = ("like", f"%{lead_name.strip()}%")
	if status and status != "All":
		filters["status"] = status
	if source and source != "All":
		filters["lead_source"] = source
	if lead_owner and lead_owner != "All":
		filters["lead_owner"] = lead_owner
	if is_starter_pack:
		filters["is_starter_pack"] = is_starter_pack
	return frappe.get_all(
		"Partner Lead",
		filters,
		["name", "organization_name", "lead_name", "status", "lead_source", "partner_team"],
		order_by="modified desc",
	)


@frappe.whitelist()
@role_guard.api("partner")
def get_lead_owners(all_teams: bool = False) -> list[dict] | None:
	PartnerLead = frappe.qb.DocType("Partner Lead")
	User = frappe.qb.DocType("User")
	query = (
		frappe.qb.from_(PartnerLead)
		.join(User)
		.on(PartnerLead.lead_owner == User.name)
		.select(PartnerLead.lead_owner, User.full_name)
		.distinct()
		.groupby(PartnerLead.lead_owner)
	)
	# Only Frappe staff can see the owners of other partners' leads
	if not (all_teams and frappe.local.system_user()):
		query = query.where(PartnerLead.partner_team == get_current_team())
	owners = query.run(as_dict=True)
	return [{"label": d.full_name, "value": d.lead_owner} for d in owners]


@frappe.whitelist()
@role_guard.api("partner")
def create_audit_request(audit_date: str, audit_type: str = "Online") -> None:
	team = get_current_team(get_doc=True)
	if not team.erpnext_partner and team.partner_status != "Active":
		frappe.throw(
			"Only Active Partner team can create audit request. Please ensure your partner status is renewed and active."
		)

	if frappe.db.exists("Partner Audit", {"partner_team": team.name, "audit_date": audit_date}):
		frappe.throw(
			"An audit request already exists for this date. Please select a different date or check your existing requests."
		)

	if frappe.utils.getdate(audit_date) <= frappe.utils.getdate():
		frappe.throw("Audit date must be in the future. Please choose a date later than today's date.")

	try:
		doc = frappe.new_doc("Partner Audit")
		doc.partner_team = team.name
		doc.proposed_audit_date = audit_date
		doc.mode_of_audit = audit_type
		doc.insert(ignore_permissions=True)
	except Exception:
		frappe.log_error("Error creating new Partner audit")


@frappe.whitelist()
@role_guard.api("partner")
def change_partner(lead_name: str, partner: str) -> None:
	doc = frappe.get_doc("Partner Lead", lead_name)
	if not is_lead_team(lead_name):
		frappe.throw(
			"You don't have permission to change the partner for this lead. Only the team that owns the lead can do this."
		)

	doc.partner_team = partner
	doc.status = "Open"
	doc.save()


@frappe.whitelist()
@role_guard.api("partner")
def remove_partner() -> None:
	team = get_current_team(get_doc=True)
	if team.payment_mode == "Paid By Partner":
		frappe.throw(
			"Cannot remove partner from the team. Please change the payment mode to Prepaid Credits or Card"
		)

	partner_email = team.partner_email
	if not partner_email:
		return

	partner = frappe.db.get_value(
		"Team", {"partner_email": partner_email, "erpnext_partner": 1}, ["user", "billing_name"], as_dict=True
	)
	member_to_remove = partner and find(team.team_members, lambda x: x.user == partner.user)
	if member_to_remove:
		team.remove(member_to_remove)
	team.partner_email = ""
	team.partnership_date = None
	team.save(ignore_permissions=True)
	send_partner_removed_email(partner_email, partner.billing_name if partner else None, team)


def send_partner_removed_email(partner_email: str, partner_name: str | None, customer) -> None:
	"""Tell the partner that a customer unlinked them, since they lose access without warning."""
	frappe.sendmail(
		subject="A customer has unlinked your partner account",
		recipients=partner_email,
		template="partner_removed",
		args={
			"partner_name": partner_name or partner_email,
			"customer_name": customer.billing_name,
			"customer_email": customer.user,
			"date": frappe.utils.formatdate(frappe.utils.today()),
		},
	)


@frappe.whitelist()
@role_guard.api("partner")
def apply_for_certificate(member_name: str, certificate_type: str) -> None:
	team = get_current_team(get_doc=True)
	if not team.erpnext_partner and team.partner_status != "Active":
		frappe.throw(
			"Only an active partner team can apply for certificates. Please ensure your partner status is active before applying."
		)

	if frappe.db.exists(
		"Partner Certificate Request", {"partner_member_email": member_name, "course": certificate_type}
	):
		frappe.throw(
			"A certificate request already exists for this team member and course. Please wait for it to be processed before submitting another."
		)

	doc = frappe.new_doc("Partner Certificate Request")
	doc.update(
		{
			"partner_team": team.name,
			"partner_member_email": member_name,
			"course": certificate_type,
		}
	)
	doc.insert(ignore_permissions=True)


@frappe.whitelist()
@role_guard.api("partner")
def get_partner_teams(
	company: str | None = None,
	email: str | None = None,
	country: str | None = None,
	tier: str | None = None,
	active_only: bool = False,
) -> list[dict] | None:
	if not is_system_user(frappe.session.user):
		frappe.throw(
			"Only Frappe Cloud system users can access partner teams. Please contact the partnership team if you need access."
		)

	filters: dict[str, Any] = {"enabled": 1, "erpnext_partner": 1}
	if company:
		filters["company_name"] = ("like", f"%{company}%")
	if email:
		filters["partner_email"] = ("like", f"%{email}%")
	if country:
		filters["country"] = ("like", f"%{country}%")
	if tier:
		filters["partner_tier"] = tier
	if active_only:
		filters["partner_status"] = "Active"

	teams = frappe.get_all(
		"Team",
		filters,
		["partner_email", "company_name", "country", "partner_tier", "name"],
	)
	return teams  # noqa: RET504


@frappe.whitelist()
@role_guard.api("partner")
def get_local_payment_setup() -> frappe._dict | None:
	team = get_current_team()
	data = frappe._dict()
	data.mpesa_setup = frappe.db.get_value("Mpesa Setup", {"team": team}, "mpesa_setup_id") or None
	data.payment_gateway = frappe.db.get_value("Payment Gateway", {"team": team}, "name") or None
	return data


@frappe.whitelist()
@role_guard.api("partner")
def get_lead_details(lead_id: str) -> dict | None:
	if not is_lead_team(lead_id):
		return None
	return frappe.get_doc("Partner Lead", lead_id).as_dict()


@frappe.whitelist()
@role_guard.api("partner")
def update_lead_details(lead_name: str, lead_details: dict[str, Any]) -> None:
	details = frappe._dict(lead_details)
	doc = frappe.get_doc("Partner Lead", lead_name)
	if not is_lead_team(lead_name):
		frappe.throw(
			"You don't have permission to update this lead. Only the team that owns the lead can make changes."
		)
	doc.update(
		{
			"organization_name": details.organization_name,
			"full_name": details.full_name,
			"domain": details.domain,
			"email": details.email,
			"contact_no": details.contact_no,
			"state": details.state,
			"country": details.country,
			"plan_proposed": details.plan_proposed,
			"requirement": details.requirement,
			"probability": details.probability,
		}
	)
	doc.save(ignore_permissions=True)
	doc.reload()


@frappe.whitelist()
@role_guard.api("partner")
def update_lead_status(lead_name: str, status: str, **kwargs: str) -> None:  # noqa: C901
	if not is_lead_team(lead_name):
		frappe.throw(
			"You don't have permission to update this lead. Only the team that owns the lead can make changes."
		)

	doc = frappe.get_doc("Partner Lead", lead_name)
	status_dict: dict[str, Any] = {"status": status}

	if status in ["Ready to Close", "Proposal/Quotation"]:
		if kwargs.get("proposed_plan") and kwargs.get("expected_close_date"):
			status_dict.update(
				{
					"plan_proposed": kwargs.get("proposed_plan") or "",
					"estimated_closure_date": kwargs.get("expected_close_date") or "",
				}
			)
	elif status == "Won":
		site_url = kwargs.get("site_url") or ""
		site = site_url.removeprefix("https://").removeprefix("http://").split("/")[0]
		server = kwargs.get("server_name") or ""
		team = kwargs.get("team_name") or ""

		amount = 0.0

		if server:
			Server = frappe.qb.DocType("Server")
			query = (
				frappe.qb.from_(Server)
				.select(Server.name)
				.where((Server.status == "Active") & ((Server.title == server) | (Server.name == server)))
			)
			result = query.run(as_dict=True)
			if not result:
				frappe.throw(
					"We couldn't find an active server with that name on Frappe Cloud. Please check the server name and try again."
				)

			amount = calculate_total_amount(result[0].name)

		elif team:
			team_id = frappe.db.exists("Team", {"user": team, "enabled": 1})
			if not team_id:
				frappe.throw(
					"We couldn't find an active team with that email on Frappe Cloud. Please check the team's email address and try again."
				)
			else:
				amount = calculate_total_team_amount(team_id)

		elif site:
			Site = frappe.qb.DocType("Site")
			query = (
				frappe.qb.from_(Site)
				.select(Site.name, Site.plan)
				.where((Site.status == "Active") & ((Site.name == site) | (Site.host_name == site)))
			)
			result = query.run(as_dict=True)
			if not result:
				frappe.throw(
					"We couldn't find an active site with that name on Frappe Cloud. Please check the site URL and try again."
				)

			SitePlan = frappe.qb.DocType("Site Plan")
			paid_plans = (
				frappe.qb.from_(SitePlan)
				.select(SitePlan.name)
				.where((SitePlan.price_inr > 0) & ((SitePlan.enabled == 1) | (SitePlan.legacy_plan == 1)))
				.run(pluck=True)
			)
			site_plan = result[0].plan
			if site_plan not in paid_plans:
				frappe.throw("The site is not on a paid plan, please select the correct hosting")

		status_dict.update(
			{
				"conversion_date": frappe.utils.getdate(),
				"hosting": "Frappe Cloud",
				"site_url": site,
				"server_name": server,
				"team_name": team,
				"site_plan": site_plan if site else None,
				"total_invoice_amount": amount,
			}
		)
	elif status == "Lost":
		status_dict.update(
			{
				"lost_reason": kwargs.get("lost_reason") or "",
				"lost_reason_specify": kwargs.get("other_reason") or "",
			}
		)

	doc.update(status_dict)
	doc.save(ignore_permissions=True)
	doc.reload()


def calculate_total_amount(server_name: str) -> float:
	if not server_name:
		return 0

	server = frappe.get_doc("Server", server_name)
	server_plan = server.plan
	db_server_plan = frappe.get_value("Database Server", server.database_server, "plan")

	ServerPlan = frappe.qb.DocType("Server Plan")
	query = (
		frappe.qb.from_(ServerPlan)
		.select(Sum(ServerPlan.price_usd).as_("total_amount"))
		.where(
			ServerPlan.name.isin([server_plan, db_server_plan]),
		)
	)
	result = query.run(as_dict=True)
	return result[0].total_amount if result else 0


def calculate_total_team_amount(team_name: str) -> float:
	subscriptions = frappe.get_all("Subscription", {"team": team_name, "enabled": 1}, ["plan_type", "plan"])

	total_amount = 0
	for d in subscriptions:
		total_amount += frappe.db.get_value(d.plan_type, d.plan, "price_usd") or 0

	return total_amount


@frappe.whitelist()
@role_guard.api("partner")
def fetch_followup_details(id: str, lead: str) -> list[dict] | None:
	if not is_lead_team(lead):
		return None

	return frappe.get_all(
		"Lead Followup",
		{"parent": lead, "name": id, "parenttype": "Partner Lead"},
		[
			"name",
			"date",
			"communication_type",
			"followup_by",
			"spoke_to",
			"designation",
			"discussion",
			"no_show",
		],
	)


@frappe.whitelist()
@role_guard.api("partner")
def check_certificate_exists(email: str, certificate_type: str) -> int:
	from press.partner.doctype.certificate_link_request.certificate_link_request import (
		CertificateLinkRequest,
	)

	return frappe.db.count(
		"Partner Certificate",
		{
			"partner_member_email": email,
			"course": ("in", CertificateLinkRequest.get_courses(certificate_type)),
		},
	)


@frappe.whitelist()
def get_fc_plans() -> list[str]:
	site_plans = frappe.get_all(
		"Site Plan", {"enabled": 1, "document_type": "Site", "price_inr": (">", 0)}, pluck="name"
	)
	return [*site_plans, "Dedicated Server", "Managed Press"]


@frappe.whitelist()
@role_guard.api("partner")
def update_followup_details(id: str, lead: str, followup_details: dict[str, Any]) -> None:
	if not is_lead_team(lead):
		frappe.throw(
			"You don't have permission to update this follow-up. Only the team that owns the lead can make changes."
		)

	details = frappe._dict(followup_details)
	doc = frappe.get_doc("Partner Lead", lead)
	if doc.followup and [row.name for row in doc.followup if row.name == id]:
		for row in doc.followup:
			if row.name == id:
				row.date = frappe.utils.getdate(details.followup_date)
				row.communication_type = details.communication_type
				row.followup_by = details.followup_by
				row.spoke_to = details.spoke_to
				row.designation = details.designation
				row.discussion = details.discussion

	else:
		doc.append(
			"followup",
			{
				"date": frappe.utils.getdate(details.followup_date),
				"communication_type": details.communication_type,
				"followup_by": details.followup_by,
				"spoke_to": details.spoke_to,
				"designation": details.designation,
				"discussion": details.discussion,
			},
		)

	doc.save(ignore_permissions=True)
	doc.reload()


@frappe.whitelist()
@role_guard.api("partner")
def add_new_lead(lead_details: dict[str, Any]) -> None:
	details = frappe._dict(lead_details)
	team = get_current_team(get_doc=True)
	if not team.erpnext_partner and team.partner_status != "Active":
		frappe.throw(
			"Only an active partner team can add new leads. Please ensure your partner status is active before adding a lead."
		)

	doc = frappe.new_doc("Partner Lead")
	doc.update(
		{
			"organization_name": details.organization_name,
			"full_name": details.full_name,
			"domain": details.domain,
			"email": details.email,
			"lead_name": details.lead_name,
			"contact_no": details.contact_no,
			"state": details.state,
			"country": details.country,
			"requirement": details.requirement,
			"partner_team": get_current_team(),
			"lead_source": details.lead_source or "Partner Owned",
			"lead_type": details.lead_type,
			"status": "Open",
		}
	)
	doc.insert(ignore_permissions=True)
	doc.reload()


@frappe.whitelist()
@role_guard.api("partner")
def can_apply_for_certificate() -> dict | None:
	from press.utils.billing import get_frappe_io_connection

	team = get_current_team(get_doc=True)
	client = get_frappe_io_connection()
	response = client.get_api("check_free_certificate", {"partner_email": team.partner_email})

	return response  # noqa: RET504


@frappe.whitelist()
@role_guard.api("partner")
def delete_followup(id: str, lead: str) -> None:
	if not is_lead_team(lead):
		frappe.throw(
			"You don't have permission to delete this follow-up. Only the team that owns the lead can make changes."
		)

	if not frappe.db.exists("Lead Followup", {"name": id, "parent": lead, "parenttype": "Partner Lead"}):
		frappe.throw("This follow-up does not belong to the given lead.")

	frappe.delete_doc("Lead Followup", id, ignore_permissions=True)
