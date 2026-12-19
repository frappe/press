# Copyright (c) 2024, Frappe and Contributors
# See license.txt

import json
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.app_patch.app_patch import AppPatch, validate_patch
from press.press.doctype.site.test_site import create_test_bench

GIT_DIFF = """diff --git a/erpnext/hooks.py b/erpnext/hooks.py
index 1234567..89abcde 100644
--- a/erpnext/hooks.py
+++ b/erpnext/hooks.py
@@ -1,3 +1,4 @@
 import frappe
+import json

 app_name = "erpnext"
"""

FORMAT_PATCH = """From 89abcde0123456789 Mon Sep 17 00:00:00 2001
From: Someone <someone@example.com>
Date: Mon, 10 Aug 2026 12:00:00 +0530
Subject: [PATCH] Fix the thing

---
 erpnext/hooks.py | 1 +
 1 file changed, 1 insertion(+)

diff --git a/erpnext/hooks.py b/erpnext/hooks.py
--- a/erpnext/hooks.py
+++ b/erpnext/hooks.py
@@ -1,3 +1,4 @@
 import frappe
+import json
"""

PLAIN_DIFF = """--- old/hooks.py\t2026-08-10 12:00:00
+++ new/hooks.py\t2026-08-10 12:01:00
@@ -1 +1,2 @@
 import frappe
+import json
"""

NEW_FILE_DIFF = """diff --git a/erpnext/new.py b/erpnext/new.py
new file mode 100644
--- /dev/null
+++ b/erpnext/new.py
@@ -0,0 +1,2 @@
+import frappe
+
"""

BINARY_DIFF = """diff --git a/logo.png b/logo.png
index 1234567..89abcde 100644
GIT binary patch
literal 273
zcmV+s0q*_XP)<h;3K|Lk000e1NJLTq000mG000mO0ssI2kdbIM00009a7bBm000XU
"""


class TestValidatePatch(FrappeTestCase):
	"""The response body a patch URL returns has to parse as a diff before it is stored."""

	def tearDown(self):
		frappe.db.rollback()

	def test_git_diff_is_accepted(self):
		validate_patch(GIT_DIFF)

	def test_format_patch_output_is_accepted(self):
		validate_patch(FORMAT_PATCH)

	def test_plain_unified_diff_without_git_headers_is_accepted(self):
		validate_patch(PLAIN_DIFF)

	def test_diff_adding_a_new_file_is_accepted(self):
		validate_patch(NEW_FILE_DIFF)

	def test_git_binary_patch_is_accepted(self):
		"""It carries no @@ hunk, so it has to be recognised on its own."""
		validate_patch(BINARY_DIFF)

	def test_cloud_metadata_document_is_refused(self):
		"""The body the pen test read off 169.254.169.254."""
		metadata = '{"instance-id": "i-0123456789", "region": "ap-south-1"}'

		with self.assertRaises(frappe.ValidationError) as caught:
			validate_patch(metadata)

		self.assertIn("does not look like a patch", str(caught.exception))

	def test_html_error_page_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			validate_patch("<html><body><h1>404 Not Found</h1></body></html>")

	def test_empty_body_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			validate_patch("")

	def test_file_header_without_a_hunk_is_refused(self):
		"""Prose that happens to open with a diff-looking line is not a diff."""
		with self.assertRaises(frappe.ValidationError):
			validate_patch("diff --git a/README.md b/README.md\nnothing follows\n")

	def test_hunk_header_mentioned_in_prose_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			validate_patch("The patch starts at @@ -1,3 +1,4 @@ and goes on\n")


@patch.object(AppPatch, "apply_patch", new=Mock())
class TestProcessPatchApp(FrappeTestCase):
	"""The patch status follows its agent job, so the dashboard can offer Apply Patch again."""

	def tearDown(self):
		frappe.db.rollback()

	def _create_patch_in_process(self) -> AppPatch:
		bench = create_test_bench()
		app, release = frappe.db.get_value(
			"Deploy Candidate App", {"parent": bench.candidate}, ["app", "release"]
		)
		return frappe.get_doc(
			{
				"doctype": "App Patch",
				"bench": bench.name,
				"group": bench.group,
				"app": app,
				"app_release": release,
				"team": frappe.db.get_value("Release Group", bench.group, "team"),
				"patch": GIT_DIFF,
				"filename": "fix.patch",
				"status": "In Process",
			}
		).insert()

	def _process(self, app_patch: AppPatch, job_status: str, revert: bool) -> str:
		agent_job = frappe.get_doc(
			{
				"doctype": "Agent Job",
				"status": job_status,
				"reference_name": app_patch.name,
				"request_data": json.dumps({"revert": revert}),
			}
		)
		AppPatch.process_patch_app(agent_job)
		return frappe.db.get_value("App Patch", app_patch.name, "status")

	def test_apply_that_never_reached_the_agent_marks_the_patch_failed(self):
		app_patch = self._create_patch_in_process()

		self.assertEqual(self._process(app_patch, "Delivery Failure", revert=False), "Failed")

	def test_revert_that_never_reached_the_agent_keeps_the_patch_applied(self):
		app_patch = self._create_patch_in_process()

		self.assertEqual(self._process(app_patch, "Delivery Failure", revert=True), "Applied")


@patch.object(AppPatch, "apply_patch", new=Mock())
class TestAppPatchDuplicateAndDelete(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def _create_patch(self, status: str) -> AppPatch:
		bench = create_test_bench()
		app, release = frappe.db.get_value(
			"Deploy Candidate App", {"parent": bench.candidate}, ["app", "release"]
		)
		return frappe.get_doc(
			{
				"doctype": "App Patch",
				"bench": bench.name,
				"group": bench.group,
				"app": app,
				"app_release": release,
				"team": frappe.db.get_value("Release Group", bench.group, "team"),
				"patch": GIT_DIFF,
				"filename": "fix.patch",
				"status": status,
			}
		).insert()

	def _copy_for_app(self, existing: AppPatch, app: str) -> AppPatch:
		return frappe.get_doc(
			{
				"doctype": "App Patch",
				"bench": existing.bench,
				"group": existing.group,
				"app": app,
				"team": existing.team,
				"patch": existing.patch,
				"filename": "fix.patch",
			}
		)

	def test_same_patch_for_another_app_is_not_blocked(self):
		existing = self._create_patch("Failed")
		self._copy_for_app(existing, "some-other-app").before_insert()

	def test_same_patch_for_same_app_names_the_blocking_patch(self):
		existing = self._create_patch("Failed")
		with self.assertRaises(frappe.ValidationError) as caught:
			self._copy_for_app(existing, existing.app).before_insert()
		self.assertIn(str(existing.name), str(caught.exception))
		self.assertIn("Failed", str(caught.exception))

	def test_failed_patch_can_be_deleted(self):
		existing = self._create_patch("Failed")
		existing.delete_patch()
		self.assertFalse(frappe.db.exists("App Patch", existing.name))

	def test_applied_patch_cannot_be_deleted(self):
		existing = self._create_patch("Applied")
		with self.assertRaises(frappe.ValidationError):
			existing.delete_patch()
