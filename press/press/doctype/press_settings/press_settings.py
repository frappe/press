# Copyright (c) 2020, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

import ipaddress

import boto3
import frappe
from boto3.session import Session
from frappe.model.document import Document
from frappe.utils import get_url, validate_email_address
from twilio.rest import Client

from press.api.billing import get_stripe
from press.security import fail2ban, ip_blocklist


class PressSettings(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from press.press.doctype.app_group.app_group import AppGroup
		from press.press.doctype.erpnext_app.erpnext_app import ERPNextApp

		agent_github_access_token: DF.Data | None
		agent_repository_owner: DF.Data | None
		agent_sentry_dsn: DF.Data | None
		allow_patch_builds: DF.Check
		anthropic_api_key: DF.Password | None
		app_include_script: DF.Data | None
		asset_store_access_key: DF.Data | None
		asset_store_bucket_name: DF.Data | None
		asset_store_endpoint: DF.Data | None
		asset_store_region: DF.Data | None
		asset_store_secret_access_key: DF.Password | None
		auto_update_queue_size: DF.Int
		auto_upgrade_dependencies: DF.Check
		autoscale_discount: DF.Float
		aws_access_key_id: DF.Data | None
		aws_s3_bucket: DF.Data | None
		aws_secret_access_key: DF.Password | None
		backup_interval: DF.Int
		backup_limit: DF.Int
		backup_offset: DF.Int
		backup_region: DF.Data | None
		bank_account_name: DF.Data | None
		bank_account_number: DF.Data | None
		bank_branch: DF.Data | None
		bank_ifsc_code: DF.Data | None
		bank_name: DF.Data | None
		backup_rotation_scheme: DF.Literal["FIFO", "Grandfather-father-son"]
		bench_configuration: DF.Code
		block_public_proxies: DF.Check
		block_resource_deletion: DF.Check
		blocked_ips: DF.SmallText | None
		blocked_proxy_ips: DF.SmallText | None
		branch: DF.Data | None
		build_affinity_window: DF.Int
		build_cpu_threshold: DF.Float
		build_directory: DF.Data | None
		build_io_threshold: DF.Float
		build_memory_threshold: DF.Float
		build_ramp_cost: DF.Float
		build_ramp_window: DF.Int
		build_speed_window: DF.Int
		build_server: DF.Link | None
		central_migration_server: DF.Link | None
		certbot_directory: DF.Data
		chat_base_url: DF.Data | None
		chat_support_end_time: DF.Literal[
			"1",
			"2",
			"3",
			"4",
			"5",
			"6",
			"7",
			"8",
			"9",
			"10",
			"11",
			"12",
			"13",
			"14",
			"15",
			"16",
			"17",
			"18",
			"19",
			"20",
			"21",
			"22",
			"23",
			"24",
		]
		chat_support_start_time: DF.Literal[
			"1",
			"2",
			"3",
			"4",
			"5",
			"6",
			"7",
			"8",
			"9",
			"10",
			"11",
			"12",
			"13",
			"14",
			"15",
			"16",
			"17",
			"18",
			"19",
			"20",
			"21",
			"22",
			"23",
		]
		chat_website_token: DF.Data | None
		cleanup_standby_site_pool: DF.Check
		clone_directory: DF.Data | None
		cloud_v2_auth_token: DF.Password | None
		cloud_v2_base_url: DF.Data | None
		cloudflare_account_id: DF.Data | None
		cloudflare_api_token: DF.Password | None
		cloudflare_ip_list_id: DF.Data | None
		cluster: DF.Link | None
		code_server: DF.Data | None
		code_server_password: DF.Data | None
		commission: DF.Float
		compress_app_cache: DF.Check
		cool_off_period: DF.Int
		data_40: DF.Data | None
		default_apps: DF.Table[AppGroup]
		default_dedicated_server_site_warranty_change_cooldown: DF.Int
		default_dedicated_server_site_warranty_quota: DF.Int
		default_outgoing_id: DF.Data | None
		default_outgoing_pass: DF.Data | None
		default_server_plan_type: DF.Link | None
		deploy_marker: DF.Data | None
		disable_agent_job_deduplication: DF.Check
		disable_auto_retry: DF.Check
		disable_binlog_indexer_service: DF.Check
		disable_database_audit_service: DF.Check
		disable_frappe_auth: DF.Check
		disable_physical_backup: DF.Check
		disable_press_job_failure_alerts: DF.Check
		disallow_disposable_emails: DF.Check
		docker_registry_namespace: DF.Data | None
		docker_registry_password: DF.Data | None
		docker_registry_url: DF.Data | None
		docker_registry_username: DF.Data | None
		docker_s3_access_key: DF.Data | None
		docker_s3_secret_key: DF.Password | None
		domain: DF.Link | None
		drive_resource_link: DF.Data | None
		eff_registration_email: DF.Data
		email_recipients: DF.SmallText | None
		enable_app_grouping: DF.Check
		enable_chat: DF.Check
		enable_email_pre_verification: DF.Check
		enable_google_oauth: DF.Check
		enable_server_snapshot_recovery: DF.Check
		enable_site_pooling: DF.Check
		enable_spam_check: DF.Check
		enforce_frappe_io_login_for_employees: DF.Check
		enforce_storage_limits: DF.Check
		erpnext_api_key: DF.Data | None
		erpnext_api_secret: DF.Password | None
		erpnext_apps: DF.Table[ERPNextApp]
		erpnext_cluster: DF.Link | None
		erpnext_domain: DF.Link | None
		erpnext_group: DF.Link | None
		erpnext_plan: DF.Link | None
		erpnext_url: DF.Data | None
		execute_incident_action: DF.Check
		fail2ban_ignore_ips: DF.SmallText | None
		frappe_url: DF.Data | None
		frappeio_api_key: DF.Data | None
		frappeio_api_secret: DF.Password | None
		free_credits_inr: DF.Currency
		free_credits_usd: DF.Currency
		github_access_token: DF.Data | None
		github_app_client_id: DF.Data | None
		github_app_client_secret: DF.Data | None
		github_app_id: DF.Data | None
		github_app_private_key: DF.Code | None
		github_app_public_link: DF.Data | None
		github_pat_token: DF.Data | None
		github_webhook_secret: DF.Data | None
		gst_home_state: DF.Data | None
		gst_percentage: DF.Float
		helpdesk_api_key: DF.Data | None
		helpdesk_api_secret: DF.Password | None
		helpdesk_url: DF.Data | None
		hetzner_server_limit: DF.Int
		hetzner_vcpu_limit: DF.Int
		hybrid_cluster: DF.Link | None
		hybrid_domain: DF.Link | None
		ic_key: DF.Password | None
		india_payroll_api_key: DF.Password | None
		india_payroll_api_secret: DF.Password | None
		latest_blog_url: DF.Data | None
		log_server: DF.Link | None
		mailgun_api_key: DF.Password | None
		mailgun_webhook_signing_key: DF.Password | None
		max_allowed_screenshots: DF.Int
		max_concurrent_physical_restorations: DF.Int
		max_failed_backup_attempts_in_a_day: DF.Int
		micro_debit_charge_inr: DF.Currency
		micro_debit_charge_usd: DF.Currency
		minimum_rebuild_memory: DF.Int
		monitor_server: DF.Link | None
		monitor_token: DF.Data | None
		new_bench_concurrency_limit: DF.Int
		ngrok_auth_token: DF.Data | None
		npo_discount: DF.Float
		oci_offsite_backups_access_key_id: DF.Data | None
		oci_offsite_backups_secret_access_key: DF.Password | None
		offsite_backups_access_key_id: DF.Data | None
		offsite_backups_count: DF.Int
		offsite_backups_provider: DF.Literal["AWS S3"]
		offsite_backups_secret_access_key: DF.Password | None
		partnership_fee_inr: DF.Int
		partnership_fee_usd: DF.Int
		paypal_enabled: DF.Check
		plausible_api_key: DF.Password | None
		plausible_site_id: DF.Data | None
		plausible_url: DF.Data | None
		press_monitoring_password: DF.Password | None
		press_trial_plan: DF.Link | None
		print_format: DF.Data | None
		production_server_ip: DF.SmallText | None
		publish_docs: DF.Check
		pulse_api_key: DF.Data | None
		pulse_site: DF.Data | None
		raven_access_key_id: DF.Data | None
		raven_incidents_channel: DF.Data | None
		raven_secret_access_key: DF.Password | None
		raven_url: DF.Data | None
		razorpay_key_id: DF.Data | None
		razorpay_key_secret: DF.Password | None
		razorpay_max_order_amount_inr: DF.Currency
		razorpay_webhook_secret: DF.Data | None
		realtime_job_updates: DF.Check
		redis_cache_size: DF.Int
		region_name: DF.Data | None
		remote_access_key_id: DF.Data | None
		remote_link_expiry: DF.Int
		remote_secret_access_key: DF.Password | None
		remote_uploads_bucket: DF.Data | None
		root_domain: DF.Data | None
		rsa_key_size: DF.Literal["2048", "3072", "4096"]
		school_api_key: DF.Data | None
		school_api_secret: DF.Password | None
		school_url: DF.Data | None
		send_email_notifications: DF.Check
		servers_using_alternative_http_port_for_communication: DF.SmallText | None
		set_redis_password: DF.Check
		shared_directory: DF.Data | None
		spamd_api_key: DF.Data | None
		spamd_api_secret: DF.Password | None
		spamd_endpoint: DF.Data | None
		ssh_certificate_authority: DF.Link | None
		staging_expiry: DF.Int
		staging_plan: DF.Link | None
		standby_pool_size: DF.Int
		standby_queue_size: DF.Int
		stripe_inr_plan_id: DF.Data | None
		stripe_product_id: DF.Data | None
		stripe_publishable_key: DF.Data | None
		stripe_secret_key: DF.Password | None
		stripe_usd_plan_id: DF.Data | None
		stripe_webhook_endpoint_id: DF.Data | None
		stripe_webhook_secret: DF.Data | None
		suspend_builds: DF.Check
		threshold: DF.Float
		tls_renewal_queue_size: DF.Int
		trial_sites_count: DF.Int
		troubleshoot_api_key: DF.Password | None
		troubleshoot_base_url: DF.Data | None
		troubleshoot_context_tokens: DF.Int
		troubleshoot_model: DF.Data | None
		troubleshoot_provider: DF.Literal["OpenAI", "Anthropic"]
		twilio_account_sid: DF.Data | None
		twilio_api_key_secret: DF.Password | None
		twilio_api_key_sid: DF.Data | None
		twilio_phone_number: DF.Phone | None
		usage_record_creation_batch_size: DF.Int
		usd_rate: DF.Float
		use_agent_job_callbacks: DF.Check
		use_app_cache: DF.Check
		use_asset_store: DF.Check
		use_delta_builds: DF.Check
		use_live_load_build_scheduler: DF.Check
		use_new_deploy_flow: DF.Check
		use_staging_ca: DF.Check
		verify_cards_with_micro_charge: DF.Literal["No", "Only INR", "Only USD", "Both INR and USD"]
		wazuh_agent_version: DF.Data | None
		wazuh_api_password: DF.Password | None
		wazuh_api_url: DF.Data | None
		wazuh_api_username: DF.Data | None
		wazuh_api_verify_tls: DF.Check
		wazuh_indexer_password: DF.Password | None
		wazuh_indexer_username: DF.Data | None
		wazuh_server: DF.Data | None
		webroot_directory: DF.Data | None
	# end: auto-generated types

	dashboard_fields = (
		"partnership_fee_inr",
		"partnership_fee_usd",
	)

	def validate(self):
		fail2ban.validate_ips(self.fail2ban_ignore_ips)
		self.validate_production_server_ips()
		self.validate_blocked_ips()

		if self.max_concurrent_physical_restorations > 5:
			frappe.throw("Please set Max Concurrent Physical Restorations to less than 5.")

		if self.send_email_notifications:
			if self.email_recipients:
				# Split the comma-separated emails into a list
				email_list = [email.strip() for email in self.email_recipients.split(",")]
				for email in email_list:
					if not validate_email_address(email):
						frappe.throw(f"Invalid email address: {email}")
			else:
				frappe.throw("Please add at least one recipient to the Email Recipients List.")

		if self.minimum_rebuild_memory < 2:
			frappe.throw("Please set the minimum rebuild memory to 2 GB or more.")

		self.validate_build_scheduler_settings()

	def validate_blocked_ips(self):
		for field in ("blocked_ips", "blocked_proxy_ips"):
			if self.get(field) and self.has_value_changed(field):
				ip_blocklist.validate_ips(self.get(field), label=self.meta.get_label(field))

	def validate_build_scheduler_settings(self):
		"""The scheduler divides by each threshold. A ramp cost of 0 would send every build to one server."""
		if not self.use_live_load_build_scheduler:
			return

		fields = (
			"build_io_threshold",
			"build_cpu_threshold",
			"build_memory_threshold",
			"build_ramp_cost",
		)
		for field in fields:
			if (self.get(field) or 0) <= 0:
				frappe.throw(f"Please set {self.meta.get_label(field)} to more than 0.")

	def validate_production_server_ips(self):
		for ip in (self.production_server_ip or "").split():
			try:
				ipaddress.ip_network(ip, strict=False)
			except ValueError:
				frappe.throw(
					f"{ip} in Production Server IPs is not an IP address or network. "
					"Enter one IP address or CIDR network, like 203.0.113.7 or 203.0.113.0/24, per line."
				)

	def on_update(self):
		self.sync_firewalls_on_production_ip_change()
		if any(
			self.has_value_changed(field)
			for field in ("blocked_ips", "blocked_proxy_ips", "block_public_proxies")
		):
			ip_blocklist.rebuild()

	def sync_firewalls_on_production_ip_change(self):
		"""Server firewalls allow the production IPs. Without a sync, they keep the old ones."""
		# The installer creates Press Settings with no earlier version, and has no queue yet.
		if not self.get_doc_before_save() or not self.has_value_changed("production_server_ip"):
			return
		frappe.enqueue(
			"press.press.doctype.server_firewall.server_firewall.sync_enabled_firewalls",
			queue="default",
			enqueue_after_commit=True,
			deduplicate=True,
			job_id="sync_enabled_firewalls",
		)

	@frappe.whitelist()
	def create_stripe_webhook(self):
		stripe = get_stripe()
		url = frappe.utils.get_url(
			"/api/method/press.press.doctype.stripe_webhook_log.stripe_webhook_log.stripe_webhook_handler"
		)
		webhook = stripe.WebhookEndpoint.create(
			url=url,
			enabled_events=[
				"payment_intent.requires_action",
				"payment_intent.payment_failed",
				"payment_intent.succeeded",
				"payment_method.attached",
				"invoice.payment_action_required",
				"invoice.payment_succeeded",
				"invoice.paid",
				"invoice.payment_failed",
				"invoice.finalized",
				"mandate.updated",
				"setup_intent.succeeded",
			],
		)
		self.stripe_webhook_endpoint_id = webhook["id"]
		self.stripe_webhook_secret = webhook["secret"]
		self.flags.ignore_mandatory = True
		self.save()

	@frappe.whitelist()
	def get_github_app_manifest(self):
		if frappe.conf.developer_mode:
			app_name = f"Frappe Cloud {frappe.generate_hash(length=6).upper()}"
		else:
			app_name = "Frappe Cloud"
		return {
			"name": app_name,
			"url": "https://frappe.cloud",
			"hook_attributes": {"url": get_url("api/method/press.api.github.hook")},
			"redirect_url": get_url("github/redirect"),
			"description": "Managed Frappe Hosting",
			"public": True,
			"default_events": ["create", "push", "release"],
			"default_permissions": {"contents": "read"},
			# These keys aren't documented under the app creation from manifest
			# https://docs.github.com/en/free-pro-team@latest/developers/apps/creating-a-github-app-from-a-manifest
			# But are shown under app creation using url parameters
			# https://docs.github.com/en/free-pro-team@latest/developers/apps/creating-a-github-app-using-url-parameters
			# They seem to work. This might change later
			"callback_url": get_url("github/authorize"),
			"request_oauth_on_install": True,
			"setup_on_update": True,
		}

	@property
	def boto3_offsite_backup_session(self) -> Session:
		"""Get new preconfigured boto3 session for offsite backup provider."""
		return Session(
			aws_access_key_id=self.offsite_backups_access_key_id,
			aws_secret_access_key=self.get_password(
				"offsite_backups_secret_access_key", raise_exception=False
			),
			region_name="ap-south-1",
		)

	@property
	def boto3_iam_client(self):
		return boto3.client(
			"iam",
			aws_access_key_id=self.aws_access_key_id,
			aws_secret_access_key=self.get_password("aws_secret_access_key"),
		)

	@classmethod
	def is_offsite_setup(cls):
		return any(
			frappe.db.get_value(
				"Press Settings",
				"Press Settings",
				["aws_s3_bucket", "offsite_backups_access_key_id"],
			)
		)

	@property
	def twilio_client(self) -> Client:
		account_sid = self.twilio_account_sid
		api_key_sid = self.twilio_api_key_sid
		api_key_secret = self.get_password("twilio_api_key_secret")
		return Client(api_key_sid, api_key_secret, account_sid)

	def get_default_apps(self):
		if (
			hasattr(self, "enable_app_grouping")
			and hasattr(self, "default_apps")
			and self.enable_app_grouping
		):
			return [app.app for app in self.default_apps]
		return []
