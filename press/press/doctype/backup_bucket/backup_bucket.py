# Copyright (c) 2022, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

from typing import Literal

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils.password import get_decrypted_password

# The Press Settings fields that hold each provider's access key and secret key
PROVIDER_KEY_FIELDS = {
	"AWS S3": ("offsite_backups_access_key_id", "offsite_backups_secret_access_key"),
	"OCI": ("oci_offsite_backups_access_key_id", "oci_offsite_backups_secret_access_key"),
}


class BackupBucket(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		bucket_name: DF.Data | None
		endpoint_url: DF.Data | None
		provider: DF.Literal["AWS S3", "OCI"]
		region: DF.Data | None
		replication_bucket: DF.Data | None
		replication_enabled: DF.Check
		replication_endpoint_url: DF.Data | None
		replication_region: DF.Data | None
	# end: auto-generated types

	def validate(self):
		if self.provider == "OCI":
			self.validate_oci_endpoint()
			self.validate_oci_replication()
			self.validate_provider_keys()

	def validate_oci_endpoint(self):
		expected = f".compat.objectstorage.{self.region}.oraclecloud.com"
		if not (self.endpoint_url or "").rstrip("/").endswith(expected):
			frappe.throw(
				_("Endpoint URL of an OCI bucket must be https://NAMESPACE{0}").format(expected),
				frappe.ValidationError,
			)

	def validate_oci_replication(self):
		# Reads from a replica use the AWS keys, so OCI buckets can't replicate yet
		if self.replication_enabled:
			frappe.throw(_("Replication is not supported for OCI buckets"), frappe.ValidationError)

	def validate_provider_keys(self):
		if not get_provider_credentials(self.provider):
			frappe.throw(
				_("Set the {0} offsite backup keys in Press Settings first").format(self.provider),
				frappe.ValidationError,
			)


def get_bucket_credentials(bucket_name: str) -> tuple[str, str]:
	"""The access key and secret key for a bucket, picked by the bucket's provider."""
	provider = get_bucket_provider(bucket_name)
	credentials = get_provider_credentials(provider)
	if not credentials:
		raise frappe.ValidationError(_("Set the {0} offsite backup keys in Press Settings").format(provider))
	return credentials


def get_bucket_auth(bucket_name: str, read: bool = False) -> dict:
	"""The offsite `auth` the agent expects for a bucket. With `read`, for its read location."""
	access_key, secret_key = get_bucket_credentials(bucket_name)
	bucket = get_read_location(bucket_name) if read else get_bucket_location(bucket_name)
	return {
		"ACCESS_KEY": access_key,
		"SECRET_KEY": secret_key,
		"REGION": bucket.region,
		"PROVIDER": bucket.provider,
		"ENDPOINT_URL": bucket.endpoint_url,
	}


def get_read_client(bucket_name: str):
	"""An S3 client for the bucket's read location: its replica when it replicates."""
	from boto3 import client
	from botocore.config import Config

	access_key, secret_key = get_bucket_credentials(bucket_name)
	bucket = get_read_location(bucket_name)
	# OCI buckets with namespace scope only answer path-style requests
	addressing_style: Literal["path", "auto"] = "path" if bucket.provider == "OCI" else "auto"
	return client(
		"s3",
		aws_access_key_id=access_key,
		aws_secret_access_key=secret_key,
		region_name=bucket.region,
		endpoint_url=bucket.endpoint_url or None,
		config=Config(s3={"addressing_style": addressing_style}),
	)


def get_read_location(bucket_name: str) -> frappe._dict:
	"""Where a bucket's objects are read from, following replication as Remote File does."""
	location = get_bucket_location(bucket_name)
	replica = get_replication_target(bucket_name)
	if replica:
		# Replication is AWS only, so the primary's provider and keys apply
		return frappe._dict(replica, provider=location.provider)
	return frappe._dict(location, name=bucket_name)


def get_bucket_location(bucket_name: str) -> frappe._dict:
	location = frappe.db.get_value(
		"Backup Bucket", bucket_name, ["region", "provider", "endpoint_url"], as_dict=True
	)
	# The bucket in Press Settings is not a Backup Bucket and is on AWS
	return location or frappe._dict(
		region=frappe.db.get_single_value("Press Settings", "backup_region"),
		provider="AWS S3",
		endpoint_url=None,
	)


def get_bucket_provider(bucket_name: str) -> str:
	"""A bucket that is not a Backup Bucket, like the one in Press Settings, is on AWS."""
	return frappe.db.get_value("Backup Bucket", bucket_name, "provider") or "AWS S3"


def get_provider_credentials(provider: str) -> tuple[str, str] | None:
	key_field, secret_field = PROVIDER_KEY_FIELDS[provider]
	access_key = frappe.db.get_single_value("Press Settings", key_field)
	secret_key = get_decrypted_password(
		"Press Settings", "Press Settings", secret_field, raise_exception=False
	)
	if not (access_key and secret_key):
		return None
	return access_key, secret_key


def get_replication_target(bucket_name: str) -> dict | None:
	"""Where reads go once a bucket replicates, or None when it doesn't.

	Backups are written to the primary and replicated out, so the replica is what still
	holds an object the primary's lifecycle rules have already expired.
	"""
	if not frappe.db.exists("Backup Bucket", bucket_name):
		return None

	bucket = BackupBucket("Backup Bucket", bucket_name)
	if not bucket.replication_enabled:
		return None

	return {
		"name": bucket.replication_bucket,
		"region": bucket.replication_region,
		"endpoint_url": bucket.replication_endpoint_url,
	}
